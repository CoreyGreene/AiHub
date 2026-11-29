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
_dock = {"here": False, "trash": -1, "icons": []}  # the Dock on her screen, as her window last said (trash: things in
                                                   # it; -1: Finder wouldn't say)


def listen():
    import asyncio

    queue = asyncio.Queue()
    _windows.add(queue)
    return queue


def stop_listening(queue) -> None:
    _windows.discard(queue)


def screens(count: int) -> None:
    _screens["count"] = max(0, int(count))


def dock(info: dict | None = None) -> dict:
    """The Dock on her screen: set by her window, read by Talk."""
    if info is not None:
        _dock.update(here=bool(info.get("here")), trash=int(info.get("trash", -1)),
                     icons=[str(n) for n in info.get("icons", [])][:60])
    return dict(_dock)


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


# ---- moves: her built-in ones (as in hub/web/avatar/moves.js), and ones added (JSON files in her folder's "moves") ----
BUILT_IN_MOVES = {"sit": "Sit on the floor", "read": "Read a book", "stretch": "Stretch", "look_away": "Look away",
                  "shine": "Polish an icon", "trash": "Look in the Trash", "empty_trash": "Empty the Trash",
                  "sit_corner": "Sit in the corner"}
LIMBS = {"Arms", "ForeArms", "Hands", "UpLegs", "Legs", "Feet"} | {
    s + p for s in ("Left", "Right") for p in ("Arm", "ForeArm", "Hand", "UpLeg", "Leg", "Foot")}
TURNS = {"Hips", "Spine", "Spine1", "Spine2", "Neck", "Head"}
FINGERS = {"fingers", "LeftFingers", "RightFingers"}
SWAY_BONES = TURNS | {s + p for s in ("Left", "Right") for p in ("Arm", "ForeArm", "Hand", "UpLeg", "Leg", "Foot")}


def guide() -> str:
    """How a move is written (for a model writing one): hub/web/avatar/moves-guide.md."""
    return (Path(__file__).parent / "web" / "avatar" / "moves-guide.md").read_text(encoding="utf-8")


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) == float("inf"):
        raise ValueError(f"{what} should be a number.")
    return float(v)


def check_move(move) -> dict:
    """A move as written (by a model, say), made safe to play: ValueError (what's wrong, in plain words) if it can't
    be. Numbers outside what a body can do are brought back inside; unknown parts are an error, so the writer learns."""
    if not isinstance(move, dict):
        raise ValueError("A move is a JSON object.")
    name = str(move.get("name") or "").strip().lower().replace(" ", "_").replace("-", "_")
    if not name or len(name) > 40 or not all(c.isalnum() or c == "_" for c in name):
        raise ValueError("name: lower case letters, digits and _ only, up to 40.")
    out = {"name": name, "title": str(move.get("title") or name.replace("_", " ").capitalize())[:40],
           "about": str(move.get("about") or "")[:160]}
    keys = move.get("keys")
    if not isinstance(keys, list) or not 1 <= len(keys) <= 24:
        raise ValueError("keys: a list of 1 to 24 poses.")
    good = []
    for i, key in enumerate(keys):
        if not isinstance(key, dict) or not isinstance(key.get("pose", {}), dict):
            raise ValueError(f"keys[{i}]: {{\"t\": seconds, \"pose\": {{...}}}}.")
        t = max(0.0, min(60.0, _num(key.get("t", 0), f"keys[{i}].t")))
        pose = {}
        for part, v in key.get("pose", {}).items():
            where = f"keys[{i}].pose.{part}"
            if part in LIMBS:
                if v == "flat" and part.endswith(("Feet", "Foot")):
                    pose[part] = v
                    continue
                if not isinstance(v, list) or len(v) != 3:
                    raise ValueError(f"{where}: a direction [x, y, z].")
                d = [max(-1.0, min(1.0, _num(c, where))) for c in v]
                if sum(c * c for c in d) < 1e-4:
                    raise ValueError(f"{where}: a direction can't be [0, 0, 0].")
                pose[part] = d
            elif part in TURNS:
                if not isinstance(v, list) or len(v) != 3:
                    raise ValueError(f"{where}: [bend, turn, tilt] in degrees.")
                lim = 80 if part in ("Head", "Neck") else 50
                pose[part] = [max(-lim, min(lim, _num(c, where))) for c in v]
            elif part in FINGERS:
                pose[part] = max(0.0, min(1.0, _num(v, where)))
            elif part == "up":
                pose[part] = max(0.0, min(0.4, _num(v, where)))
            else:
                raise ValueError(f"{where}: there's no part called {part}. Parts: " + ", ".join(sorted(LIMBS | TURNS | FINGERS | {"up"})))
        good.append({"t": t, "pose": pose})
    out["keys"] = sorted(good, key=lambda k: k["t"])
    sway = move.get("sway") or []
    if not isinstance(sway, list) or len(sway) > 12:
        raise ValueError("sway: a list of up to 12 motions.")
    out["sway"] = []
    for i, s in enumerate(sway):
        if not isinstance(s, dict) or s.get("bone") not in SWAY_BONES:
            raise ValueError(f"sway[{i}].bone: one of " + ", ".join(sorted(SWAY_BONES)))
        m = {"bone": s["bone"]}
        for k, lim in (("bend", 60), ("turn", 60), ("tilt", 60), ("speed", 5), ("phase", 1), ("from", 60), ("to", 60)):
            if k in s and s[k] is not None:
                m[k] = max(-lim, min(lim, _num(s[k], f"sway[{i}].{k}")))
        out["sway"].append(m)
    if move.get("loop"):
        out["loop"] = True
    secs = move.get("seconds")
    length = out["keys"][-1]["t"]
    if isinstance(secs, list) and len(secs) == 2:
        lo, hi = sorted(max(1.0, min(60.0, _num(x, "seconds"))) for x in secs)
    else:
        lo = hi = max(3.0, length + 0.5)
    out["seconds"] = [lo, hi]
    if move.get("face") == "away":
        out["face"] = "away"
    return out


def moves_folder() -> Path:
    return folder() / "moves"


def known_moves() -> list[dict]:
    """Every move she has: [{name, title, about, built_in, off}]."""
    off = set(moves_off())
    found = [{"name": n, "title": t, "about": "", "built_in": True} for n, t in BUILT_IN_MOVES.items()]
    found += [{"name": m["name"], "title": m.get("title", m["name"]), "about": m.get("about", ""),
               "built_in": False} for m in moves() if m["name"] not in BUILT_IN_MOVES]
    return [{**m, "off": m["name"] in off} for m in found]


# ---- moves turned off: she never does them on her own, and says so if asked. Kept in her folder's moves.json,
# {"off": [names]}, which can be edited by hand too ----
def _off_file() -> Path:
    return folder() / "moves.json"


def moves_off() -> list[str]:
    try:
        data = json.loads(_off_file().read_text(encoding="utf-8"))
        return [str(n) for n in data.get("off", [])]
    except (OSError, ValueError, AttributeError):
        return []


def _tell_windows(event: dict) -> None:
    for queue in _windows:
        queue.put_nowait(event)


def set_off(name: str, off: bool) -> str:
    """Turn a move off (never on her own) or back on."""
    move = next((m for m in known_moves() if m["name"] == name), None)
    if move is None:
        raise ValueError(f"I don't know a move called {name}.")
    now = [n for n in moves_off() if n != name] + ([name] if off else [])
    folder().mkdir(parents=True, exist_ok=True)
    _off_file().write_text(json.dumps({
        "_about": "Her moves turned off: she never does them on her own, and says so if asked. Names as in her "
                  "Animations list (her own: sit, read, stretch, look_away, shine, trash, sit_corner; added ones: their file "
                  "names in the moves folder).", "off": now}, indent=1) + "\n", encoding="utf-8")
    _tell_windows({"off": now})
    said = "off: I won't do it any more" if off else "back on"
    return f"{move['title']} is {said}."


def remove_move(name: str) -> str:
    """Delete an added move (her own ones can only be turned off)."""
    if name in BUILT_IN_MOVES:
        raise ValueError(f"{BUILT_IN_MOVES[name]} is one of my own moves: it can be turned off, not removed.")
    path = moves_folder() / f"{name}.json"
    if not path.is_file():
        raise ValueError(f"There's no added move called {name}.")
    title = (saved_move(name) or {}).get("title") or name
    path.unlink()
    if name in moves_off():
        set_off(name, False)
    _tell_windows({"removed": name})
    return f"Removed {title}: it's gone for good."


def save_move(move) -> dict:
    """Check a move and keep it in her moves folder (a new one, or a better one by the same name). Its checked form."""
    m = check_move(move)
    if m["name"] in BUILT_IN_MOVES:
        raise ValueError(f"{m['name']} is one of her own moves: give the new one another name.")
    moves_folder().mkdir(parents=True, exist_ok=True)
    (moves_folder() / f"{m['name']}.json").write_text(json.dumps(m, indent=1), encoding="utf-8")
    return m


def saved_move(name: str) -> dict | None:
    path = moves_folder() / f"{name}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except ValueError:
        return None


_played: dict = {}  # a move asked for, by its id: {"event": set when her window says it ended, "done": finished?}


def played(play_id: str, done: bool) -> None:
    """Her window: the move asked for (by its id) has ended, finished or not."""
    waiting = _played.get(play_id)
    if waiting:
        waiting["done"] = done
        waiting["event"].set()


async def play_and_wait(name: str, target: str = "", wait: float = 90) -> str:
    """play(), then wait until her window says the move has ended (walking there and all)."""
    import asyncio, uuid

    play_id = uuid.uuid4().hex[:12]
    _played[play_id] = {"event": asyncio.Event(), "done": False}
    try:
        said = play(name, target=target, play_id=play_id)
        try:
            await asyncio.wait_for(_played[play_id]["event"].wait(), wait)
        except asyncio.TimeoutError:
            return f"Still at it: {said}"
        title = BUILT_IN_MOVES.get(name) or (saved_move(name) or {}).get("title") or name
        return f"Finished: {title}." if _played[play_id]["done"] else f"Stopped before finishing: {title}."
    finally:
        _played.pop(play_id, None)


def play(name: str, move: dict | None = None, target: str = "", play_id: str = "") -> str:
    """Have her do a move on the desktop now (her window learns it first, if it's new to it). target: for a move at
    the Dock, which icon (its name)."""
    if not _windows:
        raise ValueError("I'm not on the desktop right now: the AI Hub app isn't open.")
    if name in ("shine", "trash", "empty_trash") and not _dock["here"]:
        raise ValueError("The Dock isn't on the screen I'm on. Send me to the other monitor first.")
    move = move or saved_move(name)
    if name in moves_off():
        raise ValueError(f"{(move or {}).get('title') or BUILT_IN_MOVES.get(name, name)} is turned off. Say to turn it back on first.")
    if name not in BUILT_IN_MOVES and move is None:
        raise ValueError(f"I don't know a move called {name}.")
    for queue in _windows:
        queue.put_nowait({"play": name, **({"move": move} if move else {}), **({"target": target} if target else {}),
                          **({"id": play_id} if play_id else {})})
    return f"Doing it: {(move or {}).get('title') or BUILT_IN_MOVES.get(name, name)}."


def moves() -> list[dict]:
    """Moves added to her: the JSON files in her folder's "moves" folder, each written like the ones in
    hub/web/avatar/moves.js (a name and keys at least). One that can't be read is left out."""
    found = []
    for path in sorted((folder() / "moves").glob("*.json")):
        try:
            move = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(move, dict) and isinstance(move.get("name"), str) and isinstance(move.get("keys"), list):
            found.append(move)
    return found


def info() -> dict:
    a = settings.get().get("avatar") or {}
    found = model()
    return {"model": "/hub/api/avatar/model" if found else None, "file": found.name if found else "",
            "choices": choices(), "folder": str(folder()), "height_px": a.get("height_px", 230),
            "lively": a.get("lively", "calm") if a.get("lively") in LIVELY else "calm",
            "mouth": (a.get("mouths") or {}).get(found.name) if found else None,
            "moves": moves(), "moves_off": moves_off(),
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
