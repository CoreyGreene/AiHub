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
        out.append({**p, "source_ok": Path(p["source"]).is_dir(), "output_ok": Path(p["output"]).is_dir(),
                    "built": built})
    return out


def save(name: str, source: str, output: str, old_name: str = "") -> dict:
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name:
        raise ProjectError("Give the project a name.")
    src, out = inside_allowed(source), inside_allowed(output)
    if src is None or not src.is_dir():
        raise ProjectError("Pick the folder to index.")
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
        try:
            owner = json.loads(marker.read_text()).get("source")
        except (OSError, ValueError):
            owner = None
        if owner and owner != str(src):
            raise ProjectError(f"That output folder already holds the index of {owner}. Pick an empty one.")
    elif any(e for e in out.iterdir() if not e.name.startswith(".")):
        raise ProjectError("Pick an empty output folder (or make a new one), so nothing in it gets mixed up.")

    project = {"name": name, "source": str(src), "output": str(out)}
    items = [p for p in items if p["name"] != keep] + [project]
    _write(sorted(items, key=lambda p: p["name"].lower()))
    marker.write_text(json.dumps({"finder": 1, "name": name, "source": str(src),
                                  "saved": time.strftime("%Y-%m-%d %H:%M:%S"), "built": None}, indent=2) + "\n")
    return project


def remove(name: str) -> None:
    """Forget a project. Its output folder is left as it is."""
    items = _read()
    if not any(p["name"] == name for p in items):
        raise ProjectError(f"No project called {name}.")
    _write([p for p in items if p["name"] != name])
