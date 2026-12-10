"""Groups: one per game or project, so each keeps its own things apart.

A group is a name and a folder name ("Becky" -> becky). Everything made or
saved belongs to one group, in a folder named after it:

    outputs/<group>/new, characters, staging, experiments   its pictures
    server/workflow/<group>/*.json                          its workflows
    server/experiment/<group>/*.json                        its experiments

Themes, models and LoRAs are shared by every group.

One group is picked at a time, the same for every page and the connector
(server/groups.json; personal, never committed). A request can name another
with ?group= (the connector does); current() is then that one for the whole
request.

The first time (no groups.json yet), what's already there is moved into the
first group, named by "first_group" in the settings.
"""

import contextvars
import json
import re
import threading
from pathlib import Path

from . import settings

FILE = settings.ROOT / "server" / "groups.json"
KINDS = ("new", "characters", "staging", "experiments")  # the folders in outputs/<group>/
MAX_NAME = 40

_lock = threading.RLock()
_asked: contextvars.ContextVar[str] = contextvars.ContextVar("group", default="")


class GroupError(Exception):
    pass


def folder_name(name: str) -> str:
    """'Space Dinos' -> 'space-dinos'."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _read() -> dict:
    with _lock:
        if not FILE.exists():
            _setup()
        return json.loads(FILE.read_text(encoding="utf-8"))


def _write(data: dict) -> None:
    spare = FILE.with_suffix(".json.saving")
    spare.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    spare.replace(FILE)


def listing() -> dict:
    """Every group (name, folder) in name order, and the picked one's folder."""
    data = _read()
    return {"groups": sorted(data["groups"], key=lambda g: g["name"].lower()), "picked": data["picked"]}


def find(name_or_folder: str) -> dict | None:
    """A group by its folder name or its name (any case)."""
    wanted = " ".join(name_or_folder.split()).lower()
    return next((g for g in _read()["groups"] if wanted in (g["folder"], g["name"].lower())), None)


def folders() -> list[str]:
    return [g["folder"] for g in _read()["groups"]]


def current() -> str:
    """The folder name of the group this request is about: the one it
    asked for (?group=), else the picked one."""
    return _asked.get() or _read()["picked"]


def ask_for(folder: str) -> None:
    """Use this group for the rest of this request (the server sets it from ?group=)."""
    _asked.set(folder)


def outputs(group: str = "") -> Path:
    """outputs/<group>: the group's pictures."""
    return settings.folder("outputs_dir") / (group or current())


def files(key: str, group: str = "") -> Path:
    """The group's folder of workflows (key "workflows_dir") or experiments ("experiments_dir")."""
    return settings.folder(key) / (group or current())


def _places(folder: str) -> list[Path]:
    return [settings.folder(key) / folder for key in ("outputs_dir", "workflows_dir", "experiments_dir")]


def _check_name(name: str, data: dict, keep: str = "") -> tuple[str, str]:
    """A tidy name and its folder, or GroupError. keep: the group being renamed."""
    name = " ".join(name.split())
    folder = folder_name(name)
    if not folder:
        raise GroupError("Type a name for the group (letters or numbers).")
    if len(name) > MAX_NAME:
        raise GroupError(f"Keep the name to {MAX_NAME} letters or fewer.")
    for g in data["groups"]:
        if g["folder"] != keep and (g["folder"] == folder or g["name"].lower() == name.lower()):
            raise GroupError(f"There's already a group called {g['name']}. Pick another name.")
    if folder != keep and any(place.exists() for place in _places(folder)):
        raise GroupError("That name is taken by a folder in outputs. Pick another name.")
    return name, folder


def create(name: str) -> dict:
    """A new, empty group; it becomes the picked one."""
    with _lock:
        data = _read()
        name, folder = _check_name(name, data)
        data["groups"].append({"name": name, "folder": folder})
        data["picked"] = folder
        _write(data)
        return {"name": name, "folder": folder}


def rename(folder: str, name: str) -> dict:
    """Give a group a new name; its folders are renamed to match. The
    server checks first that none of its pictures are being made."""
    with _lock:
        data = _read()
        group = next((g for g in data["groups"] if g["folder"] == folder), None)
        if group is None:
            raise GroupError("That group isn't there any more. Reload the page.")
        name, new_folder = _check_name(name, data, keep=folder)
        if new_folder != folder:
            for old, new in zip(_places(folder), _places(new_folder)):
                if old.exists():
                    old.rename(new)
        group.update(name=name, folder=new_folder)
        if data["picked"] == folder:
            data["picked"] = new_folder
        _write(data)
        return dict(group)


def pick(folder: str) -> None:
    with _lock:
        data = _read()
        if folder not in [g["folder"] for g in data["groups"]]:
            raise GroupError("That group isn't there any more. Reload the page.")
        data["picked"] = folder
        _write(data)


# ---------- the first start with groups ----------

def _move(old: Path, new: Path) -> None:
    """Move a file or folder; into a folder that's already there, one by one
    (so a move cut short is finished next time). Nothing is overwritten."""
    if not old.exists():
        return
    if not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
    elif old.is_dir() and new.is_dir():
        for child in list(old.iterdir()):
            _move(child, new / child.name)
        try:
            old.rmdir()
        except OSError:
            print(f"Groups: left {old} (something in it is also in {new})")
    else:
        print(f"Groups: left {old} ({new} is already there)")


def _setup() -> None:
    name = " ".join(str(settings.get().get("first_group", "")).split())[:MAX_NAME] or "Main"
    folder = folder_name(name) or "main"
    out = settings.folder("outputs_dir")
    for kind in KINDS:
        _move(out / kind, out / folder / kind)
    for key in ("workflows_dir", "experiments_dir"):
        root = settings.folder(key)
        for path in sorted(root.glob("*.json")) if root.is_dir() else []:
            _move(path, root / folder / path.name)
    _write({"picked": folder, "groups": [{"name": name, "folder": folder}]})
    print(f"Groups: everything so far is in the group {name}")
