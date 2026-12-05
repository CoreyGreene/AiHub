"""Building a project's notes: walk the folder, ask Code AI (through the hub) for a short note on each file, and
write <output>/notes/<the file's path>.md.

One build at a time, in a background thread; the page follows it with GET /api/build. A file whose note already
holds its current hash is skipped, so building again only does what changed.
"""

import fnmatch
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import httpx

from . import settings

NOTE_PROMPT = """You write short notes about files, so a search tool can later find the right file for a task.

Read the file below and write:
1. Two to four plain sentences: what this file is for, what it does, and what it is used with.
2. A line starting "Key words:" with the names and things in it someone might search for (functions, types,
   settings, objects, topics), comma separated.

No headings, no lists other than that, no code. Don't guess at things the file doesn't show."""

CONVERSATION_PROMPT = """You write short notes about saved conversations between a user and their assistant (or things the
user asked it to remember), so the right one can be found later from a question about it.

Read it and write:
1. Two to four plain sentences saying what was said: the topics, and the specific names, places, things, numbers,
   dates, plans and decisions in it (e.g. "The user plans to call their game's new ship the Kestrel, blue with orange
   stripes."). Don't say it's a conversation, a file or a log; just what it's about.
2. A line starting "Key words:" with the names, things and topics in it someone might ask about, comma separated.

No headings, no lists other than that. Don't guess at things it doesn't say."""

PROMPTS = {"files": NOTE_PROMPT, "conversations": CONVERSATION_PROMPT}  # a project's kind: how its notes are written

HASH_LINE = re.compile(r"<!-- finder: sha256=([0-9a-f]{64})")


class BuildError(Exception):
    pass


# ---------- which files ----------

def _skip_dir(name: str, cfg: dict) -> bool:
    return (name.startswith(".") or name in cfg.get("skip", [])
            or any(name.startswith(s) for s in cfg.get("skip_starting", [])))


def skipped_by_project(rel: str, skip: list[str]) -> bool:
    """A project's own skips: paths inside its folder (a folder skips everything in it); * patterns work too."""
    for s in skip:
        if rel == s or rel.startswith(s + "/") or ("*" in s and fnmatch.fnmatch(rel, s)):
            return True
    return False


def clean_skips(raw) -> list[str]:
    """One path per entry (or per line), inside the indexed folder: no leading ./ or /, no trailing /."""
    lines = raw.splitlines() if isinstance(raw, str) else list(raw or [])
    out = []
    for line in lines:
        s = str(line).strip().strip("/")
        s = s[2:] if s.startswith("./") else s
        if s and ".." not in s.split("/") and s not in out:
            out.append(s)
    return out


def files_in(source: Path, cfg: dict, skip: list[str] = ()) -> tuple[list[Path], list[dict]]:
    """The files to make notes for, and the ones left out (with why), both sorted by path. skip: the project's
    own skips (see skipped_by_project): left out quietly, like the settings' skips."""
    keep, left = [], []
    skip = list(skip)
    skip_ext = {e.lower() for e in cfg.get("skip_ext", [])}
    max_bytes = int(cfg.get("max_file_kb", 512)) * 1024
    for dirpath, dirnames, filenames in os.walk(source):
        here = Path(dirpath).relative_to(source)
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d, cfg)
                             and not skipped_by_project(str(here / d) if str(here) != "." else d, skip))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = str(path.relative_to(source))
            if (name.startswith(".") or path.suffix.lower() in skip_ext or name in skip_ext
                    or skipped_by_project(rel, skip)):
                continue  # quietly: pictures, models and the like are expected
            try:
                size = path.stat().st_size
                if size > max_bytes:
                    left.append({"path": rel, "why": f"bigger than {max_bytes // 1024} KB"})
                    continue
                if b"\0" in path.read_bytes()[:8192]:
                    left.append({"path": rel, "why": "not text"})
                    continue
            except OSError as err:
                left.append({"path": rel, "why": err.strerror or "can't read it"})
                continue
            keep.append(path)
    return keep, left


def pieces(text: str, size: int) -> list[tuple[int, int, str]]:
    """Split text into pieces of about size characters at blank lines: (first line, last line, text)."""
    lines = text.splitlines(keepends=True)
    out, start, length = [], 0, 0
    for i, line in enumerate(lines):
        length += len(line)
        at_break = not line.strip() or length >= size * 1.25
        if length >= size and at_break:
            out.append((start + 1, i + 1, "".join(lines[start:i + 1])))
            start, length = i + 1, 0
    if start < len(lines) or not out:
        out.append((start + 1, max(len(lines), 1), "".join(lines[start:])))
    return out


# ---------- asking Code AI ----------

def _hub(cfg: dict) -> str:
    return (os.environ.get("AIHUB_URL") or cfg.get("hub") or "http://127.0.0.1:8000").rstrip("/")


def _start_code_ai(client: httpx.Client, hub: str) -> None:
    """Ask the hub to start Code AI, and wait (up to 2 minutes) until it runs."""
    r = client.post(f"{hub}/hub/api/apps/code/start")
    if r.status_code >= 400:
        raise BuildError(f"The hub couldn't start Code AI: {r.json().get('detail', r.status_code)}")
    for _ in range(120):
        time.sleep(1)
        apps = client.get(f"{hub}/hub/api/status").json()["apps"]
        state = next((a["state"] for a in apps if a["id"] == "code"), "missing")
        if state == "running":
            return
        if state != "starting":
            raise BuildError(f"Code AI didn't start ({state}). The AI Hub page shows why.")
    raise BuildError("Code AI took too long to start.")


def ask(client: httpx.Client, cfg: dict, rel: str, text: str, part: str = "", prompt: str = NOTE_PROMPT) -> str:
    where = f"File: {rel}" + (f" ({part})" if part else "")
    note = chat(client, cfg, [{"role": "system", "content": prompt},
                              {"role": "user", "content": f"{where}\n\n```\n{text}\n```"}])
    if not note:
        raise BuildError("Code AI gave an empty note.")
    return note


def chat(client: httpx.Client, cfg: dict, messages: list[dict]) -> str:
    """One answer from Code AI's model (note_model), thinking off, through the hub; starts Code AI if needed."""
    hub = _hub(cfg)
    body = {"model": cfg.get("note_model", ""), "thinking": "off", "messages": messages}
    for attempt in (1, 2):
        try:
            answer = []
            with client.stream("POST", f"{hub}/code/api/chat", json=body) as r:
                if r.status_code == 503 and attempt == 1:
                    _start_code_ai(client, hub)
                    continue
                if r.status_code >= 400:
                    r.read()
                    raise BuildError(f"Code AI: {r.json().get('detail', r.status_code)}")
                for line in r.iter_lines():
                    if not line.strip():
                        continue
                    msg = json.loads(line)
                    if "error" in msg:
                        raise BuildError(f"Code AI: {msg['error']}")
                    answer.append(msg.get("answer", ""))
            return "".join(answer).strip()
        except httpx.ConnectError:
            raise BuildError(f"AI Hub isn't running at {hub}. Start it (python3 start.py in the Ai-Hub folder).")
    raise BuildError("Code AI didn't answer.")


# ---------- one note file ----------

def note_path(output: Path, rel: str) -> Path:
    return output / "notes" / (rel + ".md")


def has_note(output: Path, rel: str, digest: str) -> bool:
    path = note_path(output, rel)
    if not path.exists():
        return False
    found = HASH_LINE.search(path.read_text(errors="replace")[:500])
    return bool(found and found.group(1) == digest)


def make_note(client: httpx.Client, cfg: dict, source: Path, output: Path, path: Path, stop: threading.Event,
              prompt: str = NOTE_PROMPT) -> None:
    rel = str(path.relative_to(source))
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    parts = pieces(text, int(cfg.get("piece_chars", 24000)))
    body = []
    for first, last, chunk in parts:
        if stop.is_set():
            return
        if len(parts) == 1:
            body.append(ask(client, cfg, rel, chunk, prompt=prompt))
        else:
            body.append(f"## Lines {first}–{last}\n\n" + ask(client, cfg, rel, chunk, f"lines {first}–{last}", prompt))
    head = (f"# {rel}\n<!-- finder: sha256={hashlib.sha256(raw).hexdigest()} bytes={len(raw)} "
            f"model={cfg.get('note_model', '')} made={time.strftime('%Y-%m-%d %H:%M:%S')} -->\n\n")
    out = note_path(output, rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(head + "\n\n".join(body) + "\n")


# ---------- the build ----------

class Build:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.state = {"state": "idle"}

    def view(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def _set(self, **changes) -> None:
        with self.lock:
            self.state.update(changes)

    def start(self, project: dict) -> dict:
        if self.thread and self.thread.is_alive():
            raise BuildError(f"Already building {self.state.get('project')}. Stop it first.")
        source, output = Path(project["source"]), Path(project["output"])
        if not source.is_dir() or not output.is_dir():
            raise BuildError("Can't find the project's folders any more. Change it and pick them again.")
        self.stop.clear()
        self.state = {"state": "starting", "project": project["name"], "phase": "notes", "done": 0, "total": 0,
                      "removed": 0,
                      "made": 0, "vectors_done": 0, "vectors_total": 0, "vectors_made": 0,
                      "unchanged": 0, "current": "", "left_out": [], "errors": [], "started": time.time(),
                      "finished": None}
        self.thread = threading.Thread(target=self._run, args=(source, output, project.get("skip", []),
                                                                PROMPTS[project.get("kind") or "files"]), daemon=True)
        self.thread.start()
        return self.view()

    def request_stop(self) -> None:
        self.stop.set()

    def _run(self, source: Path, output: Path, skip: list[str], prompt: str = NOTE_PROMPT) -> None:
        cfg = settings.load()
        try:
            files, left = files_in(source, cfg, skip)
            self._set(state="building", total=len(files), left_out=left)
            self._tidy(output, {str(p.relative_to(source)) for p in files})
            with httpx.Client(timeout=httpx.Timeout(10.0, read=600.0)) as client:
                for path in files:
                    if self.stop.is_set():
                        break
                    rel = str(path.relative_to(source))
                    self._set(current=rel)
                    try:
                        if has_note(output, rel, hashlib.sha256(path.read_bytes()).hexdigest()):
                            self._set(unchanged=self.state["unchanged"] + 1)
                        else:
                            make_note(client, cfg, source, output, path, self.stop, prompt)
                            if not self.stop.is_set():
                                self._set(made=self.state["made"] + 1)
                    except BuildError as err:
                        if "isn't running" in str(err) or "didn't start" in str(err) or "too long" in str(err):
                            raise  # no point trying the rest
                        self._set(errors=self.state["errors"] + [{"path": rel, "why": str(err)}])
                    except OSError as err:
                        self._set(errors=self.state["errors"] + [{"path": rel, "why": err.strerror or str(err)}])
                    self._set(done=self.state["done"] + 1)
            if not self.stop.is_set():
                self._vectors(source, output, files, cfg)
            stopped = self.stop.is_set()
            self._set(state="stopped" if stopped else "done", current="", finished=time.time())
            if not stopped:
                _mark_built(output, self.view())
        except BuildError as err:
            self._set(state="failed", current="", finished=time.time(),
                      errors=self.state["errors"] + [{"path": "", "why": str(err)}])
        except Exception as err:  # keep the page told, whatever happened
            self._set(state="failed", current="", finished=time.time(),
                      errors=self.state["errors"] + [{"path": "", "why": f"Something went wrong: {err}"}])


    def _tidy(self, output: Path, keep: set[str]) -> None:
        """Forget files that are gone (deleted, moved, or now skipped): their notes and their index rows."""
        from . import index

        gone = [rel for rel in existing_notes(output) if rel not in keep]
        if not gone:
            return
        if not keep:
            raise BuildError("The folder to index looks empty, so nothing was removed. Is it still there?")
        for rel in gone:
            note_path(output, rel).unlink(missing_ok=True)
        _drop_empty_folders(output / "notes")
        index.remove(output, gone)
        self._set(removed=len(gone))

    def _vectors(self, source: Path, output: Path, files: list[Path], cfg: dict) -> None:
        """Second phase: a vector for every note that's new or changed (index.sqlite)."""
        from . import index
        from .embed import EmbedError

        self._set(phase="vectors", current="")

        def progress(done, total, rel):
            self._set(vectors_done=done, vectors_total=total, current=rel)

        try:
            made = index.update(output, [str(p.relative_to(source)) for p in files], cfg, progress, self.stop)
        except EmbedError as err:
            raise BuildError(str(err))
        self._set(vectors_made=made)


def existing_notes(output: Path) -> list[str]:
    """The files that have notes in this output folder (their paths in the indexed folder)."""
    base = output / "notes"
    if not base.is_dir():
        return []
    return sorted(str(p.relative_to(base))[:-3] for p in base.rglob("*.md") if p.is_file())


def _drop_empty_folders(base: Path) -> None:
    for folder in sorted((p for p in base.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        try:
            folder.rmdir()  # only empty ones go
        except OSError:
            pass


def _mark_built(output: Path, view: dict) -> None:
    marker = output / "finder.json"
    try:
        data = json.loads(marker.read_text())
    except (OSError, ValueError):
        data = {"finder": 1}
    data.update(built=time.strftime("%Y-%m-%d %H:%M:%S"), files=view["total"], errors=len(view["errors"]))
    marker.write_text(json.dumps(data, indent=2) + "\n")


build = Build()
