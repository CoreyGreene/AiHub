"""What Talk can do when asked, through AiHub: say what's running, start or stop a tool, make a picture or a video,
and say how the queues are going. Each is a tool the model may call; the answer is a short line it can say."""

import json
import re
import threading
import time

import httpx

from . import settings

NAMES = {"image": "Image AI", "3d": "3D AI", "code": "Code AI", "movie": "Movie AI", "talk": "Talk",
         "lights": "Lights AI"}


def _hub(method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
    r = httpx.request(method, settings.hub_url() + path, json=body, timeout=timeout)
    data = r.json() if r.content else {}
    if r.status_code >= 400:
        raise RuntimeError(data.get("detail") or f"{path} answered {r.status_code}")
    return data


def _gb(n: int) -> str:
    g = n / 2**30  # as Activity Monitor counts them: a 128 GB Mac is 128, not 137
    return f"{g:.0f} gigabytes" if g >= 10 else f"{g:.1f} gigabytes"


def _tool_id(name: str) -> str:
    n = (name or "").lower().replace(" ai", "").replace("-", "").strip()
    for tid, label in NAMES.items():
        if n in (tid, label.lower(), label.lower().replace(" ai", "")) or n.startswith(tid):
            return tid
    raise RuntimeError(f"There's no tool called {name}. The tools: Image AI, 3D AI, Code AI, Movie AI.")


def _running(tid: str, wait: float = 120) -> None:
    """Start a tool through the hub if it isn't running, and wait until it answers."""
    _hub("POST", f"/hub/api/apps/{tid}/start")
    end = time.time() + wait
    while time.time() < end:
        state = next(a["state"] for a in _hub("GET", "/hub/api/status")["apps"] if a["id"] == tid)
        if state == "running":
            return
        if state in ("failed", "not_set_up"):
            raise RuntimeError(f"{NAMES[tid]} didn't start.")
        time.sleep(1)
    raise RuntimeError(f"{NAMES[tid]} is taking too long to start.")


def whats_running() -> str:
    data = _hub("GET", "/hub/api/status")
    live = [f"{a['name']} ({_gb(a['memory'])})" for a in data["apps"]
            if a["state"] == "running" and a["memory"] >= 1e9 and a["id"] != "talk"]
    mac = data["mac"]
    return (("Running with a model loaded: " + ", ".join(live)) if live else "Nothing has a model loaded.") + \
        f" The Mac is using {_gb(mac['used'])} of {_gb(mac['total'])}."


def start_tool(name: str) -> str:
    tid = _tool_id(name)
    _running(tid)
    return f"{NAMES[tid]} is running."


def stop_tool(name: str) -> str:
    tid = _tool_id(name)
    if tid == "talk":
        return "Talk can't stop itself while you're talking to it."
    _hub("POST", f"/hub/api/apps/{tid}/stop")
    return f"{NAMES[tid]} is stopped."


def make_picture(prompt: str, theme: str = "") -> str:
    """In Image AI, with the theme asked for (or picture_theme), into Staging's Talk group, where it's kept and
    shown (Library → Staging), not New, which only the page that made a picture shows."""
    _running("image")
    themes = _hub("GET", "/image/api/themes")
    wanted = (theme or settings.get()["picture_theme"]).lower()
    pick = next((t for t in themes if wanted in (t["name"].lower(), t["id"])), None) \
        or next((t for t in themes if wanted and wanted in t["name"].lower()), None) or themes[0]
    group = settings.get()["picture_group"]
    _hub("POST", "/image/api/generate", {"theme": pick["id"], "prompt": prompt, "staging": group})
    return (f"Started a picture in Image AI with the {pick['name']} theme. When it's done it's in the Library, "
            f"under Staging, in {group}.")


def make_video(prompt: str) -> str:
    """In Movie AI; once it's made it's saved to the Talk character in its Library (else only the page that made a
    video shows it)."""
    _running("movie")
    themes = _hub("GET", "/movie/api/themes")
    if not themes:
        raise RuntimeError("Movie AI has no themes yet.")
    job = _hub("POST", "/movie/api/generate", {"theme": themes[0]["id"], "prompt": prompt})["job"]
    group = settings.get()["picture_group"]
    threading.Thread(target=_keep_videos, args=(job, group), daemon=True).start()
    return (f"Started a video in Movie AI with the {themes[0]['name']} theme. A clip takes a minute or two; it'll be "
            f"in Movie AI's Library under {group}.")


def _keep_videos(job: str, character: str) -> None:
    """When the video job is done, save its videos to a character, so they show in Movie AI's Library."""
    for _ in range(720):  # up to an hour
        time.sleep(5)
        try:
            status = _hub("GET", f"/movie/api/jobs/{job}")
        except Exception:
            return
        if status.get("status") not in ("waiting", "working"):
            for v in status.get("videos", []):
                try:
                    _hub("POST", f"/movie/api/videos/{v['video']}/save", {"character": character})
                except Exception:
                    pass
            return


def how_are_jobs() -> str:
    status = {a["id"]: a["state"] for a in _hub("GET", "/hub/api/status")["apps"]}
    said = []
    for tid, path in (("image", "/image/api/queue"), ("movie", "/movie/api/queue"), ("code", "/code/api/queue")):
        if status.get(tid) != "running":
            continue
        try:
            q = _hub("GET", path)
            n = len(q) if isinstance(q, list) else len(q.get("jobs", q.get("queue", [])) or [])
            said.append(f"{NAMES[tid]}: {n} waiting or being made" if n else f"{NAMES[tid]}: nothing in the queue")
        except Exception:
            continue
    return "; ".join(said) or "None of the tools with a queue is running."


# ---------- notes: things said aloud, added to a file (playtest notes and the like) ----------

def _slug(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower().replace("notes", "").replace("file", "")).strip("-")


def _notes_file(name: str):
    """(name, path) of the notes called name. Names in settings' notes ({name: path}, e.g. game -> the game's
    docs/playtest-notes.md) go where they say; any other name is its own file in notes_folder (made when first
    used); no name is the general notes there (notes.md)."""
    from pathlib import Path

    files = {_slug(k): v for k, v in (settings.get().get("notes") or {}).items()}
    key = _slug(name)
    if key in files:
        return key, Path(files[key]).expanduser()
    folder = Path(settings.get()["notes_folder"]).expanduser()
    if not folder.is_absolute():
        folder = settings.ROOT / folder
    return (key or "general"), folder / f"{key or 'notes'}.md"


def list_notes() -> str:
    """Which notes there are, and how many lines each has."""
    from pathlib import Path

    found = {}
    for name, path in (settings.get().get("notes") or {}).items():
        found[_slug(name)] = Path(path).expanduser()
    folder = Path(settings.get()["notes_folder"]).expanduser()
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        found.setdefault("general" if path.stem == "notes" else path.stem, path)
    said = []
    for name, path in found.items():
        n = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("- ")) \
            if path.exists() else 0
        if n:
            said.append(f"{name} ({n})")
    return ("Notes: " + ", ".join(said)) if said else "There are no notes yet."


def add_note(note: str, file: str = "") -> str:
    """Add a note to the end of a notes file, under a heading for today, with the time."""
    note = " ".join((note or "").split()).strip()
    if not note:
        return "There was nothing to note."
    name, path = _notes_file(file)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else (
        f"# {name.replace('-', ' ').capitalize()} notes\n\nSaid aloud to Talk, newest at the bottom: one line each, "
        "the date above, the time before each.\n")
    day = time.strftime("%Y-%m-%d (%A)")
    if f"\n## {day}\n" not in text:
        text = text.rstrip("\n") + f"\n\n## {day}\n\n"
    text = text.rstrip("\n") + f"\n- {time.strftime('%H:%M')} {note}\n"
    path.write_text(text, encoding="utf-8")
    count = sum(1 for line in text.splitlines() if line.startswith("- "))
    return f"Added to the {name} notes ({count} so far): {note}"


# ---------- game stories: a task said aloud, written the way Code AI's Task queue takes it ----------

SIZES = ("small", "medium", "large")


def _stories_path():
    from pathlib import Path

    named = settings.get().get("game_stories_file") or ""
    if named:
        return Path(named).expanduser()
    return _notes_file("game-stories")[1]


def add_game_story(said: str, title: str, goal: str, size: str = "medium", change: str = "",
                   leave_alone: str = "", tests=None) -> str:
    """A game story: the user's words kept as they were said, then the task written out for Code AI (Task, Size, Goal,
    Change, Leave alone, Done when, and a suggested Queue line), added to the game stories file for the user to read
    over and queue."""
    clean = lambda x: " ".join(str(x or "").split()).strip()
    said, title, goal, change, leave_alone = map(clean, (said, title, goal, change, leave_alone))
    if not (title and goal):
        return "A game story needs at least a title and a goal: ask the user what should change."
    size = clean(size).lower() if clean(size).lower() in SIZES else "medium"
    known = settings.get().get("game_story_tests") or {}
    if isinstance(tests, str):
        tests = [t for t in tests.replace(" and ", ",").split(",")]
    tests = [clean(t) for t in (tests or []) if clean(t)]
    tests = [t for t in tests if not known or t in known]   # (only real test names: a made-up one is dropped)
    done = "the game builds" + (f", and {', '.join(tests[:-1]) + ' and ' if len(tests) > 1 else ''}"
                                f"{tests[-1]} pass{'es' if len(tests) == 1 else ''}" if tests else "")
    if change and size == "small":
        queue = "Gemma 4 26B, Medium, 5 min, build on"
    elif size == "large" or (size == "medium" and not change):
        queue = "Split (Qwen3.8 researches, Deep, plan 10 → Gemma 4 31B, 10 min), build on"
    else:
        queue = "Gemma 4 31B, Medium, 10 min, build on"
    block = [f"## {time.strftime('%Y-%m-%d %H:%M')}: {title}", ""]
    if said:
        block += [f"*Said:* “{said}”", ""]
    block += ["```", f"Task: {title}", f"Size: {size}", f"Goal: {goal}"]
    if change:
        block.append(f"Change: {change}")
    if leave_alone:
        block.append(f"Leave alone: {leave_alone}")
    block += [f"Done when: {done}.", "```", f"Queue: {queue}", "", ""]
    path = _stories_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else (
        "# Game stories\n\nTasks said aloud to Talk, written for Code AI's Task queue, newest at the bottom. Read "
        "each one over, then queue it (the part in the box is the task's prompt).\n\n")
    text = text.rstrip("\n") + "\n\n" + "\n".join(block)
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
    count = text.count("\nTask: ")
    return f"Added game story {count}: {title} ({size}; done when {done})."


def read_game_stories(how_many: int = 3) -> str:
    """The last few game stories' titles, and how many there are."""
    path = _stories_path()
    if not path.exists():
        return "There are no game stories yet."
    titles = [line[6:] for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("Task: ")]
    last = titles[-max(1, min(int(how_many or 3), 20)):]
    return f"{len(titles)} game stories in all. The last {len(last)}: " + " | ".join(last)


def read_notes(file: str = "", how_many: int = 5) -> str:
    """The last few notes in a notes file, and how many there are."""
    name, path = _notes_file(file)
    if not path.exists():
        return f"The {name} notes are empty."
    notes = [line[2:] for line in path.read_text(encoding="utf-8").splitlines() if line.startswith("- ")]
    last = notes[-max(1, min(int(how_many or 5), 20)):]
    return f"{len(notes)} {name} notes in all. The last {len(last)}: " + " | ".join(last)


def lights_status() -> str:
    """Which lights and groups there are, and how each light is, from Lights AI."""
    _running("lights", wait=30)
    data = _hub("GET", "/lights/api/lights")
    if not data.get("ready"):
        return "No lights are set up in Lights AI yet."
    out = []
    for home in data["homes"]:
        if not home["connected"]:
            out.append(f"Lights AI is still connecting to {home['name']}.")
        said = []
        for light in home["lights"]:
            if light["on"] is None:
                said.append(f"{light['name']}: no answer yet")
            elif not light["on"]:
                said.append(f"{light['name']}: off")
            else:
                warm = f", {light['kelvin']} kelvin" if light.get("has_temp") and light.get("kelvin") else ""
                said.append(f"{light['name']}: on at {light['brightness']} percent{warm}")
        out.append("; ".join(said) + ".")
        if home["groups"]:
            out.append("Groups: " + ", ".join(g["name"] for g in home["groups"]) + ".")
    return " ".join(out)


def set_lights(lights=None, on: bool | None = None, brightness: float | None = None,
               kelvin: int | None = None) -> str:
    """Turn lights on or off, dim them and/or change their colour temperature, through Lights AI."""
    _running("lights", wait=30)
    body = {"lights": lights or "all", "on": on, "brightness": brightness, "kelvin": kelvin}
    return _hub("POST", "/lights/api/set", {k: v for k, v in body.items() if v is not None}, timeout=60)["message"]


def go_to(place: str) -> str:
    """Walk (her character on the Mac's desktop) somewhere: left, right, middle, or the other monitor."""
    return _hub("POST", "/hub/api/avatar/go", {"place": place}, timeout=10)["message"]


def _words(text: str) -> list[str]:
    return [w for w in "".join(c.lower() if c.isalnum() else " " for c in text or "").split() if w not in ("a", "the", "some", "me", "at", "do")]


def _write_move(messages: list[dict]) -> str:
    """The model (Code AI's, no tools) writes: its whole answer."""
    _running("code")
    body = {"messages": messages, "model": settings.get()["think_model"], "thinking": "off"}
    out = []
    with httpx.stream("POST", settings.hub_url() + "/code/api/chat", json=body, timeout=httpx.Timeout(600)) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"the model didn't answer ({r.status_code})")
        for line in r.iter_lines():
            if line.strip():
                piece = json.loads(line)
                if "error" in piece:
                    raise RuntimeError(piece["error"])
                out.append(piece.get("answer") or "")
    return "".join(out)


def _json_in(text: str):
    """The JSON object in a model's answer (it may wrap it in ```json fences or a sentence)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("There's no JSON object in the answer.")
    return json.loads(text[start:end + 1])


def _find_move(what: str, moves: list[dict]) -> dict | None:
    """One of her moves by the user's words: its name or title, or the one their words best overlap."""
    want = _words(what)
    if not want:
        return None
    for m in moves:
        if want == _words(m["name"].replace("_", " ")) or want == _words(m["title"]):
            return m
    scored = [(len(set(want) & set(_words(m["name"].replace("_", " ")) + _words(m["title"]))), m) for m in moves]
    best = max(scored, key=lambda x: x[0], default=(0, None))
    return best[1] if best[0] else None


def moves_list(what: str = "", do: str = "list") -> str:
    """Her moves: list them, or turn one off (she won't do it on her own), back on, or remove a learned one."""
    known = _hub("GET", "/hub/api/avatar/moves", timeout=10)["moves"]
    if do == "list" or not what:
        on = [m["title"] for m in known if not m["off"]]
        off = [m["title"] for m in known if m["off"]]
        return "Moves I do: " + ", ".join(on) + "." + (" Turned off: " + ", ".join(off) + "." if off else "")
    said = []
    for part in [p for p in re.split(r",|\band\b|&", what) if p.strip()]:  # several at once: "the wave and the stretch"
        m = _find_move(part, known)
        if m is None:
            said.append(f"I don't have a move called {part.strip()}.")
        elif do == "remove":
            try:
                said.append(_hub("DELETE", f"/hub/api/avatar/moves/{m['name']}", timeout=10)["message"])
            except RuntimeError as err:
                said.append(str(err))
        else:
            said.append(_hub("POST", f"/hub/api/avatar/moves/{m['name']}/off", {"off": do == "off"}, timeout=10)["message"])
    if any(x.startswith("I don't have") for x in said):
        said.append("My moves: " + ", ".join(x["title"] for x in known) + ".")
    return " ".join(said)


def polish_icon(icon: str = "") -> str:
    """Walk over to a Dock icon (by name, or any) and polish it."""
    d = _hub("GET", "/hub/api/avatar/dock", timeout=10)
    if not d["here"]:
        return "The Dock isn't on the screen I'm on. Send me to the other monitor first."
    names = [n for n in d["icons"] if n.lower() not in ("trash", "bin")]
    if icon and names and not any(icon.lower() in n.lower() or n.lower() in icon.lower() for n in names):
        return f"There's no {icon} icon in the Dock. The icons: " + ", ".join(names) + "."
    said = _hub("POST", "/hub/api/avatar/play", {"name": "shine", "target": icon, "wait": True}, timeout=100)["message"]
    if said.startswith("Finished"):
        return f"Done: polished the {icon or 'an'} icon, and it sparkled."
    return said


def empty_trash(confirm: bool = False) -> str:
    """Walk to the Trash, rummage, and empty it (Finder): for good, so only once the user has said yes."""
    d = _hub("GET", "/hub/api/avatar/dock", timeout=10)
    if not d["here"]:
        return "The Dock isn't on the screen I'm on. Send me to the other monitor first."
    if d["trash"] == 0:
        return "The Trash is already empty."
    count = f"{d['trash']} thing{'s' if d['trash'] != 1 else ''}" if d["trash"] > 0 else "everything"
    if not confirm:
        return (f"Not emptied yet. The Trash has {count} in it, and emptying deletes it for good. Ask the user if "
                "they're sure; only if they say yes, call empty_trash again with confirm true.")
    said = _hub("POST", "/hub/api/avatar/play", {"name": "empty_trash", "wait": True}, timeout=100)["message"]
    if said.startswith("Finished"):
        return f"Done: the Trash is emptied ({count} gone for good)."
    return said


LAST_TRY: dict = {}  # the last move written, as the model wrote it (for checking what went wrong)


def move(what: str, change: str = "") -> str:
    """Do a move with her character on the desktop: one she knows, or a new one she works out (Code AI's model writes
    it, the hub checks and keeps it). change: how to change the move asked for (it's rewritten from the one she has)."""
    known = _hub("GET", "/hub/api/avatar/moves", timeout=10)
    want = _words(what)
    if not want:
        return "Which move?"
    match = next((m for m in known["moves"] if want == _words(m["name"].replace("_", " ")) or want == _words(m["title"])), None)
    if match and not change:
        return _hub("POST", "/hub/api/avatar/play", {"name": match["name"], "wait": True}, timeout=100)["message"]
    system = known["guide"] + "\n\nAnswer with only the JSON object for the move: no other words."
    if match and change and not match["built_in"]:
        had = _hub("GET", f"/hub/api/avatar/moves/{match['name']}", timeout=10)
        ask = (f"Here is the move {match['name']}:\n{json.dumps(had)}\n\nChange it: {change}\n"
               f"Keep its name, {match['name']}. Write the whole move again, changed.")
    else:
        name = "_".join(want)[:40] + ("_2" if match else "")
        ask = f"Write a move for: {what}." + (f" Make it: {change}." if change else "") + f" Name it {name}."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": ask}]
    error = ""
    for attempt in range(2):  # once more if it doesn't come out right, told what was wrong
        text = _write_move(messages)
        LAST_TRY.update(what=what, change=change, text=text, attempt=attempt + 1)
        try:
            learned = _hub("POST", "/hub/api/avatar/moves", {"move": _json_in(text), "play": False}, timeout=10)["move"]
            try:
                said = _hub("POST", "/hub/api/avatar/play", {"name": learned["name"], "wait": True}, timeout=100)["message"]
            except RuntimeError as err:  # learned, but not on the desktop
                return f"Learned it: {learned['title']}. {err}"
            return f"Learned it. {said}"
        except (ValueError, RuntimeError) as err:
            error = str(err)
            LAST_TRY["error"] = error
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That didn't work: {error}\nWrite it again, fixed: only the JSON."}]
    return f"I couldn't work that move out ({error})."


def _def(name, about, props=None, required=None):
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "properties": props or {}, "required": required or []}}}


DEFINITIONS = [
    _def("whats_running", "Which AI tools are running with a model loaded, and how much of the Mac's memory is used."),
    _def("start_tool", "Start one of the tools: Image AI, 3D AI, Code AI or Movie AI.",
         {"name": {"type": "string"}}, ["name"]),
    _def("stop_tool", "Stop one of the tools (frees its memory): Image AI, 3D AI, Code AI or Movie AI.",
         {"name": {"type": "string"}}, ["name"]),
    _def("make_picture", "Make a picture in Image AI from a description. theme: optional, e.g. Becky Style.",
         {"prompt": {"type": "string"}, "theme": {"type": "string"}}, ["prompt"]),
    _def("make_video", "Make a short video with sound in Movie AI from a description of what happens.",
         {"prompt": {"type": "string"}}, ["prompt"]),
    _def("how_are_jobs", "How the queues are going: pictures, videos and Code AI questions waiting or being made."),
    _def("add_note", "Add a note to a notes file, for later. note: what the user said, in their words, tidied only a "
         "little. file: the name of the notes the user said (\"my game notes\" -> game, \"grocery list\" -> grocery, "
         "\"ideas\" -> ideas); each name is its own file, made when first used. Leave file empty when they named none. "
         "Not for game stories (add_game_story).",
         {"note": {"type": "string"}, "file": {"type": "string"}}, ["note"]),
    _def("add_game_story", "Add a game story: a task for Code AI (the local coding AI) to do in the user's game, "
         "written out for it. Use it whenever the user says \"add a game story\", \"new game story\" or \"game "
         "story:\" (not add_note). Write only what the user said, in plain words: never guess files, code or how to "
         "do it (finding that is Code AI's job). said: the user's words for the story, as they said them. title: a "
         "short title, under 8 words. goal: what should be different in the game afterwards, in one or two plain "
         "sentences. size: small (a line of text or a number), medium (one feature), large (many files, or vague). "
         "change: ONLY when the user said the exact old and new text or number: \"old\" → \"new\" (else leave it "
         "empty). leave_alone: only if the user said something must not change. tests: the tests that check this "
         "kind of change, picked from: " + "; ".join(f"{k} ({v})" for k, v in
                                                     (settings.get().get("game_story_tests") or {}).items())
         + " (none that fits: leave it empty). If what they said is too vague to tell what should change, ask them "
         "first instead of adding it.",
         {"said": {"type": "string"}, "title": {"type": "string"}, "goal": {"type": "string"},
          "size": {"type": "string", "enum": list(SIZES)}, "change": {"type": "string"},
          "leave_alone": {"type": "string"}, "tests": {"type": "array", "items": {"type": "string"}}},
         ["said", "title", "goal", "size"]),
    _def("read_game_stories", "Read back the last few game stories' titles, and how many there are.",
         {"how_many": {"type": "integer"}}),
    _def("read_notes", "Read back the last few notes in one notes file (by its name, as for add_note), and how many.",
         {"file": {"type": "string"}, "how_many": {"type": "integer"}}),
    _def("list_notes", "Which notes files there are, and how many notes each has."),
    _def("lights_status", "The house lights (HALO Home): their names, the groups, and whether each light is on, how "
         "bright and how warm. Use it when asked about the lights, or to learn their names."),
    _def("set_lights", "Change the house lights. lights: which ones, as the user named them, a light or a group "
         "(e.g. [\"fireplace\", \"stair\"], [\"main 3\"]), or [\"all\"] for every light. Then only what the user asked "
         "to change: on (true or false), brightness (1 to 100 percent; \"dim it\" with no number: about 30), kelvin "
         "(colour temperature, 2700 = warm to 5000 = cool daylight; \"warmer\": 2700, \"cooler\": 4000 or more). "
         "Turning a light on with no brightness puts it back to how bright it was.",
         {"lights": {"type": "array", "items": {"type": "string"}},
          "on": {"type": "boolean"},
          "brightness": {"type": "number"},
          "kelvin": {"type": "integer"}}, ["lights"]),
    _def("go_to", "Move yourself: you also appear as a little 3D character walking along the bottom of the user's "
         "Mac screen. place: left, right or middle (of the screen you're on), or other_monitor (walk over to the "
         "other screen, e.g. \"go play on the other monitor\"). Use it whenever they ask you to go, walk or move "
         "somewhere on the screen.",
         {"place": {"type": "string", "enum": ["left", "right", "middle", "other_monitor"]}}, ["place"]),
    _def("move", "Do a body movement with your 3D character on the user's screen: wave, jump, dance, bow, sit down, "
         "stretch, jumping jacks, anything they ask you to do with your body. Ones you've never done you work out on "
         "the spot (it takes a little while, so say a few words first, like \"Let me try.\"). what: the move, in a "
         "few words (\"wave\", \"jumping jacks\"). change: only when they want a move you just did done differently "
         "(\"wave with your other hand\", \"faster\", \"arms higher\"): what to change, in their words.",
         {"what": {"type": "string"}, "change": {"type": "string"}}, ["what"]),
    _def("polish_icon", "Walk over to an icon in the Mac's Dock and polish it (your 3D character on the screen). "
         "icon: the app's name as the user said it (\"Safari\", \"Mail\"); empty for any one.",
         {"icon": {"type": "string"}}),
    _def("empty_trash", "Walk over to the Trash in the Mac's Dock, rummage through it, and empty it. Emptying deletes "
         "everything in it for good, so call it first without confirm: it says what's in it. Ask the user, and only "
         "when they say yes call it again with confirm true. Never set confirm unless they just said yes.",
         {"confirm": {"type": "boolean"}}),
    _def("moves_list", "Your 3D character's moves: list them, or change which you do. do: list (which moves you "
         "have), off (the user doesn't want you doing it: \"stop doing the stretch\", \"don't do that again\"), on "
         "(do it again), remove (delete a move you learned, for good; your own ones can only be turned off). what: "
         "the move or moves, in the user's words (several: \"wave, stretch\").",
         {"what": {"type": "string"}, "do": {"type": "string", "enum": ["list", "off", "on", "remove"]}}, ["do"]),
]
_RUN = {"whats_running": whats_running, "start_tool": start_tool, "stop_tool": stop_tool,
        "make_picture": make_picture, "make_video": make_video, "how_are_jobs": how_are_jobs,
        "add_note": add_note, "read_notes": read_notes, "list_notes": list_notes,
        "add_game_story": add_game_story, "read_game_stories": read_game_stories,
        "lights_status": lights_status, "set_lights": set_lights, "go_to": go_to, "move": move, "moves_list": moves_list,
        "polish_icon": polish_icon, "empty_trash": empty_trash}


def run(name: str, arguments) -> str:
    """Do what the model asked; a short line back (what happened, or what went wrong)."""
    try:
        args = json.loads(arguments or "{}") if isinstance(arguments, str) else dict(arguments or {})
        if name not in _RUN:
            return f"There's no tool called {name}."
        return _RUN[name](**args)
    except (TypeError, ValueError) as err:
        return f"Those arguments don't fit {name} ({err})."
    except Exception as err:  # a tool that failed: told to the model, which says so
        return f"That didn't work: {err}"
