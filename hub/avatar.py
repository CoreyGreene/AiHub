"""Octavia on the desktop (the Mac app's window, hub/web/octavia.html): her 3D model, from `avatar` in
settings.json (a GLB in models_dir). It's served as a lighter copy made once beside it (<name>.desktop.glb): the
same model, its pictures at most `texture_px` wide (her colours as JPEG), so she loads at once and uses little
memory. The copy is made with macOS's own sips; without it, the model is served as it is."""

import json
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from . import settings


LIVELY = ("still", "calm", "lively")
PLACES = {"left": "the left side of the screen", "right": "the right side of the screen",
          "middle": "the middle of the screen", "other_monitor": "the other monitor"}

# ---- telling her window where to go (the hub's event loop only) ----
_windows: set = set()      # her desktop windows listening (/hub/api/avatar/events): one queue each
_screens = {"count": 0}    # how many screens the Mac has, as her window last said


def listen():
    import asyncio

    queue = asyncio.Queue()
    _windows.add(queue)
    return queue


def stop_listening(queue) -> None:
    _windows.discard(queue)


def screens(count: int) -> None:
    _screens["count"] = max(0, int(count))


def go(place: str) -> str:
    """Send her somewhere on the desktop: a line saying so (for Talk to say), or ValueError if she can't."""
    if place not in PLACES:
        raise ValueError("Left, right, middle or the other monitor.")
    if not _windows:
        raise ValueError("I'm not on the desktop right now: the AI Hub app isn't open.")
    if place == "other_monitor" and _screens["count"] < 2:
        raise ValueError("There's only one screen, so there's no other monitor to go to.")
    for queue in _windows:
        queue.put_nowait({"go": place})
    return f"On my way to {PLACES[place]}."


def folder() -> Path:
    return settings.folder("models_dir") / (settings.get().get("avatar") or {}).get("folder", "AvatarModels")


def model() -> Path | None:
    path = folder() / (settings.get().get("avatar") or {}).get("model", "")
    return path if path.is_file() else None


def choices() -> list[str]:
    """The 3D models to pick from: the GLB files in her folder (not the lighter copies made of them)."""
    if not folder().is_dir():
        return []
    return sorted(p.name for p in folder().glob("*.glb") if not p.name.endswith(".desktop.glb"))


def info() -> dict:
    a = settings.get().get("avatar") or {}
    found = model()
    return {"model": "/hub/api/avatar/model" if found else None, "file": found.name if found else "",
            "choices": choices(), "folder": str(folder()), "height_px": a.get("height_px", 230),
            "lively": a.get("lively", "calm") if a.get("lively") in LIVELY else "calm",
            "mouth": (a.get("mouths") or {}).get(found.name) if found else None,
            "version": f"{found.name}:{found.stat().st_mtime:.0f}" if found else ""}


def change(model_file: str | None = None, height_px: int | None = None, lively: str | None = None,
           mouth: dict | None = None) -> dict:
    """Change her (on this machine: hub/settings.local.json)."""
    local = dict((settings.local().get("avatar") or {}))
    if model_file is not None:
        if model_file not in choices():
            raise ValueError("That 3D model isn't in her folder.")
        local["model"] = model_file
    if height_px is not None:
        local["height_px"] = max(120, min(300, int(height_px)))  # her window (the Mac app) is 320 tall
    if lively is not None:
        if lively not in LIVELY:
            raise ValueError("Still, calm or lively.")
        local["lively"] = lively
    if mouth is not None:  # where her mouth is on this model: {center: [x, y, z] (her head bone's space), width}
        found = model()
        center, width = mouth.get("center"), mouth.get("width")
        if not found or not (isinstance(center, list) and len(center) == 3 and isinstance(width, (int, float))):
            raise ValueError("That isn't a mouth.")
        local["mouths"] = {**(local.get("mouths") or {}), found.name: {
            "center": [round(float(c), 5) for c in center], "width": round(float(width), 5)}}
    settings.set_local("avatar", local)
    return info()


def light_copy() -> Path | None:
    src = model()
    if src is None:
        return None
    dst = src.with_name(src.stem + ".desktop.glb")
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    if not shutil.which("sips"):
        return src
    try:
        _shrink(src, dst, settings.get()["avatar"].get("texture_px", 2048))
        return dst
    except Exception:  # a model this can't read: send it as it is
        dst.unlink(missing_ok=True)
        return src


def _shrink(src: Path, dst: Path, px: int) -> None:
    data = src.read_bytes()
    magic, _version, _length = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:  # "glTF"
        raise ValueError("not a GLB")
    json_len, _ = struct.unpack_from("<II", data, 12)
    gltf = json.loads(data[20:20 + json_len])
    bin_at = 20 + json_len
    bin_len, _ = struct.unpack_from("<II", data, bin_at)
    blob = data[bin_at + 8:bin_at + 8 + bin_len]

    normals = {gltf["textures"][m["normalTexture"]["index"]]["source"]
               for m in gltf.get("materials", []) if "normalTexture" in m}
    views = [blob[v.get("byteOffset", 0):v.get("byteOffset", 0) + v["byteLength"]] for v in gltf["bufferViews"]]
    with tempfile.TemporaryDirectory() as tmp:
        for i, image in enumerate(gltf.get("images", [])):
            if "bufferView" not in image:
                continue
            ext = ".png" if image.get("mimeType") == "image/png" else ".jpg"
            before, after = Path(tmp, f"{i}{ext}"), Path(tmp, f"{i}-out")
            before.write_bytes(views[image["bufferView"]])
            keep_png = i in normals  # bumps stay exact; colours don't need to be
            args = ["sips", "-Z", str(px)] + ([] if keep_png else ["-s", "format", "jpeg", "-s", "formatOptions", "88"])
            subprocess.run([*args, str(before), "--out", str(after)], check=True, capture_output=True, timeout=120)
            views[image["bufferView"]] = after.read_bytes()
            image["mimeType"] = "image/png" if keep_png else "image/jpeg"

    # lay the pieces out again, each on a 4-byte boundary
    out, offset = bytearray(), 0
    for view, piece in zip(gltf["bufferViews"], views):
        view["byteOffset"], view["byteLength"] = offset, len(piece)
        out += piece + b"\0" * (-len(piece) % 4)
        offset = len(out)
    gltf["buffers"] = [{"byteLength": len(out)}]
    text = json.dumps(gltf, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + len(out)
    tmp_dst = dst.with_suffix(".tmp")
    tmp_dst.write_bytes(struct.pack("<III", 0x46546C67, 2, total) + struct.pack("<II", len(text), 0x4E4F534A) + text
                        + struct.pack("<II", len(out), 0x004E4942) + bytes(out))
    tmp_dst.replace(dst)
