"""Work in a new worktree (the Ask tab's switch): a git worktree of the work folder's repo, on the Desktop.

Code AI makes it (the program, never the model: the model still can't run git), when the question is asked, then the
question works in it: ~/Desktop/<folder>-<name>, on a new branch of the same name, from the picked folder's current
commit. <name> is the one given (the Name field, or "name" over MCP), or else made from the prompt's first words
("Rename the jump hill" -> my-game-rename-the-jump-hill).

If that folder is already a worktree of the same repo, it's used as it is (the user, 2026-11-28): tasks with the same
name share one worktree, each carrying on from the one before; different names, different worktrees. A folder there
that isn't one of the repo's worktrees is left alone, and the new one is <...>-2, -3 ...
"""

import os
import re
import threading
import time

import subprocess
from pathlib import Path

DESKTOP = Path.home() / "Desktop"
SKIP = set("a an the and or but to of in on at for with from by is are be it its this that these those please "
           "can could would should will just some any all into onto about then so as make makes do does".split())


def slug(text: str, words: int = 5) -> str:
    """A short folder-and-branch name from a name or a prompt: lower case, words joined by -, no small words."""
    found = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in SKIP]
    out = ""
    for w in found[:words]:
        if len(out) + len(w) + 1 > 40:
            break
        out = f"{out}-{w}" if out else w
    return out


class WorktreeError(Exception):
    pass


def _git(folder: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, errors="replace", timeout=120)
    if p.returncode:
        raise WorktreeError((p.stderr or p.stdout).strip().splitlines()[-1] if (p.stderr or p.stdout).strip()
                            else f"git {args[0]} failed")
    return p.stdout.strip()


def plan(folder: str, name: str = "", prompt: str = "") -> dict:
    """The worktree a question would get from this folder: {path, branch, from, name, existing}. Makes nothing.
    name: the one given, else made from the prompt (else just the folder's name)."""
    where = Path(folder).expanduser().resolve()
    try:
        top = Path(_git(where, "rev-parse", "--show-toplevel"))
    except (WorktreeError, OSError):
        raise WorktreeError("That folder isn't in a git repo, so it can't have a worktree.")
    current = _git(top, "rev-parse", "--abbrev-ref", "HEAD")
    branches = set(_git(top, "branch", "--format=%(refname:short)").splitlines())
    trees = _worktrees(top)   # {path: branch} of the repo's worktrees
    if any(not Path(p).exists() for p in trees):
        # (2026-11-28: story1 and story2 were "reused" from git's records of worktrees whose folders had been deleted,
        # so the model got a folder that wasn't there. Git forgets those, and the name is made afresh below.)
        _git(top, "worktree", "prune")
        trees = _worktrees(top)
    sub = where.relative_to(top)
    inside = str(sub) if str(sub) != "." else ""
    tag = slug(name) if (name or "").strip() else slug(prompt)
    # named after the main repo's folder, even when the picked folder is one of its worktrees (so a worktree made from
    # ~/Desktop/my-game-fix-1 is my-game-fix-2, not my-game-fix-1-fix-2)
    common = _git(top, "rev-parse", "--path-format=absolute", "--git-common-dir")
    base = Path(common).parent.name if common.endswith("/.git") and inside == "" else where.name
    name = f"{base}-{tag}" if tag else base
    for n in range(1, 100):
        candidate = name if n == 1 else f"{name}-{n}"
        path = (DESKTOP / candidate).resolve()
        if str(path) in trees:   # one of this repo's worktrees already: use it
            return {"path": str(path), "branch": trees[str(path)], "from": current, "repo": str(top),
                    "inside": inside, "existing": True, "name": tag}
        if not path.exists() and (candidate not in branches or candidate not in trees.values()):
            # (a branch of that name with no worktree, left when its folder was deleted: checked out again as it is)
            return {"path": str(DESKTOP / candidate), "branch": candidate, "from": current,
                    "repo": str(top), "inside": inside, "existing": False, "name": tag,
                    "new_branch": candidate not in branches}
    raise WorktreeError(f"No free name for a worktree of {name} on the Desktop.")


def _worktrees(top: Path) -> dict:
    """The repo's worktrees: {full path: branch (or the commit, when detached)}."""
    trees, path = {}, None
    for line in _git(top, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = str(Path(line[9:]).resolve())
            trees[path] = ""
        elif path and line.startswith("branch "):
            trees[path] = line[7:].removeprefix("refs/heads/")
        elif path and line.startswith("HEAD ") and not trees[path]:
            trees[path] = line[5:12]
    return trees


def make(folder: str, name: str = "", prompt: str = "") -> dict:
    """Make it (or, when it's there already, use it): plan()'s worktree, on its new branch from the folder's current
    commit. Its work folder: the same folder inside it as the one picked (the repo's top, usually)."""
    p = plan(folder, name, prompt)
    if not p["existing"]:
        if p.get("new_branch", True):
            _git(Path(p["repo"]), "worktree", "add", p["path"], "-b", p["branch"], "HEAD")
        else:
            _git(Path(p["repo"]), "worktree", "add", p["path"], p["branch"])
    p["work"] = str(Path(p["path"]) / p["inside"]) if p["inside"] else p["path"]
    return p


# ---------- what's different from the last commit (Code AI's own look: the model never runs git) ----------

def changed(folder: str) -> dict | None:
    """Every file under this folder's repo that differs from its last commit (changed, new or deleted), however it
    came to (an edit tool, or a command's sed: 2026-11-30, only the edit tools' changes were counted, so work done with
    commands got no final check): {path from the repo's top: a hash of what's there now, "" when it's gone}. None when
    the folder isn't in a git repo."""
    import hashlib
    try:
        top = Path(_git(Path(folder), "rev-parse", "--show-toplevel"))
        p = subprocess.run(["git", "-C", str(top), "status", "--porcelain", "-z", "--untracked-files=all"],
                           capture_output=True, text=True, errors="replace", timeout=120)
    except (WorktreeError, OSError, subprocess.SubprocessError):
        return None
    if p.returncode:
        return None
    out, parts, i = {}, p.stdout.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        names = [entry[3:]]
        if entry[0] in "RC" or entry[1] in "RC":   # (renamed or copied: the name it had comes next)
            names.append(parts[i] if i < len(parts) else "")
            i += 1
        for name in filter(None, names):
            file = top / name
            try:
                out[name] = hashlib.sha1(file.read_bytes()).hexdigest() if file.is_file() else ""
            except OSError:
                out[name] = ""
    return out


def committed(folder: str, name: str) -> str | None:
    """A file's text in the repo's last commit (name: its path from the repo's top), or None if it wasn't there."""
    try:
        p = subprocess.run(["git", "-C", str(folder), "show", f"HEAD:{name}"], capture_output=True, text=True,
                           errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def uncommitted(folder: str) -> tuple[str, dict]:
    """What's different in this folder's repo from its last commit, as a diff (changed, new and deleted files), and
    {path: the file as it was at the last commit, "" for a new one}. ("", {}) when it isn't in a git repo."""
    try:
        top = _git(Path(folder), "rev-parse", "--show-toplevel")
    except (WorktreeError, OSError, subprocess.SubprocessError):
        return "", {}
    run = lambda *a: subprocess.run(["git", "-C", top, *a], capture_output=True, text=True, errors="replace",
                                    timeout=120).stdout
    parts = run("status", "--porcelain", "-z", "--untracked-files=all").split("\0")
    diff, before, i = run("diff", "HEAD", "--no-color"), {}, 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        name = entry[3:]
        if entry[0] in "RC" or entry[1] in "RC":
            i += 1
        if entry[:2] == "??":   # (a new file: git diff HEAD leaves it out)
            diff += run("diff", "--no-index", "--no-color", "/dev/null", name)
            before[name] = ""
        else:
            before[name] = run("show", f"HEAD:{name}")
    return diff, before


# ---------- a new worktree's build, started at once in the background ----------
# A fresh worktree has no build folder, and building a game from nothing takes minutes. So when Code AI makes one
# (of a CMake project), it starts configuring and building it right away, while the model is still reading; a build the
# model runs then waits for that one (checks.py) instead of racing it in the same folder.

_prebuilds: dict[str, subprocess.Popen] = {}
_prebuild_lock = threading.Lock()


def prebuild(path: str) -> bool:
    """Start building a new worktree in the background (a CMake project with no build folder yet)."""
    folder = Path(path)
    # (a build folder with nothing to build from counts as none: one left half-made when Code AI was restarted
    # mid-build, 2026-12-01, and the task's first build failed)
    made = any((folder / "build" / f).exists() for f in ("Makefile", "build.ninja"))
    if not (folder / "CMakeLists.txt").exists() or made:
        return False
    cores = os.cpu_count() or 8
    command = f"cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j {cores}"
    from . import settings
    log = open(settings.folder("logs_dir") / f"prebuild-{folder.name}.log", "w")   # (Code AI's logs, not the worktree)
    with _prebuild_lock:
        _prebuilds[str(folder.resolve())] = subprocess.Popen(
            ["nice", "-n", "5", "/bin/sh", "-c", command], cwd=folder, stdout=log, stderr=subprocess.STDOUT)
    return True


def wait_prebuild(work: str) -> str:
    """Wait (up to 20 minutes) for the background build of the worktree this folder is in, if one is going.
    Returns a note for the model ("" when there was none to wait for)."""
    work = str(Path(work).resolve())
    with _prebuild_lock:
        found = next(((p, proc) for p, proc in _prebuilds.items() if work == p or work.startswith(p + "/")), None)
    if found is None:
        return ""
    path, proc = found
    if proc.poll() is not None:
        with _prebuild_lock:
            _prebuilds.pop(path, None)
        return ""
    began = time.time()
    try:
        proc.wait(timeout=1200)
    except subprocess.TimeoutExpired:
        return "(The new worktree's first build, started when it was made, is still going after 20 minutes.)\n"
    with _prebuild_lock:
        _prebuilds.pop(path, None)
    took = round(time.time() - began)
    how = "finished" if proc.returncode == 0 else "FAILED (run the build again to see why)"
    return f"(Waited {took} s for the worktree's first full build, started when it was made: it {how}.)\n"
