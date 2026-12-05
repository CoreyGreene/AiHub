"""Projects: a folder to index and the output folder its index goes in.

The list is kept in server/projects.local.json (this machine's paths, never committed). Saving a project also
writes <output>/finder.json, so an output folder always says what it is the index of.
"""

import json
import re
import time
from pathlib import Path

from . import settings

LIST = Path(__file__).resolve().parent / "projects.local.json"


class ProjectError(Exception):
    pass


def inside_allowed(raw: str) -> Path | None:
    """The folder, made absolute, if it is one of the picker's folders or inside one; otherwise None."""
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    roots = [Path(f["path"]) for f in settings.folders()]
    return path if any(path == r or r in path.parents for r in roots) else None


def browse(raw: str = "") -> dict:
    """For the page's folder picker. No folder: the top folders. up: the folder above, or "" at the top."""
    if not raw:
        return {"path": "", "name": "Your folders", "up": None, "folders": settings.folders()}
    path = inside_allowed(raw)
    if path is None or not path.is_dir():
        raise ProjectError("That folder isn't one you can pick from.")
    roots = [Path(f["path"]) for f in settings.folders()]
    skip = settings.skip()
    try:
        subs = [{"name": e.name, "path": str(e)} for e in sorted(path.iterdir(), key=lambda e: e.name.lower())
                if e.is_dir() and not e.name.startswith(".") and e.name not in skip]
    except OSError as err:
        raise ProjectError(f"Can't open {path}: {err.strerror}.")
    return {"path": str(path), "name": path.name, "up": "" if path in roots else str(path.parent), "folders": subs}


def make_folder(parent: str, name: str) -> str:
    base = inside_allowed(parent)
    name = (name or "").strip()
    if base is None or not base.is_dir():
        raise ProjectError("That folder isn't one you can pick from.")
    if not name or name.startswith(".") or "/" in name:
        raise ProjectError("Give the new folder a plain name.")
    new = base / name
    if new.exists():
        raise ProjectError(f"{name} is already there.")
    new.mkdir()
    return str(new)


def _owner(out: Path) -> str | None:
    """Which folder an output folder already holds the index of (its finder.json), if any."""
    try:
        return json.loads((out / "finder.json").read_text()).get("source")
    except (OSError, ValueError):
        return None


def default_output(source: str) -> str:
    """<output_root>/<the indexed folder's name>; name-2, name-3 ... if that one is another folder's index."""
    src = Path(source).expanduser().resolve()
    root = settings.output_root()
    taken = {p["output"]: p["source"] for p in _read()}
    for n in range(1, 100):
        out = root / (src.name if n == 1 else f"{src.name}-{n}")
        if taken.get(str(out), str(src)) != str(src):
            continue  # another project's output
        if not out.exists() or _owner(out) == str(src):
            return str(out)
        if out.is_dir() and not any(e for e in out.iterdir() if not e.name.startswith(".")):
            return str(out)  # there, but empty
    raise ProjectError(f"Couldn't find a free output folder name in {root}.")


def _read() -> list[dict]:
    return json.loads(LIST.read_text()) if LIST.exists() else []


def _write(items: list[dict]) -> None:
    LIST.write_text(json.dumps(items, indent=2) + "\n")


def all_projects() -> list[dict]:
    out = []
    for p in _read():
        try:
            built = json.loads((Path(p["output"]) / "finder.json").read_text()).get("built")
        except (OSError, ValueError):
            built = None
        out.append({"skip": [], **p, "source_ok": Path(p["source"]).is_dir(), "output_ok": Path(p["output"]).is_dir(),
                    "built": built})
    return out


def save(name: str, source: str, output: str, old_name: str = "", skip=None, kind: str | None = None) -> dict:
    """kind: how its notes are written (notes.PROMPTS: files, or conversations); None keeps what it was."""
    from .notes import PROMPTS, clean_skips

    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name:
        raise ProjectError("Give the project a name.")
    src = inside_allowed(source)
    if src is None or not src.is_dir():
        raise ProjectError("Pick the folder to index.")
    out = Path(output).expanduser().resolve() if output else None
    root = settings.output_root()
    if out is not None and not out.exists() and (out.parent == root or root in out.parents):
        out.mkdir(parents=True)  # the default output folder: made on first save
    elif out is not None:
        out = inside_allowed(str(out))
    if out is None or not out.is_dir():
        raise ProjectError("Pick the output folder.")
    if out == src or src in out.parents:
        raise ProjectError("The output folder can't be inside the folder being indexed (it would index itself).")
    if out in src.parents:
        raise ProjectError("The folder being indexed can't be inside the output folder.")

    items = _read()
    keep = old_name or name
    if any(p["name"].lower() == name.lower() and p["name"] != keep for p in items):
        raise ProjectError(f"There's already a project called {name}.")
    for p in items:
        if p["output"] == str(out) and p["name"] != keep:
            raise ProjectError(f"That output folder is already {p['name']}'s.")

    marker = out / "finder.json"
    if marker.exists():
        owner = _owner(out)
        if owner and owner != str(src):
            raise ProjectError(f"That output folder already holds the index of {owner}. Pick an empty one.")
    elif any(e for e in out.iterdir() if not e.name.startswith(".")):
        raise ProjectError("Pick an empty output folder (or make a new one), so nothing in it gets mixed up.")

    if kind is None:
        kind = next((p.get("kind", "") for p in items if p["name"] == keep), "")
    if kind and kind not in PROMPTS:
        raise ProjectError(f"A project's kind is one of: {', '.join(PROMPTS)}.")
    project = {"name": name, "source": str(src), "output": str(out), "skip": clean_skips(skip)}
    if kind and kind != "files":
        project["kind"] = kind
    items = [p for p in items if p["name"] != keep] + [project]
    _write(sorted(items, key=lambda p: p["name"].lower()))
    try:
        data = json.loads(marker.read_text())  # keep when it was last built
    except (OSError, ValueError):
        data = {"finder": 1, "built": None}
    data.update(name=name, source=str(src), skip=project["skip"], saved=time.strftime("%Y-%m-%d %H:%M:%S"))
    marker.write_text(json.dumps(data, indent=2) + "\n")
    return project


def find(name: str) -> dict:
    found = next((p for p in all_projects() if p["name"] == name), None)
    if found is None:
        raise ProjectError(f"No project called {name}.")
    return found


def file_in(project: dict, rel: str) -> Path:
    """A file of the project's indexed folder, by its path there; never anything outside it."""
    source = Path(project["source"]).resolve()
    path = (source / rel).resolve()
    if source not in path.parents or not path.is_file():
        raise ProjectError(f"{rel} isn't in {project['name']} any more.")
    return path


def open_file(project: dict, rel: str, line: int = 1) -> None:
    """Open the file on this Mac: open_command if set, else the Mac's own app for it."""
    import subprocess

    path = file_in(project, rel)
    command = settings.load().get("open_command") or []
    if command:
        args = [a.replace("{path}", str(path)).replace("{line}", str(max(line, 1))) for a in command]
    else:
        args = ["open", str(path)]
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as err:
        raise ProjectError(f"Couldn't open it ({args[0]}): {err.strerror or err}.")


def reveal(project: dict, rel: str) -> None:
    """Show the file in the Mac's Finder."""
    import subprocess

    subprocess.Popen(["open", "-R", str(file_in(project, rel))])


def remove(name: str) -> None:
    """Forget a project. Its output folder is left as it is."""
    items = _read()
    if not any(p["name"] == name for p in items):
        raise ProjectError(f"No project called {name}.")
    _write([p for p in items if p["name"] != name])
