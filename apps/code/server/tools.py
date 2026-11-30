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
MAX_LIST, MAX_FOUND, MAX_MATCHES = 300, 200, 100
MAX_LINES, MAX_BYTES, SEARCH_FILE_BYTES = 800, 200_000, 2_000_000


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
        allowed = ", ".join(f["path"] for f in folders())
        raise ToolError(f"{path} is outside the folders you may look at ({allowed}).")
    if not path.exists():
        if new_ok and path.parent.is_dir():
            return path
        if new_folders_ok:   # (move_file: its new folders are made, inside the allowed ones)
            there = next((d for d in path.parents if d.exists()), None)
            if there is not None and there.is_dir() and any(there == r or r in there.parents for r in roots):
                return path
        raise ToolError(f"{path} doesn't exist." + (" Its folder doesn't either." if new_ok else ""))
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
    text = f"{folder}:\n" + ("\n".join(lines) or "(empty)") + more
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
            found.append(str(p))
            if len(found) >= MAX_FOUND:
                break
    more = f"\n(stopped at {MAX_FOUND})" if len(found) >= MAX_FOUND else ""
    return ("\n".join(found) or f"No files named like '{name}' under {folder}.") + more, f"{len(found)} found"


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
    end = min(int(end_line or 0) or start + MAX_LINES - 1, start + MAX_LINES - 1, len(lines))
    body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))[:MAX_BYTES]
    note = f"\n(lines {start}-{end} of {len(lines)}; ask for more with start_line)" if end < len(lines) or start > 1 else ""
    return f"{file}:\n{body}{note}", f"{end - start + 1 if lines else 0} lines"


def search(pattern: str, path: str = "") -> tuple[str, str]:
    folder = _resolve(path)
    try:
        regex = re.compile(pattern, re.I)
    except re.error as err:
        raise ToolError(f"That pattern isn't a valid regular expression: {err}")
    files = [folder] if folder.is_file() else _walk(folder)
    matches, rest = [], {}   # rest: past MAX_MATCHES, each file's count (so it knows where else to look)
    for p in files:
        try:
            if p.stat().st_size > SEARCH_FILE_BYTES or not _is_text(p):
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    if len(matches) < MAX_MATCHES:
                        matches.append(f"{p}:{n}: {line.strip()[:200]}")
                    else:
                        rest[p] = rest.get(p, 0) + 1
        except OSError:
            continue
    more = ""
    if rest:   # (2026-11-29: "stopped at 100" left it guessing what it missed)
        where = sorted(rest.items(), key=lambda kv: -kv[1])
        more = (f"\n(Only the first {MAX_MATCHES} lines are shown. {sum(rest.values())} more in {len(rest)} file(s): "
                + ", ".join(f"{f} ({k})" for f, k in where[:30]) + (" …" if len(where) > 30 else "")
                + ". Search a narrower path or pattern to see them.)")
    return ("\n".join(matches) or f"No lines match '{pattern}' under {folder}.") + more, f"{len(matches) + sum(rest.values())} matches"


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


def _check_writable(path: Path) -> None:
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
    return f"Wrote {file} ({what}){note}.", f"wrote it ({what})"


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
    return f"Deleted {file} ({what}). It's backed up: Undo puts it back.", what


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
    return f"Moved {file} to {to} ({what}). Undo puts it back.", what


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
            return (f"Changed {file} lines {n + 1}-{n + len(want)} ({what}). Your old_text's spaces were off, so it "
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
            return (f"Changed {file} line {hits[0] + 1} ({what}). Your old_text's indent was off, so it was matched "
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
        raise ToolError(f"old_text isn't in {file} exactly as given (spaces and line breaks count).{hint} "
                        "Copy old_text exactly from the file, without the line numbers.")
    if count > 1:
        raise ToolError(f"old_text is in {file} {count} times: include more lines around it so it's only once.")
    what = changes.write(file, text.replace(old_text, new_text, 1))
    return f"Changed {file} ({what}).", f"changed it ({what})"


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


_PATH = {"type": "string", "description": "A full path (~ is fine) inside an allowed folder"}

DEFINITIONS = [
    _tool("list_files", "List the files and folders in a folder.", {"path": _PATH}, ["path"]),
    _tool("find_files", "Find files by name anywhere under a folder. * and ? work as wildcards.",
          {"name": {"type": "string"}, "path": _PATH}, ["name", "path"]),
    _tool("read_file", "Read a text file, with line numbers (800 lines at a time).",
          {"path": _PATH, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
    _tool("search", "Search text files under a folder (or one file) for lines matching a regular expression "
          "(case doesn't matter).", {"pattern": {"type": "string"}, "path": _PATH}, ["pattern", "path"]),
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
        return checks.run_command(work[0]["path"], command, max(5, min(int(timeout or 300), checks.MOST_SECONDS)))
    except checks.CheckError as err:
        raise ToolError(str(err))


_RUN = {"list_files": list_files, "find_files": find_files, "read_file": read_file, "search": search,
        "run_check": run_check}
_EDIT = {"write_file": write_file, "replace_in_file": replace_in_file, "make_runnable": make_runnable}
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
                        "run its tests, build it. After changing files, run something that shows they work, and fix "
                        "what fails before you finish. Commands can't delete or move your files"
                        + (" (delete_file and move_file do that)" if can_delete else "") + ", reach the internet "
                        "or use git. Builds: use all the computer's cores (e.g. cmake --build build -j "
                        f"{os.cpu_count() or 8}) and build only what you need (--target NAME) when you can; time spent "
                        "running commands doesn't count against your time limit.")
        listed = checks.for_folder(work_folder) if can_build else []
        if listed:
            allowed += ("\nChecks you can run here with run_check (to test your work; run one after changing files "
                        "and fix what it reports before you finish):\n" + "\n".join(
                            f"  - {c['name']}: {c.get('about') or c['command']}" for c in listed))
    if can_edit:
        rights = (
            "For this question you may also change files, with write_file, replace_in_file and make_runnable, "
            "inside the same folders. Read a file before changing it, change only what the question needs, and "
            "prefer replace_in_file for small changes. "
            + ("You may also delete, move and rename files in your work folder (it's your own worktree), with "
               "delete_file and move_file: each is backed up first and Undo puts it back. " if can_delete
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
