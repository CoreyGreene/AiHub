"""What the model can look at: read-only tools over the folders settings.local.json allows ("folders").

    list_files(path)                     a folder's files and folders
    find_files(name, path)               files whose name matches (* and ? wildcards), anywhere under a folder
    read_file(path, start_line, end_line)
    search(pattern, path)                lines matching a regular expression, in text files under a folder

With "Can change files" on (off by default), two more, each change backed up first so the answer can be undone:
    write_file(path, content)            make a file, or replace one whole
    replace_in_file(path, old_text, new_text)
Nothing is ever deleted. A path must be inside an allowed folder (symlinks followed first, so a link can't lead out).

Git is off limits, always (a hard rule, here in the tools, not just in what the model is told): nothing inside a
.git folder can be listed, read, searched or changed; .gitignore, .gitattributes and .gitmodules can't be changed;
and no script it writes or marks runnable may run git. There's no tool for running commands at all.
"""

import difflib
import fnmatch
import hashlib
import json
import shutil
import threading
import uuid
from collections import OrderedDict
from contextlib import contextmanager
import os
import re
from pathlib import Path

from . import checks, settings, syntax

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", "build", "DerivedData", ".Trash"}
MAX_LIST, MAX_FOUND, MAX_MATCHES = 300, 200, 50
MAX_LINES, MAX_BYTES, SEARCH_FILE_BYTES = 800, 200_000, 2_000_000
READ_LINES = 300   # lines from one read_file that gives no end_line (MAX_LINES when it asks for a range)
# (2026-11-30: 100 search lines and 800-line reads grew one research to 124,000 tokens. SWE-agent's tests: 50 search
# results at most and a 100-line file window did better than more.)


class ToolError(Exception):
    pass


_scope = threading.local()


@contextmanager
def scoped(paths: list[str] | None):
    """While a bulk job works, its tools see only its own folder (inside the allowed ones), on this thread only."""
    _scope.folders = [{"name": Path(p).name, "path": str(Path(p).expanduser().resolve())} for p in paths] if paths else None
    try:
        yield
    finally:
        _scope.folders = None


def inside_allowed(raw: str) -> Path | None:
    """raw as a folder inside one of the allowed folders, or None."""
    path = Path(raw or "").expanduser().resolve()
    roots = [Path(f["path"]) for f in folders()]
    return path if path.is_dir() and any(path == r or r in path.parents for r in roots) else None


def folders() -> list[dict]:
    """The allowed folders: [{name, path}], only those that exist (a bulk job's own folder while it works)."""
    if getattr(_scope, "folders", None):
        return _scope.folders
    out = []
    for f in settings.get().get("folders", []):
        path = Path(f["path"]).expanduser().resolve()
        if path.is_dir():
            out.append({"name": f.get("name", path.name), "path": str(path)})
    return out


def browse(raw: str = "", ext: str = "", include_files: bool = False) -> dict:
    """For the page's folder picker: the folders (and, with ext like ".json", those files) in a folder inside the
    allowed ones. No folder: the allowed folders themselves. up: the folder above, or "" at the top."""
    if not raw:
        return {"path": "", "name": "Your folders", "up": None,
                "folders": [{"name": f["name"], "path": f["path"]} for f in folders()], "files": []}
    path = inside_allowed(raw)
    if path is None:
        raise ToolError("That folder isn't inside your allowed ones.")
    roots = [Path(f["path"]) for f in folders()]
    up = "" if path in roots else str(path.parent)
    subs, files = [], []
    try:
        entries = sorted(path.iterdir(), key=lambda e: e.name.lower())
    except OSError as err:
        raise ToolError(f"Can't open {path}: {err.strerror}.")
    for e in entries:
        if e.name.startswith(".") or e.name in SKIP_DIRS:
            continue
        if e.is_dir():
            subs.append({"name": e.name, "path": str(e)})
        elif (include_files or (ext and e.suffix.lower() == ext.lower())) and e.is_file():
            files.append({"name": e.name, "path": str(e)})
    return {"path": str(path), "name": path.name, "up": up, "folders": subs, "files": files}


def _work() -> Path | None:
    """The one work folder its tools are fenced to (a task's, a bulk job's), or None with several folders."""
    scope = getattr(_scope, "folders", None)
    return Path(scope[0]["path"]) if scope and len(scope) == 1 else None


def _show(path) -> str:
    """A path as the model is shown it: from its work folder when it has one (short, and nothing long to miscopy:
    2026-11-30, it wrote 3cspacegame for 3dspacegame and lost turns), else in full."""
    work = _work()
    path = Path(path)
    if work is not None and (path == work or work in path.parents):
        return str(path.relative_to(work)) or "."
    return str(path)


def _miscopied(path: Path) -> Path | None:
    """A full path that isn't in the work folder but names a folder almost like it (the work folder's name, miscopied):
    the same file inside the work folder, when it's there."""
    work = _work()
    if work is None:
        return None
    for i, part in enumerate(path.parts):
        if part != work.name and difflib.SequenceMatcher(None, part, work.name).ratio() >= 0.8:
            fixed = work.joinpath(*path.parts[i + 1:])
            if fixed.exists():
                return fixed
    return None


def _nearest(path: Path) -> str:
    """For a path that doesn't exist: the files most like it in the work folder, as a hint."""
    work = _work()
    if work is None:
        return ""
    names = []
    for n, p in enumerate(_walk(work)):
        names.append(str(p.relative_to(work)))
        if n > 20000:
            break
    try:
        want = str(path.relative_to(work))
    except ValueError:
        want = path.name
    base = [x for x in names if os.path.basename(x).lower() == path.name.lower()]
    near = base[:3] or difflib.get_close_matches(want, names, n=3, cutoff=0.6) or [
        x for x in names if os.path.basename(x) in difflib.get_close_matches(
            path.name, list({os.path.basename(y) for y in names}), n=3, cutoff=0.7)][:3]
    return f" Did you mean: {', '.join(near)}?" if near else ""


def _resolve(raw: str, new_ok: bool = False, new_folders_ok: bool = False) -> Path:
    roots = [Path(f["path"]) for f in folders()]
    if not roots:
        raise ToolError("No folders are allowed (settings.local.json: folders).")
    raw = (raw or "").strip()
    path = Path(raw).expanduser()
    if not path.is_absolute():
        # a bare name like "Desktop" or "Desktop/notes.txt": one of the allowed folders by name
        first, _, rest = raw.partition("/")
        named = next((Path(f["path"]) for f in folders() if f["name"].lower() == first.lower()), None)
        path = (named / rest) if named else roots[0] / raw
    path = path.resolve()
    if ".git" in path.parts:
        raise ToolError("Git's own folder (.git) is off limits: the user does everything with Git themselves.")
    if not any(path == r or r in path.parents for r in roots):
        fixed = _miscopied(path)
        if fixed is None:
            allowed = ", ".join(f["path"] for f in folders())
            raise ToolError(f"{path} is outside the folders you may look at ({allowed})."
                            + (" Give paths from your work folder, like src/main.py." if _work() else ""))
        path = fixed
    if not path.exists():
        if new_ok and path.parent.is_dir():
            return path
        if new_folders_ok:   # (move_file: its new folders are made, inside the allowed ones)
            there = next((d for d in path.parents if d.exists()), None)
            if there is not None and there.is_dir() and any(there == r or r in there.parents for r in roots):
                return path
        raise ToolError(f"{_show(path)} doesn't exist." + (" Its folder doesn't either." if new_ok else "")
                        + _nearest(path))
    return path


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


def list_files(path: str = "") -> tuple[str, str]:
    folder = _resolve(path)
    if not folder.is_dir():
        raise ToolError(f"{folder} is a file, not a folder: use read_file.")
    entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    entries = [p for p in entries if p.name not in (".DS_Store", ".git")]
    lines = []
    for p in entries[:MAX_LIST]:
        try:
            lines.append(f"{p.name}/" if p.is_dir() else f"{p.name}  ({_size(p.stat().st_size)})")
        except OSError:
            lines.append(p.name)
    more = f"\n... and {len(entries) - MAX_LIST} more" if len(entries) > MAX_LIST else ""
    text = f"{_show(folder)}:\n" + ("\n".join(lines) or "(empty)") + more
    return text, f"{len(entries)} items"


def _walk(folder: Path):
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            yield Path(root) / name


def find_files(name: str, path: str = "") -> tuple[str, str]:
    folder = _resolve(path)
    pattern = name if any(c in name for c in "*?[") else f"*{name}*"
    found = []
    for p in _walk(folder):
        if fnmatch.fnmatch(p.name.lower(), pattern.lower()):
            found.append(_show(p))
            if len(found) >= MAX_FOUND:
                break
    more = f"\n(stopped at {MAX_FOUND})" if len(found) >= MAX_FOUND else ""
    return ("\n".join(found) or f"No files named like '{name}' under {_show(folder)}.") + more, f"{len(found)} found"


def _is_text(path: Path) -> bool:
    with open(path, "rb") as f:
        return b"\0" not in f.read(4096)


def read_file(path: str, start_line: int = 1, end_line: int = 0) -> tuple[str, str]:
    file = _resolve(path)
    if file.is_dir():
        raise ToolError(f"{file} is a folder: use list_files.")
    if not _is_text(file):
        raise ToolError(f"{file} isn't a text file ({_size(file.stat().st_size)}).")
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    start = max(int(start_line or 1), 1)
    end = min(int(end_line or 0) or start + READ_LINES - 1, start + MAX_LINES - 1, len(lines))
    body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))[:MAX_BYTES]
    note = (f"\n(lines {start}-{end} of {len(lines)}; for more, give start_line and end_line: up to {MAX_LINES} lines "
            "at a time. Read only the part you need: search finds the line numbers.)"
            if end < len(lines) or start > 1 else "")
    return f"{_show(file)} ({len(lines)} lines):\n{body}{note}", f"{end - start + 1 if lines else 0} lines"


def forget_seen() -> None:
    """A new conversation, or a file changed: no search line counts as already seen (see search)."""
    _scope.seen = set()


def search(pattern: str, path: str = "") -> tuple[str, str]:
    folder = _resolve(path)
    try:
        regex = re.compile(pattern, re.I)
    except re.error as err:
        raise ToolError(f"That pattern isn't a valid regular expression: {err}")
    files = [folder] if folder.is_file() else _walk(folder)
    found, counts = [], {}   # every matching line (file, number, text), and each file's count
    for p in files:
        try:
            if p.stat().st_size > SEARCH_FILE_BYTES or not _is_text(p):
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    found.append((_show(p), n, line.strip()[:200]))
                    counts[_show(p)] = counts.get(_show(p), 0) + 1
        except OSError:
            continue
    if not found:
        return f"No lines match '{pattern}' under {_show(folder)}.", "0 matches"
    # Lines an earlier search in this conversation already showed aren't shown again when they're most of the result
    # (2026-11-30: about 20 overlapping searches in a row; the search breaker only caught the very same call).
    seen = getattr(_scope, "seen", None)
    if seen is None:
        seen = _scope.seen = set()
    # (They're still shown: 2026-11-30, hidden, it asked again and again, 42 searches for 7 edits. It's only told.)
    new = [m for m in found if (m[0], m[1]) not in seen]
    shown = found[:MAX_MATCHES]
    tail = ""
    if len(found) >= 10 and len(new) <= len(found) / 5:
        tail = (f"\n(Nothing much new: {len(found) - len(new)} of these {len(found)} lines were in your earlier "
                "searches too. You have what searching can tell you here: decide, and make the change.)")
    seen.update((m[0], m[1]) for m in shown)
    out, last = [], None
    for name, n, text in shown:   # (grouped by file: its path once, not on every line)
        if name != last:
            out.append(name)
            last = name
        out.append(f"  {n}: {text}")
    more = ""
    if len(found) > len(shown):   # (2026-11-29: "stopped at 100" left it guessing what it missed)
        rest = {}
        for name, n, _ in found[len(shown):]:
            rest[name] = rest.get(name, 0) + 1
        where = sorted(rest.items(), key=lambda kv: -kv[1])
        more = (f"\n(Only the first {len(shown)} of {len(found)} matching lines are shown. The rest: "
                + ", ".join(f"{f} ({k})" for f, k in where[:30]) + (" …" if len(where) > 30 else "")
                + ". Search one of those files, or a narrower pattern, to see them.)")
    return "\n".join(out) + more + tail, f"{len(found)} matches" + (f", {len(new)} new" if tail else "")


# ---------- changing files (only with "Can change files" on) ----------

NO_WRITE = {".git", ".venv", "node_modules", "__pycache__"}
GIT_FILES = {".gitignore", ".gitattributes", ".gitmodules", ".git"}
# A git command in a script: "git" as a word followed by a space (git status, /usr/bin/git push, $(git ...)).
GIT_COMMAND = re.compile(r"(^|[\s;&|(`/])git\s", re.MULTILINE)


def _refuse_git_script(path: Path, text: str, runnable: bool = False) -> None:
    """A script (runnable, a #! first line, or .command / .sh / .zsh) that would run git is never written."""
    script = runnable or text.startswith("#!") or path.suffix in RUNNABLE
    if script and GIT_COMMAND.search(text):
        raise ToolError("Scripts that run git aren't allowed: the user does everything with Git themselves.")
MAX_WRITE = 1_000_000
RUNNABLE = {".command", ".sh", ".zsh", ".bash"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_editor_lock = threading.Lock()
_editor_writes: OrderedDict[Path, tuple[str, str]] = OrderedDict()


class Changes:
    """The files one answer changed, each backed up first (in backups/<id>/), so the answer can be undone."""

    def __init__(self):
        self.id = uuid.uuid4().hex
        self.files: list[dict] = []   # {path, existed, backup, after, diff}

    def _entry(self, path: Path) -> dict:
        """This file's record, made (and the file backed up) the first time this answer changes it."""
        for f in self.files:
            if f["path"] == str(path):
                return f
        folder = settings.folder("backups_dir") / self.id
        folder.mkdir(parents=True, exist_ok=True)
        entry = {"path": str(path), "existed": path.exists(), "backup": "", "before": ""}
        if path.exists():
            backup = folder / f"{len(self.files)}-{path.name}"
            shutil.copy2(path, backup)
            entry["backup"] = str(backup)
            entry["before"] = path.read_text(encoding="utf-8", errors="replace") if _is_text(path) else ""
        self.files.append(entry)
        return entry

    def write(self, path: Path, text: str, runnable: bool = False, *,
              mark_scripts: bool = True, author: str = "ai") -> str:
        _refuse_git_script(path, text, runnable or (not mark_scripts and bool(path.stat().st_mode & 0o111)))
        entry = self._entry(path)
        with _editor_lock:
            path.write_text(text, encoding="utf-8")
            entry["after"] = _sha(path.read_bytes())
            _editor_writes[path] = (entry["after"], author)
            _editor_writes.move_to_end(path)
            if len(_editor_writes) > 512:
                _editor_writes.popitem(last=False)
        # asked for, or a script (a #! first line, or .command / .sh / .zsh): marked runnable
        is_script = text.startswith("#!") or path.suffix in RUNNABLE
        made = self._runnable(path, entry) if runnable or (mark_scripts and is_script) else False
        diff = difflib.unified_diff(entry["before"].splitlines(), text.splitlines(),
                                    "before" if entry["existed"] else "(new file)", path.name, lineterm="", n=2)
        entry["diff"] = "\n".join(list(diff)[2:])[:20000]
        added = sum(1 for l in entry["diff"].splitlines() if l.startswith("+"))
        removed = sum(1 for l in entry["diff"].splitlines() if l.startswith("-"))
        return f"+{added} -{removed} lines" + (", made runnable" if made else "")

    def delete(self, path: Path, top: Path) -> str:
        """Delete a file, backed up first like any change (Undo puts it back); folders it leaves empty go too, up to
        top (the work folder)."""
        entry = self._entry(path)
        lines = len(entry["before"].splitlines())
        path.unlink()
        entry.update(after="", deleted=True)
        entry["diff"] = "\n".join("-" + l for l in entry["before"].splitlines())[:20000] if entry["before"] else ""
        gone, folder = [], path.parent
        while folder != top and top in folder.parents and not any(folder.iterdir()):
            folder.rmdir()
            gone.append(folder.name)
            folder = folder.parent
        return f"deleted ({lines} lines)" + (f"; its empty folder {'/'.join(reversed(gone))} too" if gone else "")

    def move(self, path: Path, to: Path, top: Path) -> str:
        """Move (rename) a file, as a delete and a new file, both kept (Undo takes the new one away and puts the old
        one back); folders it leaves empty go too, up to top (the work folder)."""
        old = self._entry(path)
        new = self._entry(to)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(to))
        old.update(after="", deleted=True, moved_to=str(to), diff=f"(moved to {to})")
        new.update(after=_sha(to.read_bytes()), moved_from=str(path), diff=f"(moved from {path})")
        gone, folder = [], path.parent
        while folder != top and top in folder.parents and not any(folder.iterdir()):
            folder.rmdir()
            gone.append(folder.name)
            folder = folder.parent
        return f"moved to {to}" + (f"; its empty folder {'/'.join(reversed(gone))} went" if gone else "")

    def before(self, path: Path) -> str | None:
        """A file's text as it was before this answer first changed it (None: not changed by it, or not text)."""
        entry = next((f for f in self.files if f["path"] == str(path)), None)
        return entry["before"] if entry and entry["existed"] and entry["before"] else None

    def restore(self, path: Path) -> str:
        """Put a file back as it was before this answer first changed, deleted or made it."""
        entry = next((f for f in self.files if f["path"] == str(path)), None)
        if entry is None:
            raise ToolError("not changed")
        if entry["existed"]:
            path.parent.mkdir(parents=True, exist_ok=True)   # (a deleted file's folder may have gone with it)
            shutil.copy2(entry["backup"], path)
            entry.update(after=_sha(path.read_bytes()), diff="")
            entry.pop("deleted", None)
            entry.pop("moved_to", None)
            return ("put back as it was before you changed it: every change you made to it is gone, the ones "
                    "that worked too, so make again the ones the task needs")
        if path.exists():
            path.unlink()
        entry.update(after="", diff="", deleted=True)
        return "it was a new file of yours, so it's gone again"

    def make_runnable(self, path: Path) -> bool:
        """Mark a file runnable (chmod +x). False if it already was."""
        _refuse_git_script(path, path.read_text(encoding="utf-8", errors="replace"), runnable=True)
        entry = self._entry(path)
        made = self._runnable(path, entry)
        entry["after"] = _sha(path.read_bytes())
        entry.setdefault("diff", "")
        return made

    def _runnable(self, path: Path, entry: dict) -> bool:
        mode = path.stat().st_mode
        if mode & 0o111 == 0o111:
            return False
        path.chmod(mode | 0o111)
        entry["runnable"] = True
        return True

    def summary(self) -> list[dict]:
        """What the page and History keep: path, new or changed, made runnable, the diff, and what Undo needs."""
        keys = ("path", "existed", "backup", "after", "diff", "runnable", "deleted", "moved_to", "moved_from")
        return [{k: f[k] for k in keys if k in f} for f in self.files]


# A test file, by its path: in a test or tests folder, or named fooTest.cpp, foo_test.py, test_foo.py, foo.spec.js.
TEST_FILE = re.compile(r"(?i:(^|[/_.\-])tests?([/_.\-]|$)|_spec\.|\.spec\.)|[a-z0-9]Tests?\.\w+$")


def lock_tests(on: bool) -> None:
    """While on (a fix turn after a failed final check: jobs._final_fix), test files can't be changed, by an edit tool
    or by a command. The user, 2026-11-30: a failing driveTest was "fixed" by halving what its checks asked for. A test
    may be updated while the work is done; once it has failed, the code is fixed, or the user is asked."""
    _scope.tests_locked = bool(on)


def tests_locked() -> bool:
    return bool(getattr(_scope, "tests_locked", False))


def is_test(path) -> bool:
    work = _work()
    path = Path(path)
    name = str(path.relative_to(work)) if work is not None and work in path.parents else str(path)
    return bool(TEST_FILE.search(name)) and "build" not in Path(name).parts


TESTS_LOCKED = ("{name} is a test, and a test can't be changed in a fix turn: fix the code it tests, so it passes as it "
                "is. If you're sure the test itself is wrong, or the task can't be done without changing what it checks, "
                "call needs_you and say why: the user decides.")


def _check_writable(path: Path) -> None:
    if tests_locked() and is_test(path):
        raise ToolError(TESTS_LOCKED.format(name=_show(path)))
    if path.name in GIT_FILES:
        raise ToolError(f"{path.name} belongs to Git: it's never changed (the user does everything with Git).")
    if any(part in NO_WRITE for part in path.parts):
        raise ToolError(f"{path} is inside a folder that's never changed ({', '.join(sorted(NO_WRITE))}).")
    if path.is_dir():
        raise ToolError(f"{path} is a folder.")
    if path.exists() and not path.is_file():
        raise ToolError(f"{path} isn't a regular file.")
    if path.exists() and not _is_text(path):
        raise ToolError(f"{path} isn't a text file: it won't be changed.")


class EditorConflict(ToolError):
    pass


def editor_file(raw: str) -> dict:
    file = _resolve(raw)
    _check_writable(file)
    with _editor_lock:
        with file.open("rb") as stream:
            data = stream.read(MAX_WRITE + 1)
        if len(data) > MAX_WRITE:
            raise ToolError("This file is too large for the editor (1 MB at most).")
        revision = _sha(data)
        written_revision, author = _editor_writes.get(file, ("", ""))
        if revision != written_revision:
            _editor_writes.pop(file, None)
            author = ""
    if b"\0" in data:
        raise ToolError("Pick a text file for the editor.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise ToolError("This file isn't saved as UTF-8 text.") from err
    return {"path": str(file), "text": text, "revision": revision, "author": author}


def save_editor(raw: str, text: str, revision: str) -> dict:
    current = editor_file(raw)
    if current["revision"] != revision:
        raise EditorConflict("The file changed on disk. Reload it before saving.")
    file = Path(current["path"])
    old = current["text"]
    if "\r\n" in old and "\n" not in old.replace("\r\n", ""):
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    if "\0" in text or len(text.encode("utf-8")) > MAX_WRITE:
        raise ToolError("The editor saves text files up to 1 MB.")
    if text != old:
        Changes().write(file, text, mark_scripts=False, author="you")
    return {**editor_file(raw), "syntax_error": syntax.check(file)}


NUMBERED = re.compile(r"^ *\d+  ")   # read_file's line numbers ("  223  text"), which models copy into what they write


def _unnumber(text: str) -> tuple[str, bool]:
    """Text with read_file's line numbers taken off, when every line that has anything on it starts with one."""
    lines = (text or "").split("\n")
    filled = [l for l in lines if l.strip()]
    if not filled or not all(NUMBERED.match(l) for l in filled):
        return text, False
    return "\n".join(NUMBERED.sub("", l, count=1) for l in lines), True


SHRINK_GUARD = 30   # an existing file this long or longer isn't replaced by one under half its length (write_file)


def write_file(path: str, content: str, changes: Changes, runnable: bool = False) -> tuple[str, str]:
    file = _resolve(path, new_ok=True)
    _check_writable(file)
    if len(content.encode()) > MAX_WRITE:
        raise ToolError("That's too big to write in one go (1 MB at most).")
    content, numbered = _unnumber(content)
    was = changes.before(file) if not file.exists() else None
    if was is not None:
        # (2026-11-30: refused a short rewrite of a 203-line README, it deleted the file and wrote 17 lines in its place)
        old, new = len(was.splitlines()), len(content.splitlines())
        if old >= SHRINK_GUARD and new < old / 2:
            raise ToolError(f"Not written: {file.name} had {old} lines before you deleted it, and you gave {new}. "
                            "restore_file puts it back as it was; then change the part you mean to with "
                            "replace_in_file.")
    if file.is_file() and _is_text(file):
        # the guard (2026-11-28: a model replaced a 261-line file with the 3 lines it meant to change)
        old = len(file.read_text(encoding="utf-8", errors="replace").splitlines())
        new = len(content.splitlines())
        if old >= SHRINK_GUARD and new < old / 2:
            raise ToolError(f"Not written: write_file replaces the WHOLE file, and {file.name} has {old} lines; you "
                            f"gave {new}. To change part of a file use replace_in_file (old_text copied exactly "
                            "from the file, without read_file's line numbers). Only use write_file with the whole "
                            "new file.")
    what = changes.write(file, content, runnable in (True, "true", "True", 1))
    note = " (read_file's line numbers taken off)" if numbered else ""
    return f"Wrote {_show(file)} ({what}){note}.", f"wrote it ({what})"


def delete_file(path: str, changes: Changes) -> tuple[str, str]:
    """Delete one file in the work folder (only offered in a worktree of the model's own: run's can_delete)."""
    file = _resolve(path)
    if file.is_dir():
        raise ToolError(f"{file} is a folder: delete the files in it one by one (an empty folder goes with its "
                        "last file).")
    if file.name in GIT_FILES or any(part in NO_WRITE for part in file.parts):
        raise ToolError(f"{file} is never deleted ({', '.join(sorted(NO_WRITE))} and Git's files are off limits).")
    if not file.is_file():
        raise ToolError(f"{file} isn't a regular file.")
    work = folders()
    top = Path(work[0]["path"]) if len(work) == 1 else file.parent
    what = changes.delete(file, top)
    return f"Deleted {_show(file)} ({what}). It's backed up: restore_file puts it back.", what


def move_file(path: str, new_path: str, changes: Changes) -> tuple[str, str]:
    """Move or rename one file in the work folder (only offered in a worktree of the model's own: can_delete)."""
    file = _resolve(path)
    if file.is_dir():
        raise ToolError(f"{file} is a folder: move the files in it one by one (an empty folder goes with its last "
                        "file).")
    if not file.is_file():
        raise ToolError(f"{file} isn't a regular file.")
    to = _resolve(new_path, new_ok=True, new_folders_ok=True)
    for f in (file, to):
        if f.name in GIT_FILES or any(part in NO_WRITE for part in f.parts):
            raise ToolError(f"{f} is off limits ({', '.join(sorted(NO_WRITE))} and Git's files are never changed).")
    if to.exists():
        raise ToolError(f"{to} is there already: it isn't replaced. Pick another name, or delete it first.")
    work = folders()
    top = Path(work[0]["path"]) if len(work) == 1 else file.parent
    what = changes.move(file, to, top)
    return f"Moved {_show(file)} to {_show(to)} ({what}). Undo puts it back.", what


def restore_file(path: str, changes: Changes) -> tuple[str, str]:
    """Put one file back as it was before this task changed it: a change gone wrong, or a delete it didn't mean. From
    its backup; a file changed only by a command (no backup) comes back from the repo's last commit (Code AI reads it:
    the model still never runs git)."""
    file = _resolve(path, new_ok=True, new_folders_ok=True)
    if file.name in GIT_FILES or any(part in NO_WRITE for part in file.parts):
        raise ToolError(f"{_show(file)} is off limits.")
    try:
        what = changes.restore(file)
    except ToolError:
        from . import worktrees
        work = _work()
        text = worktrees.committed(str(work), str(file.relative_to(work))) if work and work in file.parents else None
        if text is None:
            raise ToolError(f"{_show(file)} wasn't changed in this task, so there's nothing to put back.")
        file.parent.mkdir(parents=True, exist_ok=True)
        changes.write(file, text)
        what = ("put back as it was when your work began: every change you made to it is gone, the ones that "
                "worked too, so make again the ones the task needs")
    return f"{_show(file)}: {what}.", what


def make_runnable(path: str, changes: Changes) -> tuple[str, str]:
    file = _resolve(path)
    _check_writable(file)
    if changes.make_runnable(file):
        return f"{file} is runnable now.", "made it runnable"
    return f"{file} was already runnable.", "already runnable"


def replace_in_file(path: str, old_text: str, new_text: str, changes: Changes) -> tuple[str, str]:
    file = _resolve(path)
    _check_writable(file)
    try:
        text = file.read_text(encoding="utf-8")
    except UnicodeDecodeError as err:
        raise ToolError(f"{file} isn't saved as UTF-8 text, so it can't be edited here.") from err
    old_text, numbered = _unnumber(old_text)
    if numbered:
        new_text, _ = _unnumber(new_text)
    count = text.count(old_text) if old_text else 0
    if count == 0 and old_text.strip() and "\n" in old_text.strip():
        # several lines, right but for spaces (indent, ends of lines): if exactly one place in the file matches them
        # that way, change it there, shifting new_text's indent to the file's
        lines, want = text.split("\n"), [l.strip() for l in old_text.strip("\n").split("\n")]
        hits = [n for n in range(len(lines) - len(want) + 1)
                if all(lines[n + k].strip() == w for k, w in enumerate(want))]
        if len(hits) == 1:
            n = hits[0]
            first_old = next(l for l in old_text.strip("\n").split("\n"))
            shift = len(lines[n]) - len(lines[n].lstrip()) - (len(first_old) - len(first_old.lstrip()))
            new_lines = [(" " * shift + l if shift > 0 and l.strip() else l[-shift:] if shift < 0 and
                          l[:-shift].strip() == "" else l) for l in new_text.strip("\n").split("\n")]
            lines[n:n + len(want)] = new_lines
            what = changes.write(file, "\n".join(lines))
            return (f"Changed {_show(file)} lines {n + 1}-{n + len(want)} ({what}). Your old_text's spaces were off, so it "
                    "was matched line by line.", f"changed lines {n + 1}-{n + len(want)} ({what})")
    if count == 0 and old_text.strip() and "\n" not in old_text.strip():
        # one line, right but for the spaces at its start or end (models often get an indent wrong): if exactly one
        # line of the file matches it that way, change that line, keeping the file's own indent
        lines = text.split("\n")
        hits = [n for n, line in enumerate(lines) if line.strip() == old_text.strip()]
        if len(hits) == 1:
            # new_text one line or several (2026-11-28: a two-line replacement sent with 6 spaces for the file's 4
            # failed 12 times): its lines shifted by the difference, so they sit at the file's indent
            line = lines[hits[0]]
            have = len(line) - len(line.lstrip())
            sent = old_text.strip("\n")
            shift = have - (len(sent) - len(sent.lstrip()))
            new_lines = []
            for l in new_text.strip("\n").split("\n"):
                if shift > 0 and l.strip():
                    l = " " * shift + l
                elif shift < 0 and l[:-shift].strip() == "":
                    l = l[-shift:]
                new_lines.append(l)
            if len(new_lines) == 1:
                new_lines = [line[:have] + new_lines[0].strip()]
            lines[hits[0]:hits[0] + 1] = new_lines
            what = changes.write(file, "\n".join(lines))
            return (f"Changed {_show(file)} line {hits[0] + 1} ({what}). Your old_text's indent was off, so it was matched "
                    "by its text and your new lines were put at the file's indent.",
                    f"changed line {hits[0] + 1} ({what}; indent kept)")
    if count == 0:
        first = next((l.strip() for l in old_text.split("\n") if l.strip()), "")
        file_lines = text.splitlines()
        close = difflib.get_close_matches(first, [l.strip() for l in file_lines], n=1, cutoff=0.6)
        hint = ""
        if close:
            n = next(i for i, l in enumerate(file_lines, 1) if l.strip() == close[0])
            around = "\n".join(f"{k:>5}  {file_lines[k - 1]}" for k in range(max(1, n - 3), min(len(file_lines), n + 3) + 1))
            hint = (f" The closest is near line {n}; the file there (line numbers are read_file's, not part of the "
                    f"file):\n{around}\n")
        already = (" Your new_text is in the file already: this change may have been made before; read the file "
                   "before you send it again." if new_text.strip() and new_text.strip() in text else "")
        raise ToolError(f"old_text isn't in {_show(file)} exactly as given (spaces and line breaks count).{hint} "
                        f"Copy old_text exactly from the file, without the line numbers.{already}")
    if count > 1:
        raise ToolError(f"old_text is in {_show(file)} {count} times: include more lines around it so it's only once.")
    what = changes.write(file, text.replace(old_text, new_text, 1))
    return f"Changed {_show(file)} ({what}).", f"changed it ({what})"


def undo(files: list[dict]) -> list[str]:
    """Put an answer's files back as they were. A file changed again since is left alone (and said so)."""
    notes = []
    for f in reversed(files):
        path = Path(f["path"])
        now = path.read_bytes() if path.exists() else None
        if now is not None and f.get("after") and _sha(now) != f["after"]:
            notes.append(f"{path} was changed again since, so it was left as it is.")
            continue
        if f["existed"]:
            path.parent.mkdir(parents=True, exist_ok=True)   # (a deleted file's folder may have gone with it)
            shutil.copy2(f["backup"], path)
            notes.append(f"{path} is back as it was.")
        elif now is not None:
            path.unlink()
            notes.append(f"{path} was new, so it was removed.")
    return notes


def _tool(name, description, properties, required):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


_PATH = {"type": "string", "description": "A path inside an allowed folder: from your work folder when you have "
                                           "one (like src/main.py), else a full path (~ is fine)"}

DEFINITIONS = [
    _tool("list_files", "List the files and folders in a folder.", {"path": _PATH}, ["path"]),
    _tool("find_files", "Find files by name anywhere under a folder. * and ? work as wildcards.",
          {"name": {"type": "string"}, "path": _PATH}, ["name", "path"]),
    _tool("read_file", "Read a text file, with line numbers: 300 lines from start_line, or the range you give "
          "(start_line to end_line, up to 800 lines).",
          {"path": _PATH, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
    _tool("search", "Search text files under a folder (or one file) for lines matching a regular expression "
          "(case doesn't matter). Shows the first 50 matching lines, and counts for the rest.", {"pattern": {"type": "string"}, "path": _PATH}, ["pattern", "path"]),
]
EDIT_DEFINITIONS = [
    _tool("write_file", "Make a new text file, or replace a whole file's text. Read a file before replacing it. "
          "runnable: true marks it runnable (executable), for a script the user will run or double-click.",
          {"path": _PATH, "content": {"type": "string", "description": "The whole new text of the file"},
           "runnable": {"type": "boolean", "description": "Mark the file runnable (executable)"}},
          ["path", "content"]),
    _tool("make_runnable", "Mark a file as runnable (executable, like chmod +x): a script or a .command file the "
          "user can double-click. write_file can do it too, with runnable: true.", {"path": _PATH}, ["path"]),
    _tool("replace_in_file", "Change part of a text file: old_text (copied exactly from the file, found once) "
          "becomes new_text. Best for small changes.",
          {"path": _PATH, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
          ["path", "old_text", "new_text"]),
    _tool("restore_file", "Put one file back exactly as it was before you changed it in this task (every file is "
          "backed up before its first change): for a change that went wrong, or a file you deleted or overwrote and "
          "shouldn't have. Then make the change again, properly.", {"path": _PATH}, ["path"]),
]
DELETE_DEFINITION = _tool(
    "delete_file", "Delete a file in your work folder (it's your own worktree). It's backed up first, and Undo puts "
    "it back. One file at a time; a folder left empty goes with its last file.", {"path": _PATH}, ["path"])
MOVE_DEFINITION = _tool(
    "move_file", "Move or rename a file in your work folder (it's your own worktree): path becomes new_path (its "
    "folders are made as needed). Undo puts it back. One file at a time; a folder left empty goes with its last "
    "file. It doesn't change what refers to the file: update those yourself.",
    {"path": _PATH, "new_path": {"type": "string", "description": "Where it goes: the new path, its new name"}},
    ["path", "new_path"])
NEEDS_DEFINITION = _tool(
    "needs_you", "Stop and hand this to the user, when going on would mean forcing it: you can't find the cause; the "
    "only way to make a test pass is to change what it checks; the task asks for something that can't be done as "
    "written, or that you think is wrong; or you'd have to touch something you were told to leave. Say what's wrong, "
    "what you found, and the choices you see. The task is put on hold for them (not failed), with your work kept. "
    "Better than a pass you had to bend a rule for.",
    {"what": {"type": "string", "description": "What's wrong, what you found (files and lines), and the choices you "
                                                "see, with the one you'd pick"}}, ["what"])
EDITOR_DEFINITION = _tool("open_editor", "Open an existing text file in the user's live editor. "
                          "Use read_file separately for its contents.", {"path": _PATH}, ["path"])
CHECK_DEFINITION = _tool(
    "run_check", "Run one of this project's checks (the user set them: building, tests, a checker) to test your "
    "work, and get its output. Run one after changing files, and fix what it reports.",
    {"name": {"type": "string", "description": "The check's name, from the list you were given"}}, ["name"])


def run_check(name: str) -> tuple[str, str]:
    """The work folder's check by name, in the sandbox (checks.py). Only with a work folder."""
    work = folders()
    if len(work) != 1 or not checks.for_folder(work[0]["path"]):
        raise ToolError("There are no checks to run here (checks need a work folder that has some set).")
    try:
        return checks.run(work[0]["path"], name)
    except checks.CheckError as err:
        raise ToolError(str(err))


COMMAND_DEFINITION = _tool(
    "run_command", "Run a shell command (zsh) in your work folder to test your work: run a script or the program, "
    "run tests, build it. It runs in a sandbox: it can change files only in the work folder, can't delete or move "
    "your files (only build and cache folders), has no internet, and can't use git. You get its output back.",
    {"command": {"type": "string", "description": "The command, e.g. python3 src/app.py"},
     "timeout": {"type": "integer", "description": "Seconds before it's stopped (default 300; builds and tests "
                 "900; an hour at most)"}}, ["command"])


def run_command(command: str, timeout: int = checks.DEFAULT_TIMEOUT) -> tuple[str, str]:
    """A command the model chose, in the work folder's sandbox (checks.py). Only with a work folder."""
    work = folders()
    if len(work) != 1:
        raise ToolError("Commands need a work folder (pick one on the page).")
    try:
        # (5 s to an hour: whatever it asks, a stuck command can't hold the question up for longer)
        return checks.run_command(work[0]["path"], command, max(5, min(int(timeout or 300), checks.MOST_SECONDS)),
                                  lock_tests=tests_locked())
    except checks.CheckError as err:
        raise ToolError(str(err))


_RUN = {"list_files": list_files, "find_files": find_files, "read_file": read_file, "search": search,
        "run_check": run_check}
_EDIT = {"write_file": write_file, "replace_in_file": replace_in_file, "make_runnable": make_runnable,
         "restore_file": restore_file}
_KNOWN = {"path", "name", "pattern", "start_line", "end_line", "content", "old_text", "new_text", "runnable",
          "command", "timeout", "new_path"}
_ALIASES = {"folder": "path", "dir": "path", "directory": "path", "file": "path", "file_path": "path",
            "filename": "path", "query": "pattern", "regex": "pattern", "text": "content",
            "old": "old_text", "new": "new_text", "old_string": "old_text", "new_string": "new_text",
            "executable": "runnable", "cmd": "command", "shell": "command", "to": "new_path",
            "destination": "new_path", "dest": "new_path", "new_name": "new_path", "target": "new_path"}


def run(name: str, arguments: str, changes: Changes | None = None, can_run: bool = False,
        open_editor=None, can_build: bool = True, can_delete: bool = False) -> tuple[str, str, bool]:
    """Run a tool the model asked for: (result for the model, a short summary for the page, ok). changes: this
    answer's Changes when it may change files, else None. can_run: it may run commands (run_command)."""
    try:
        args = json.loads(arguments or "{}") if isinstance(arguments, str) else dict(arguments or {})
        allowed = {**_RUN, **(_EDIT if changes else {}), **({"run_command": run_command} if can_run else {}),
                   **({"delete_file": delete_file, "move_file": move_file} if changes and can_delete else {})}
        if open_editor is not None:
            def open_file(path: str) -> tuple[str, str]:
                file = editor_file(path)["path"]
                open_editor(file)
                return f"Opened {file} in the live editor.", "opened in the live editor"
            allowed["open_editor"] = open_file
        if name == "run_command" and not can_run:
            raise ToolError("Running commands is switched off for this question.")
        if not can_build and (name == "run_check" or (name == "run_command" and checks.BUILDING.search(
                str(args.get("command") or args.get("cmd") or "")))):
            raise ToolError("Building and running tests is switched off for this question: the user will build and "
                            "check it. Finish with what you changed instead.")
        if name in (*_EDIT, "delete_file", "move_file") and not changes:
            raise ToolError("Changing files is switched off for this question: say what you would change instead.")
        if name not in allowed:
            raise ToolError(f"There's no tool called {name}. The tools: {', '.join(allowed)}.")
        # small models sometimes name an argument differently ("folder" for "path"): read it the way it was meant
        if name == "read_file" and ("offset" in args or "limit" in args):
            # (2026-11-30: Qwen asked for {offset: 150, limit: 12}, other tools' names for a range; both were dropped,
            # so it got the file's first 300 lines, three times over)
            try:
                first = int(args.get("start_line") or args.get("offset") or 1)
                args.setdefault("start_line", first)
                if args.get("limit") and not args.get("end_line"):
                    args["end_line"] = first + int(args["limit"]) - 1
            except (TypeError, ValueError):
                pass
        args = {_ALIASES.get(k, k): v for k, v in args.items()}
        args = {k: v for k, v in args.items() if k in _KNOWN}
        if name in _EDIT or name in ("delete_file", "move_file"):
            args["changes"] = changes
        text, summary = allowed[name](**args)
        if name in ("write_file", "replace_in_file"):
            text, summary = _with_syntax(args.get("path", ""), text, summary)
        return text, summary, True
    except ToolError as err:
        return f"Error: {err}", str(err), False
    except (TypeError, ValueError) as err:
        return f"Error: those arguments don't fit {name} ({err}).", "wrong arguments", False
    except OSError as err:
        return f"Error: {err.strerror or err}", err.strerror or str(err), False


def _with_syntax(raw: str, text: str, summary: str) -> tuple[str, str]:
    """After an edit: is the file still valid (syntax.py)? Told to the model at once, so it fixes a broken edit."""
    try:
        problem = syntax.check(_resolve(raw))
    except ToolError:
        return text, summary
    if problem is None:
        return text, summary
    if not problem:
        return f"{text}\nSyntax check: fine.", f"{summary}; syntax fine"
    return (f"{text}\nSyntax check FAILED, the file isn't valid now. Fix it:\n{problem}",
            f"{summary}; syntax broken")


def own_worktree(folder: str) -> bool:
    """Is this folder in a git worktree (a checkout made beside the main one: its .git is a file, not a folder)?
    There the model may delete files (delete_file): it's its own branch, and the user reviews it before merging."""
    if not folder:
        return False
    here = Path(folder).expanduser().resolve()
    for d in (here, *here.parents):
        if (d / ".git").exists():
            return (d / ".git").is_file()
    return False


RUN_RULE = "After changing files, run something that shows they work, and fix what fails before you finish. "
CHECK_RULE = "(to test your work; run one after changing files and fix what it reports before you finish)"


def for_stories(text: str) -> str:
    """The instructions for a story of a split task: the project needn't build until the last one, so they mustn't say
    to fix whatever fails (2026-11-30: told both, Qwen went round in circles over whose errors were whose)."""
    return text.replace(RUN_RULE, "").replace(CHECK_RULE, "(to see how you stand: what another story will fix fails "
                                              "until then)")


def instructions(can_edit: bool = False, work_folder: str = "", can_run: bool = False, can_build: bool = True,
                 can_delete: bool = False) -> str:
    """What the model is told about itself and the folders, at the start of every question. work_folder: the
    conversation's one folder (its tools see only that one; the page's Work folder)."""
    allowed = "\n".join(f"- {f['name']}: {f['path']}" for f in folders()) or "- (none)"
    if work_folder:
        allowed = (f"- {work_folder} (your work folder: you can't see or change anything outside it; give paths "
                   "relative to it, like src/main.py)")
        if can_run and not can_build:   # (Build and test to check its work: off)
            allowed += ("\nYou can run shell commands in it with run_command, but don't build the project or run its "
                        "tests for this question: the user will build and check it. Builds and test runs are "
                        "switched off.")
        elif can_run:
            allowed += ("\nYou can run shell commands in it with run_command, to test your work: run what you wrote, "
                        "run its tests, build it. " + RUN_RULE + "Commands can't delete or move your files"
                        + (" (delete_file and move_file do that)" if can_delete else "") + ", reach the internet "
                        "or use git. Builds: use all the computer's cores (e.g. cmake --build build -j "
                        f"{os.cpu_count() or 8}) and build only what you need (--target NAME) when you can; time spent "
                        "running commands doesn't count against your time limit.")
        listed = checks.for_folder(work_folder) if can_build else []
        if listed:
            allowed += ("\nChecks you can run here with run_check " + CHECK_RULE + ":\n" + "\n".join(
                            f"  - {c['name']}: {c.get('about') or c['command']}" for c in listed))
    if can_edit:
        rights = (
            "For this question you may also change files, with write_file, replace_in_file and make_runnable, "
            "inside the same folders. Read a file before changing it, change only what the question needs, and "
            "prefer replace_in_file for small changes. Comments: touch only the one on a line you're changing "
            "anyway, and only the words in it that would now be untrue. Don't go through other files to update "
            "comments or notes that mention the old value or name: list those files in your closing note instead "
            "(2026-12-01: a two-number change became 85 files of comment edits). Don't add a comment about your "
            "change (who asked, the date, what it was before): Git shows that. If a change goes wrong, restore_file puts that file back as it "
            "was before you touched it (don't look for backups yourself). "
            + ("You may also delete, move and rename files in your work folder (it's your own worktree), with "
               "delete_file and move_file: each is backed up first and restore_file puts it back. A helper script you "
               "write for the job isn't part of the work: delete it before you finish. " if can_delete
               else "Nothing can be deleted or moved. ")
            + "When you're done, say which files you changed (deleted, moved) and what you changed in each.\n"
            "Runnable files: you can mark a file runnable (executable) yourself: write_file with runnable: true, or "
            "make_runnable for a file that's already there. Scripts with a #! first line, and .command, .sh and "
            ".zsh files, are marked runnable anyway. On this Mac, double-clicking a .py file opens it in an editor, "
            "so when the user wants something to run with a double-click, also write a .command file (#!/bin/bash, "
            "then the command, e.g. cd to the script's folder and run python3 on it) and mark it runnable; that's "
            "the file they double-click. Don't send them to Automator or the Terminal to do it. python3 on this Mac is "
            "Python 3.12 (Homebrew, with tkinter for windows and pop-ups): use python3, never /usr/bin/python3 "
            "(macOS's old 3.9)."
        )
    else:
        rights = ("You can't change, move or delete anything: if the question needs a change, show it (the code "
                  "or the new text) and say where it goes.")
    return (
        "You are a helpful coding assistant running locally on the user's Mac. You can look at files on this Mac "
        "with your tools (list_files, find_files, read_file, search), but only inside these folders:\n"
        f"{allowed}\n"
        f"{rights} When a question is about the user's files or projects, look first instead of guessing or "
        "telling them to do it themselves; say which files you looked at. When you write code, put it in a fenced "
        "code block with its language.\n"
        "Never do anything with Git: the user commits and backs up everything themselves. You can't open the .git "
        "folder or change .gitignore, and scripts you write must not run git. If a question asks for Git, say so "
        "and leave it to the user."
    )
