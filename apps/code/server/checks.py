"""Checks and commands, in a sandbox: what the model may run to test its own work.

run_check: commands the user set for a project, picked by name. run_command (Can run commands): a command the model
chooses itself. Both run in the same sandbox (_profile).

The user writes them, the model only picks one by name: settings.local.json "checks", per folder,

    "checks": {"~/code/my-game": [{"name": "build", "command": "cmake --build build", "about": "builds the game"}]}

Each runs in the work folder, in a macOS sandbox (sandbox-exec) that the operating system enforces:
  - it can write only inside the work folder (and the system's temporary and cache folders), never in its .git;
  - a command the model chose can't delete or move files there, but for build and cache folders (the user's own
    checks can: a test may save a file by renaming a new one over it);
  - it can't read the files in the user's own folders (Desktop, Documents, Downloads, Pictures, Movies, Music) outside
    the work folder;
  - it can't reach the internet;
  - it can't run git, under any path.
A check whose command mentions git is never run. It has a time limit, and the model gets its output back.
"""

import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path

from . import settings

GIT_WORD = re.compile(r"(^|[^A-Za-z0-9_.-])git([^A-Za-z0-9_]|$)")
MAX_OUTPUT = 8000          # characters of output the model sees (the end, where the errors usually are)
DEFAULT_TIMEOUT = 300      # seconds
BUILD_TIMEOUT = 900        # ...for a build or tests (cmake, ctest, make...): a fresh build takes minutes
MOST_SECONDS = 3600        # any command, check or build: an hour at most (a stuck one is stopped)
BUILDING = re.compile(r"(^|[\s;&|(])(cmake|ctest|make|ninja|xcodebuild|cargo|swift +build|swift +test|npm +run +build)\b")


class CheckError(Exception):
    pass


def _key(folder) -> str:
    return str(Path(folder).expanduser().resolve())


def _main_repo(folder: str) -> str:
    """A git worktree's main repo folder (its checks are the worktree's too), or "" when it isn't one."""
    try:
        p = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    common = p.stdout.strip()
    return str(Path(common).parent) if p.returncode == 0 and common.endswith("/.git") else ""


def for_folder(folder: str) -> list[dict]:
    """The checks set for this folder (or, for a worktree of a repo that has some, the repo's): [{name, command,
    about, timeout}] (none with git in them)."""
    if not folder:
        return []
    for want in (_key(folder), _main_repo(_key(folder))):
        for path, checks in (settings.get().get("checks") or {}).items():
            if want and _key(path) == want:
                return [c for c in checks if c.get("name") and c.get("command") and not GIT_WORD.search(c["command"])]
    return []


# Where deleting (and moving away) is allowed inside the work folder: what a build or a run makes again by itself.
REMAKEABLE = ("build", "build-[^/]*", "__pycache__", "\\.pytest_cache", "\\.cache", "node_modules", "dist", "out")


def _profile(work: Path, own: bool = False, lock_tests: bool = False) -> str:
    """The sandbox (macOS sandbox-exec, enforced by the system): everything as usual, except
      - writing anywhere but the work folder (and the system's temporary and cache folders);
      - deleting or moving away files in the work folder, but for build and cache folders (REMAKEABLE);
      - its .git: no reading, no writing; and git itself, under any path, never runs;
      - the internet."""
    quote = lambda p: '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'
    home = Path.home().resolve()
    temp = ["/private/tmp", "/private/var/folders", home / "Library/Caches"]
    keep = "\n".join(f"    (require-not (subpath {quote(p)}))" for p in [work, *temp])
    keep_temp = "\n".join(f"    (require-not (subpath {quote(p)}))" for p in temp)
    root = re.escape(str(work)).replace('"', '\\"')
    # the user's own folders, but for the work folder: their files can't be read (2026-11-30: a model that had lost a
    # file ran find / over the whole disk for a backup). Listing a folder still works; reading what's in a file doesn't.
    mine = [home / d for d in ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music")]
    private = ("(deny file-read-data\n  (require-all\n    (require-any "
               + " ".join(f"(subpath {quote(p)})" for p in mine)
               + f")\n    (require-not (subpath {quote(work)}))\n    (require-not (vnode-type DIRECTORY))))")
    remakeable = "|".join(REMAKEABLE)
    # own: one of the user's own checks (the build, a test by name). It may delete and move files in the work folder:
    # a test that saves a file by writing a new one and renaming it over the old could never pass here otherwise
    # (2026-11-30: inventoryTest and missionsTest failed every final check that way, on code nobody had touched). A
    # command the model made up may not.
    unlink = "" if own else f"""(deny file-write-unlink
  (require-all
{keep_temp}
    (require-not (regex #"^{root}/(.*/)?({remakeable})(/|$)"))))"""
    # lock_tests (a fix turn: tools.lock_tests): no command may write a test file either (sed, a script), outside the
    # build folders, where the tests' own programs are made
    tests = "" if not lock_tests else f"""(deny file-write*
  (require-all
    (require-any
      (regex #"^{root}/(.*/)?[Tt]ests?/")
      (regex #"^{root}/.*[a-z0-9]Tests?\\.[A-Za-z0-9]+$")
      (regex #"^{root}/(.*/)?test_[^/]*$")
      (regex #"^{root}/.*_test\\.[A-Za-z0-9]+$"))
    (require-not (regex #"^{root}/(.*/)?({remakeable})(/|$)"))))"""
    return f"""(version 1)
(allow default)
(deny network*)
(allow network* (local unix))
(deny file-write*
  (require-all
{keep}
    (require-not (literal "/dev/null"))
    (require-not (literal "/dev/tty"))
    (require-not (literal "/dev/dtracehelper"))))
{unlink}
{tests}
{private}
(deny file-read* file-write* (subpath {quote(work / ".git")}))
(deny process-exec (regex #"/git(-[a-z-]+)?$"))
"""


def find(work: str, name: str) -> dict | None:
    """The check called name, or one whose "pattern" (a regex) the name matches, its {name} filled in: a project's
    tests by name (2026-11-28: the model asked for a test by its name and got "no check called that").
        {"name": "<any>Test", "pattern": "^[A-Za-z0-9]+Test$", "command": "... --target {name} && ./build/tests/{name}"}"""
    name = (name or "").strip()
    listed = for_folder(work)
    found = next((c for c in listed if c["name"].lower() == name.lower()), None)
    if found:
        return found
    for c in listed:
        if c.get("pattern") and re.fullmatch(c["pattern"], name) and re.fullmatch(r"[\w.\-]+", name):
            return {**c, "name": name, "command": c["command"].replace("{name}", name)}
    return None


def names(work: str) -> list[str]:
    """The names a folder's pattern checks can run (its tests): from each one's "exists" (e.g. "tests/{name}.cpp"), the
    files there whose name fits its pattern. For the page's picker, so nobody has to remember what a test is called."""
    out = []
    for c in for_folder(work):
        if not (c.get("pattern") and c.get("exists") and "{name}" in c["exists"]):
            continue
        before, after = c["exists"].split("{name}", 1)
        folder = (Path(work).expanduser() / before).parent if not before.endswith("/") else Path(work).expanduser() / before
        start = "" if before.endswith("/") else Path(before).name
        try:
            files = sorted(f.name for f in folder.iterdir() if f.is_file())
        except OSError:
            continue
        for f in files:
            if f.startswith(start) and f.endswith(after) and len(f) > len(start) + len(after):
                name = f[len(start):len(f) - len(after)] if after else f[len(start):]
                if re.fullmatch(c["pattern"], name) and name not in out:
                    out.append(name)
    return out


def gone(work: str, name: str) -> str:
    """A check found by its pattern whose "exists" file (e.g. "tests/{name}.cpp") isn't in the work folder: that
    file's path, else "". (2026-11-29: a story deleted hoverboardTest, its Done when said no hoverboardTest is left,
    and the test, named there, was run after it: "No rule to make target", and the run stopped.)"""
    for c in for_folder(work):
        if (c.get("pattern") and c.get("exists") and re.fullmatch(c["pattern"], name or "")
                and not any(c["name"].lower() == (name or "").lower() for c in for_folder(work))):
            want = c["exists"].replace("{name}", name)
            return "" if (Path(work).expanduser() / want).exists() else want
    return ""


def named_in(work: str, text: str) -> list[str]:
    """The checks text names (a task's "Done when" line): "build" when it says build, then each test it names
    (not one whose file is gone: see gone())."""
    out = []
    for c in for_folder(work):
        if c.get("pattern"):
            out += [w for w in re.findall(r"[\w.\-]+", text)
                    if re.fullmatch(c["pattern"], w) and w not in out and not gone(work, w)]
        elif re.search(rf"\b{re.escape(c['name'])}\b", text, re.I) and c["name"] not in out:
            out.append(c["name"])
    return out


def run(work: str, name: str) -> tuple[str, str]:
    """Run the check called name in the work folder. Returns (output for the model, a short summary)."""
    found = find(work, name)
    if found is None:
        names = ", ".join(c["name"] for c in for_folder(work)) or "none"
        raise CheckError(f"There's no check called {name!r} here. The checks: {names}.")
    missing = gone(work, name)
    if missing:
        raise CheckError(f"{name} isn't in the project ({missing} doesn't exist), so there's nothing to run.")
    waited = ""
    if BUILDING.search(found["command"]):
        from . import worktrees   # (a new worktree's background build: wait for it, not race it)
        waited = worktrees.wait_prebuild(work)
    passed, output = _sandboxed(Path(work).resolve(), found["command"],
                                min(int(found.get("timeout") or DEFAULT_TIMEOUT), MOST_SECONDS), own=True)
    head = f"Check {found['name']} ({found['command']}): {'passed' if passed else 'FAILED'}."
    return f"{waited}{head}\n{output}", f"{found['name']}: {'passed' if passed else 'failed'}"


def passes(work: str, name: str) -> tuple[bool, str]:
    """Run a check, for Code AI itself (the final check): (passed, output)."""
    try:
        output, summary = run(work, name)
    except CheckError as err:
        return False, str(err)
    return summary.endswith("passed"), output


# Programs a model's command may not run: debuggers and tools that need the user's password or OK (2026-11-29: Qwen
# ran lldb, macOS asked for the password in a box on the screen, and the run waited until the user typed it).
NEEDS_YOU = {"sudo", "su", "doas", "lldb", "gdb", "debugserver", "dtrace", "dtruss", "sample", "spindump", "leaks",
             "heap", "vmmap", "malloc_history", "xctrace", "instruments", "security", "osascript", "passwd", "dscl",
             "launchctl", "tccutil", "csrutil", "systemsetup", "open"}
PREFIXES = {"time", "nohup", "env", "exec", "command", "xcrun", "nice", "caffeinate", "then", "do", "else", "!"}


def needs_you(command: str) -> str:
    """The first program in command (in any of its parts: ; && || | $( ) and backticks) that needs the user: its
    name, else ""."""
    for part in re.split(r"[;&|\n`]|\$\(|\(|\)", command or ""):
        words = part.split()
        while words and (words[0] in PREFIXES or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0])
                         or (words[0].startswith("-") and words[0] != "-") or words[0].isdigit()):
            words = words[1:]   # (time, env FOO=1, nice -n 5 ... in front of the program itself)
        if words and words[0].rsplit("/", 1)[-1] in NEEDS_YOU:
            return words[0].rsplit("/", 1)[-1]
    return ""


def run_command(work: str, command: str, timeout: int = DEFAULT_TIMEOUT, lock_tests: bool = False) -> tuple[str, str]:
    """A command the model chose (Can run commands), in the work folder, in the same sandbox as the checks.
    Returns (output for the model, a short summary)."""
    command = (command or "").strip()
    if not command:
        raise CheckError("Give the command to run.")
    if GIT_WORD.search(command):
        raise CheckError("Git isn't allowed: the user does everything with Git themselves.")
    blocked = needs_you(command)
    if blocked:
        raise CheckError(f"{blocked} can't run here: it needs the user (their password, or their OK in a box on the "
                         "screen), and they're not watching. Debug another way: run the test or program and read its "
                         "output, add prints (printf, fprintf(stderr, ...)) and run it again, or read the code.")
    waited = ""
    if BUILDING.search(command):
        if timeout <= DEFAULT_TIMEOUT:
            timeout = BUILD_TIMEOUT   # (a build or tests: longer; the time limit doesn't count it either)
        from . import worktrees   # (a new worktree's background build: this one waits for it, not races it)
        waited = worktrees.wait_prebuild(work)
    passed, output = _sandboxed(Path(work).resolve(), command, timeout, lock_tests=lock_tests)
    if not passed:
        # (a test run by hand that has a check of its own: the check has fewer limits, and is the one that counts)
        named = [w for w in dict.fromkeys(re.findall(r"[A-Za-z0-9_.\-]+", command))
                 if (c := find(work, w)) and c.get("pattern") and not gone(work, w)]
        if named:
            output += (f"\n(A command you run yourself can't delete or rename files in the work folder, and a test that "
                       f"saves a file that way fails here for that alone. Run it as a check instead: run_check "
                       f"{named[0]}.)")
    output = waited + output
    short = command if len(command) <= 60 else command[:57] + "..."
    return (f"$ {command}\n{'(it worked)' if passed else '(it failed)'}\n{output}",
            f"{short}: {'worked' if passed else 'failed'}")


def _sandboxed(folder: Path, command: str, timeout: int, own: bool = False, lock_tests: bool = False) -> tuple[bool, str]:
    """Run command with zsh in folder, inside the sandbox (_profile). (worked, output: its end if it's long)."""
    with tempfile.NamedTemporaryFile("w", suffix=".sb", delete=False) as f:
        f.write(_profile(folder, own, lock_tests))
        profile = f.name
    try:
        proc = subprocess.Popen(
            ["/usr/bin/sandbox-exec", "-f", profile, "/bin/zsh", "-c", command],
            cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True, errors="replace",
            env={**os.environ, "TERM": "dumb", "GIT_CONFIG_NOSYSTEM": "1"}, start_new_session=True,
        )
        try:
            output, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)  # it and everything it started
            proc.communicate()
            raise CheckError(f"That took longer than {timeout} seconds and was stopped.")
    finally:
        os.unlink(profile)
    output = (output or "").strip()
    if len(output) > MAX_OUTPUT:   # its error lines kept (a parallel build's first error can be far from the end)
        errors = list(dict.fromkeys(l.strip() for l in output.splitlines()
                                    if re.search(r"\b(error|fatal|undefined|FAILED)\b", l, re.I)))[:40]
        head = "\n".join(errors)[: MAX_OUTPUT // 2]
        output = ("(Long output. Its error lines:)\n" + head + "\n\n(…and its end:)\n" if head else "... (the start cut)\n") \
            + output[-(MAX_OUTPUT - len(head)):]
    return proc.returncode == 0, (output or "(no output)") + ("" if proc.returncode == 0 else f"\n(exit {proc.returncode})")
