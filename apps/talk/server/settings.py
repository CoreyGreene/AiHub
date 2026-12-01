"""Talk's settings: settings.json (shared) with settings.local.json (this machine, git-ignored) laid over it."""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


NAMED = ("wake_phrase", "end_phrase", "end_phrase_aliases")  # {name} in these is the assistant's name


def raw() -> dict:
    """The settings as written ({name} left in)."""
    data = json.loads((ROOT / "server" / "settings.json").read_text())
    local = ROOT / "server" / "settings.local.json"
    if local.exists():
        data.update(json.loads(local.read_text()))
    if os.environ.get("AIHUB_MODELS_DIR"):  # started by AiHub: its SoundModels folder wins
        data["models_dir"] = os.environ["AIHUB_MODELS_DIR"]
    return data


def get() -> dict:
    data = raw()
    name = data.get("name") or "Octavia"
    for key in NAMED:
        value = data.get(key)
        data[key] = [v.replace("{name}", name) for v in value] if isinstance(value, list) else \
            value.replace("{name}", name) if isinstance(value, str) else value
    from . import her  # while Octavia is open: her name, phrases and voice, as she says them
    return her.overlay(data)


def models_folder() -> Path:
    folder = Path(get()["models_dir"]).expanduser()
    return folder if folder.is_absolute() else ROOT / folder


def model_folder(name: str) -> Path:
    """Where a model is: in models_here if it's there (this Mac's own disk: quicker to load), else in models_dir."""
    here = get().get("models_here")
    if here:
        here = Path(here).expanduser()
        near = (here if here.is_absolute() else ROOT / here) / name
        if near.is_dir():
            return near
    return models_folder() / name


def set_local(key: str, value) -> None:
    """Change a setting on this machine only (the voice picked, always listening)."""
    path = ROOT / "server" / "settings.local.json"
    local = json.loads(path.read_text()) if path.exists() else {}
    local[key] = value
    path.write_text(json.dumps(local, indent=2) + "\n")
