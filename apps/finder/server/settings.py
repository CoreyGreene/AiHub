"""Finder AI's settings: settings.json (shared), with settings.local.json (this machine) laid over it."""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load() -> dict:
    data = json.loads((HERE / "settings.json").read_text())
    local = HERE / "settings.local.json"
    if local.exists():
        data.update(json.loads(local.read_text()))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def folders() -> list[dict]:
    """The picker's top folders, as {name, path} with full paths."""
    listed = load().get("folders") or [{"name": "Desktop", "path": "~/Desktop"},
                                       {"name": "Documents", "path": "~/Documents"}]
    return [{"name": f["name"], "path": str(Path(f["path"]).expanduser().resolve())} for f in listed]


def output_root() -> Path:
    return Path(load().get("output_root") or "~/Documents/Finder").expanduser().resolve()


def skip() -> set[str]:
    return set(load().get("skip", []))
