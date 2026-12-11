"""The models, each in its own program (mlx_lm's server, see model_server.py), on its own port.

One model works on the queue's questions at a time. Talk's model (held with keep()) may stay loaded beside it, but
only while both fit with headroom_gb of the Mac's memory still free: otherwise it's let go to make room.

ensure() loads the model a question asks for (letting go of others as above), stream() asks it and yields the
answer as it comes, unload() lets go, let_go() frees memory for another tool (the hub's make-room).
"""

import atexit
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import settings

GB = 1024**3
_lock = threading.Lock()
_load_lock = threading.Lock()  # one load at a time (the queue's worker, Talk's chat, Talk's warm-up)
_servers: dict[str, dict] = {}  # model id -> {proc, port, state (loading / ready), used (time), busy (streams)}
_keep = {"id": None, "until": 0.0}  # a model held in memory for Talk while it renews the hold (keep())
_queue = {"id": None}  # the model the queue's tasks use (ensure(queue=True)): let go of last, for others
_judge = {"id": None}  # the loop check's judge, held beside the queue's model while the queue runs (hold_judge)
_sizes: dict[str, int] = {}


class ModelError(Exception):
    pass


def _url(path: str, model_id: str) -> str:
    return f"http://127.0.0.1:{_servers[model_id]['port']}{path}"


def _alive(model_id: str) -> bool:
    server = _servers.get(model_id)
    return server is not None and server["proc"].poll() is None


def loaded_ids() -> list[str]:
    """The models in memory (or loading), the one used last first."""
    with _lock:
        return sorted((i for i in _servers if _alive(i)), key=lambda i: -_servers[i]["used"])


def is_ready(model_id: str) -> bool:
    with _lock:
        return _alive(model_id) and _servers[model_id]["state"] == "ready"


def pids() -> list[int]:
    with _lock:
        return [s["proc"].pid for i, s in _servers.items() if _alive(i)]


def loaded() -> dict:
    """The model in memory used last (or loading), for the top of the page; "also": the other one, by name."""
    ids = loaded_ids()
    if not ids:
        return {"id": None, "name": None, "state": "none", "pid": None, "also": []}
    with _lock:
        server = _servers.get(ids[0])
        if server is None:
            return {"id": None, "name": None, "state": "none", "pid": None, "also": []}
        m = settings.model(ids[0]) or {}
        return {"id": ids[0], "name": m.get("name", ids[0]), "state": server["state"], "pid": server["proc"].pid,
                "also": [(settings.model(i) or {}).get("name", i) for i in ids[1:]]}


def _stop(model_id: str) -> None:
    with _lock:
        server = _servers.pop(model_id, None)
    if server is not None and server["proc"].poll() is None:
        server["proc"].terminate()
        try:
            server["proc"].wait(timeout=20)
        except subprocess.TimeoutExpired:
            server["proc"].kill()
            server["proc"].wait()


def unload(but: str | None = None) -> None:
    """Let go of every model (but this one)."""
    for model_id in list(_servers):
        if model_id != but:
            _stop(model_id)


def keep(model_id: str | None, minutes: float = 5) -> None:
    """Hold this model in memory: it isn't let go when the queue is idle, until the hold runs out (Talk renews it
    every minute while it runs). It's still let go when another model needs its room, or by Settings or Stop.
    None: no hold."""
    _keep.update(id=model_id, until=time.time() + minutes * 60 if model_id else 0.0)


def kept() -> str | None:
    return _keep["id"] if time.time() < _keep["until"] else None


def size(model_id: str) -> int:
    """The model's files, in bytes: how big it is in memory, near enough."""
    m = settings.model(model_id or "")
    if m is None:
        return 0
    if m["path"] not in _sizes:
        _sizes[m["path"]] = sum(f.stat().st_size for f in Path(m["path"]).rglob("*") if f.is_file())
    return _sizes[m["path"]]


def free_bytes() -> int:
    """The Mac's memory not in use (as Activity Monitor counts used: apps + wired + compressed)."""
    total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
    vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    page = int(re.search(r"page size of (\d+)", vm).group(1))
    pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in
             (line.split(":") for line in vm.splitlines()[1:] if ":" in line)}
    used = (pages.get("Anonymous pages", 0) - pages.get("Pages purgeable", 0) + pages.get("Pages wired down", 0)
            + pages.get("Pages occupied by compressor", 0)) * page
    return total - used


def fits(model_id: str, headroom_gb: float | None = None) -> bool:
    """Would this model load with headroom_gb of memory still free (beside what's loaded now)? (headroom_gb: another
    margin than the setting's, e.g. the loop check's judge's)"""
    headroom = settings.get()["headroom_gb"] if headroom_gb is None else headroom_gb
    return free_bytes() - size(model_id) >= headroom * GB


def judge_headroom() -> float:
    """The memory left free when the loop check's judge loads beside the working model (the user, 2026-12-10: 8 GB,
    not headroom_gb's 16: the Mac's other apps and house services leave ~38 GB beside Qwen, and the judge with 16 never
    fit, though both ran fine with 13-17 GB to spare)."""
    s = settings.get()
    return float(s.get("judge_headroom_gb", s["headroom_gb"]))


def let_go(need: int, in_use: set[str]) -> list[str]:
    """Free about `need` bytes for another tool: models no question is using, the queue's first, Talk's last.
    The names of those let go."""
    held = kept()
    order = sorted((i for i in loaded_ids() if i not in in_use), key=lambda i: i == held)
    freed, names = 0, []
    for model_id in order:
        if freed >= need:
            break
        with _lock:
            busy = model_id in _servers and _servers[model_id]["busy"]
        if busy:
            continue
        freed += size(model_id)
        names.append((settings.model(model_id) or {}).get("name", model_id))
        _stop(model_id)
    return names


# when CodeAi stops (Ctrl+C), the models' programs stop with it
atexit.register(unload)


def ensure(model_id: str, on_stage=lambda stage: None, queue: bool = False) -> None:
    """Have this model loaded and answering. Waits while it loads (up to 15 minutes). queue: for a task in the
    queue (its model is then let go of last when another one needs room)."""
    with _load_lock:
        _ensure(model_id, on_stage, queue)


def beside(model_id: str, headroom_gb: float | None = None) -> bool:
    """Have this model loaded beside the ones loaded now, letting none of them go (the loop check's second opinion,
    asked while the working model waits). Only if it's loaded already or fits with headroom_gb still free: False
    when it doesn't (nothing is loaded then), or when it fails to load."""
    with _load_lock:
        if is_ready(model_id):
            with _lock:
                _servers[model_id]["used"] = time.time()
            return True
        if not fits(model_id, headroom_gb):
            return False
        try:
            _stop(model_id)   # one that stopped, or never finished loading
            _start(model_id, settings.model(model_id), lambda stage: None)
            return True
        except (ModelError, StopIteration):
            return False


def _ensure(model_id: str, on_stage, queue: bool = False) -> None:
    m = settings.model(model_id)
    if m is None:
        raise ModelError(f"There's no model '{model_id}' on this computer.")
    held = kept()
    if queue:
        # the queue works with one model at a time: its last one (research, then work) is let go, unless Talk holds it
        last = _queue["id"]
        _queue["id"] = model_id
        if last and last != model_id and last != held and last != _judge["id"] and not _busy(last):
            _stop(last)
    if is_ready(model_id):
        with _lock:
            _servers[model_id]["used"] = time.time()
        return
    _stop(model_id)  # one that stopped, or never finished loading
    # The others stay loaded beside it while it fits (2026-11-29: Finder's notes asked for Gemma 26B a second after a
    # task loaded Gemma 31B, and the old rule, one model at a time, let go of the task's: it failed with 60 GB free).
    # When it doesn't fit: models nothing is using first, then the loop judge, Talk's, the queue's and one answering
    # last.
    for other in sorted((i for i in loaded_ids() if i != model_id), key=lambda i: _keep_rank(i, held)):
        if fits(model_id):
            break
        _stop(other)
    _start(model_id, m, on_stage)


def _busy(model_id: str) -> bool:
    with _lock:
        return model_id in _servers and _servers[model_id]["busy"] > 0


def _keep_rank(model_id: str, held: str | None) -> tuple:
    """The order models are let go of to make room: the lowest first (then the one used longest ago)."""
    with _lock:
        used = _servers[model_id]["used"] if model_id in _servers else 0.0
    return (_busy(model_id), model_id == _queue["id"], model_id == held, model_id == _judge["id"], used)


def hold_judge(model_id: str | None) -> None:
    """While the queue runs (tasks._run), the loop check's judge stays loaded beside the working model: let go of
    after other unused models when room is needed, and not when the queue moves on to another model (the user,
    2026-12-06: the judge loaded only when a check came, and by then there was often no room for it). None: no hold."""
    _judge["id"] = model_id or None


def room_for(ids: list[str], headroom_gb: float | None = None) -> dict:
    """Would these models all be in memory together with headroom_gb free, letting go of any other model for them?
    What's had: memory free now plus every loaded model's (each is either one of these or could be let go); what's
    needed: their sizes plus the headroom. {fits, have_gb, need_gb, free_gb, headroom_gb, sizes: {name: GB}}."""
    ids = [i for i in dict.fromkeys(ids) if i and settings.model(i)]
    free = free_bytes()
    # (only the ready ones, 2026-12-10: one still loading hasn't taken its memory yet, so it's in `free` already;
    # counted too, a Go pressed while Qwen loaded after a restart found 57.8 GB twice and passed, and the judge then
    # never fit)
    have = free + sum(size(i) for i in loaded_ids() if is_ready(i))
    headroom = settings.get()["headroom_gb"] if headroom_gb is None else headroom_gb
    need = sum(size(i) for i in ids) + headroom * GB
    gb = lambda b: round(b / GB, 1)
    return {"fits": have >= need, "have_gb": gb(have), "need_gb": gb(need), "free_gb": gb(free),
            "headroom_gb": headroom, "sizes": {settings.model(i)["name"]: gb(size(i)) for i in ids}}


def _start(model_id: str, m: dict, on_stage) -> None:
    """Start this model's program and wait while it loads (the room for it is made already)."""
    on_stage("loading")
    s = settings.get()
    log = open(settings.folder("logs_dir") / "model.log", "a")
    log.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} loading {m['name']} ({m['path']})\n")
    log.flush()
    env = {**os.environ, "CODEAI_CACHE_GB": str(s["cache_gb"])}
    with _lock:
        taken = {srv["port"] for srv in _servers.values()}
    # (a third port for the loop check's second opinion, beside the working model and Talk's)
    port = next(p for p in range(s["model_port"], s["model_port"] + 3) if p not in taken)
    if _omlx(m):   # (oMLX, the user, 2026-12-03: the same model by another server, much quicker in the hand test)
        command, name = _omlx_command(m, port, s)
        env = {**env, "HF_HUB_OFFLINE": "1"}
    elif _vlm(m):   # (a model only mlx-vlm runs, e.g. Qwen3.8 Flash Next: its own server, in the Python m["python"] names)
        python = str(Path(m.get("python", "")).expanduser())
        if not m.get("python") or not Path(python).exists():
            raise ModelError(f"{m['name']} needs mlx-vlm: set its \"python\" (a Python with mlx-vlm) in settings.")
        command = [python, "-m", "mlx_vlm.server", "--model", m["path"], "--host", "127.0.0.1", "--port", str(port),
                   *m.get("server_args", [])]
        env = {**env, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        # what it read stays in memory, so a turn reads only what's new (2026-11-30: without it, a run spent 38 of its
        # 72 minutes rereading its own conversation). In memory only: mlx-vlm would also write it to the disk.
        env.update(APC_ENABLED="1" if s.get("vlm_reuse") else "0", APC_DISK_ENABLED="0",
                   APC_CHECKPOINT_ENTRIES=str(s["prompt_cache_size"]))
    else:
        command = [sys.executable, "-m", "server.model_server", "--model", m["path"], "--host", "127.0.0.1",
                   "--port", str(port), "--prompt-cache-size", str(s["prompt_cache_size"]), *m.get("server_args", [])]
    proc = subprocess.Popen(command, cwd=settings.ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    with _lock:
        _servers[model_id] = {"proc": proc, "port": port, "state": "loading", "used": time.time(), "busy": 0,
                              "model": name if _omlx(m) else m["path"] if _vlm(m) else ""}
    for _ in range(900):
        if proc.poll() is not None:
            _stop(model_id)
            raise ModelError(f"{m['name']} stopped while loading (see logs/model.log).")
        try:
            urllib.request.urlopen(_url("/v1/models", model_id), timeout=2)
            if _vlm(m) or _omlx(m):   # (they answer that before the model has loaded: a question loads it)
                probe = {"model": name if _omlx(m) else m["path"], "messages": [{"role": "user", "content": "hi"}],
                         "max_tokens": 1}
                urllib.request.urlopen(urllib.request.Request(_url("/v1/chat/completions", model_id),
                                       json.dumps(probe).encode(), {"Content-Type": "application/json"}), timeout=600)
            with _lock:
                _servers[model_id]["state"] = "ready"
            return
        except (urllib.error.URLError, OSError, KeyError):
            time.sleep(1)
    _stop(model_id)
    raise ModelError(f"{m['name']} didn't finish loading in 15 minutes.")


def _vlm(m: dict) -> bool:
    return m.get("server") == "mlx_vlm"


def _omlx(m: dict) -> bool:
    return m.get("server") == "omlx"


def _omlx_command(m: dict, port: int, s: dict) -> tuple[list[str], str]:
    """oMLX's server for this one model: a folder of its own (omlx_dir/models/<id>) holding just a link to the model's
    folder, so it finds no other; its SSD cache in omlx_dir/cache; on Code AI's port, never 8000 (the hub's); no web
    pages; and its own memory guard off (Code AI and the hub decide what stays loaded). (The command line, the model's
    name in its questions.)"""
    base = Path(str(s.get("omlx_dir") or "~/.omlx/codeai")).expanduser()
    folder = base / "models" / m["id"]
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(m["path"]).name
    link = folder / name
    if link.is_symlink() and os.readlink(link) != m["path"]:
        link.unlink()
    if not link.exists():
        link.symlink_to(m["path"])
    (base / "cache").mkdir(parents=True, exist_ok=True)
    program = str(Path(m.get("command") or s.get("omlx_command") or OMLX).expanduser())
    if not Path(program).exists():
        raise ModelError(f"{m['name']} needs oMLX: {program} isn't there (the app, from github.com/jundot/omlx).")
    return ([program, "serve", "--model-dir", str(folder), "--host", "127.0.0.1", "--port", str(port), "--headless",
             "--paged-ssd-cache-dir", str(base / "cache"), "--memory-guard", "off", *m.get("server_args", [])], name)


OMLX = "/Applications/oMLX.app/Contents/MacOS/omlx-cli"
CHARS_A_TOKEN = 4.0   # (Qwen3.8 in oMLX, 2026-12-03: 4,900 characters of thinking and answer were 1,211 tokens)


def piece_tokens(m: dict, text: str) -> int:
    """How many tokens a piece of the stream holds. mlx_lm and mlx-vlm send one token a piece; oMLX sends several at
    once (2026-12-03: 499 pieces for about 3,850 tokens, so the speed showed 8 a second for its 78, and thinking budgets
    let it think 8 times as long): counted by its length."""
    return max(1, round(len(text) / CHARS_A_TOKEN)) if _omlx(m) else 1


def vlm(m: dict) -> bool:
    """A server that keeps what it has read of a conversation and takes a turn's thinking back with it (mlx-vlm, oMLX):
    jobs.py keeps their tools listed, gives Qwen its earlier thinking, and the loop penalty, for these."""
    return _vlm(m) or _omlx(m)


SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p", "repetition_penalty", "presence_penalty")
_sampling: dict[str, dict] = {}


def sampling(m: dict, thinking_off: bool = False) -> dict:
    """How the model picks its words: its makers' own settings (its folder's generation_config.json: Gemma 4's
    temperature 1.0, top_p 0.95, top_k 64), with the model's "sampling" in Code AI's settings over them. Without
    them the model server picks the single likeliest word every time (temperature 0), and thinking models then go round
    in circles, the same sentence again and again (the user's runs, 2026-11-28). thinking_off: its "sampling_off" over
    those too (Qwen 4's makers give one set for thinking and another for answering straight away)."""
    path = m.get("path", "")
    if path not in _sampling:
        try:
            config = json.loads((Path(path) / "generation_config.json").read_text())
        except (OSError, ValueError):
            config = {}
        _sampling[path] = {k: config[k] for k in SAMPLING_KEYS if isinstance(config.get(k), (int, float))}
    mine = {**(m.get("sampling") or {}), **((m.get("sampling_off") or {}) if thinking_off else {})}
    return {**_sampling[path], **{k: v for k, v in mine.items() if k in SAMPLING_KEYS}}


def stream(model_id: str, messages: list[dict], template: dict, stop: threading.Event, tools: list | None = None,
           cut=lambda: False, extra: dict | None = None):
    """Ask that model (loaded with ensure()), marked busy meanwhile so let_go() leaves it. Yields ("thinking", text), ("answer", text) and ("tool", call) pieces as they come,
    then ("finish", reason). template: settings for the model's chat template (its thinking level). Stops early
    when `stop` is set (finish "stopped"), or when cut() says so (finish "budget": its thinking budget is used up)."""
    body = {
        "messages": messages,
        "max_tokens": settings.get()["max_tokens"],
        "stream": True,
        "chat_template_kwargs": template,
        **sampling(settings.model(model_id) or {}, thinking_off=template.get("enable_thinking") is False),
        **(extra or {}),   # (this turn's own, over them: jobs' presence penalty after a loop)
    }
    if tools:
        body["tools"] = tools
    if not is_ready(model_id):
        # let go of (to make room for another, or by make-room) between its load and this question: loaded again
        ensure(model_id, queue=model_id == _queue["id"])
    with _lock:
        if model_id not in _servers:
            raise ModelError("The model was let go before it could answer. Ask again.")
        _servers[model_id]["busy"] += 1
        _servers[model_id]["used"] = time.time()
        url = _url("/v1/chat/completions", model_id)
        if _servers[model_id].get("model"):
            body["model"] = _servers[model_id]["model"]   # (mlx-vlm's server refuses a question without it)
    try:
        yield from _stream(url, body, stop, cut)
    finally:
        with _lock:
            if model_id in _servers:
                _servers[model_id]["busy"] -= 1


def _stream(url: str, body: dict, stop: threading.Event, cut):
    """The model's answer as it's written. stop and cut() are checked every second, not only when a word arrives, so
    the time limit and Stop work while the model is still reading its prompt (a long conversation can take it a
    minute or more before its first word). The reading happens in a helper thread; giving up closes the connection.
    Finish: the model's own reason, "stopped", "budget" (cut), "broken" (its server sent an error instead: ("error",
    message) comes first), or "lost" (the answer ended without the model saying it had finished: its server stopped,
    e.g. Code AI was shut down)."""
    import queue as queue_module

    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    lines: queue_module.Queue = queue_module.Queue()
    held = {"response": None, "quit": False}

    def read():
        try:
            response = urllib.request.urlopen(request, timeout=3600)
        except urllib.error.HTTPError as err:
            lines.put(("refused", err.read().decode(errors="replace")[:300]))
            return
        except (urllib.error.URLError, OSError) as err:
            lines.put(("lost", str(err)))
            return
        held["response"] = response
        try:
            with response:
                for raw in response:
                    if held["quit"]:
                        return
                    lines.put(("line", raw))
        except Exception as err:   # (closed under it when given up on: http.client can raise most anything then)
            if not held["quit"]:
                lines.put(("lost", str(err)))
            return
        lines.put(("end", None))

    threading.Thread(target=read, daemon=True).start()

    def give_up():
        held["quit"] = True
        try:
            if held["response"] is not None:
                held["response"].close()
        except (OSError, ValueError):
            pass

    split = _ThinkSplitter()
    finish, done = None, False
    pending: dict[int, dict] = {}   # tool calls arriving in pieces (mlx-vlm: the name, then its arguments bit by bit)
    while True:
        try:
            kind, item = lines.get(timeout=1)
        except queue_module.Empty:
            if stop.is_set():
                finish = "stopped"
                break
            if cut():
                finish = "budget"
                break
            continue
        if kind == "refused":
            raise ModelError(f"The model refused the question: {item}")
        if kind == "lost":
            finish = "lost"
            break
        if kind == "end":
            break
        if stop.is_set():
            finish = "stopped"
            break
        if cut():
            finish = "budget"
            break
        line = item.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            break
        try:
            parsed = json.loads(data)
        except ValueError:
            continue
        if parsed.get("error"):   # (mlx-vlm, its stream failing: {"error": ...}, then the end; the model's still there)
            err = parsed["error"]
            yield "error", (err.get("message") if isinstance(err, dict) else str(err)) or "an error"
            finish = "broken"
            break
        choice = (parsed.get("choices") or [{}])[0]
        delta = choice.get("delta") or {}
        reasoning = delta.get("reasoning") or delta.get("reasoning_content")
        if reasoning:
            yield "thinking", reasoning
        if delta.get("content"):
            yield from split.feed(delta["content"])
        for call in delta.get("tool_calls") or []:
            # joined by index into whole calls, given out when the answer ends (mlx_lm sends each whole: the same)
            n = call.get("index", len(pending))
            fn = call.get("function") or {}
            if n not in pending:
                pending[n] = {"id": call.get("id") or f"call{n}", "type": "function",
                              "function": {"name": fn.get("name") or "", "arguments": ""}}
            whole = pending[n]["function"]
            if fn.get("name") and not whole["name"]:
                whole["name"] = fn["name"]
            args = fn.get("arguments")
            whole["arguments"] += args if isinstance(args, str) else json.dumps(args) if args else ""
        finish = choice.get("finish_reason") or finish
    give_up()
    for n in sorted(pending):
        if pending[n]["function"]["name"]:
            yield "tool", pending[n]
    if finish is None and not done:
        finish = "lost"   # (it ended without a finish or [DONE]: the model's server went away mid-answer)
    yield "finish", finish or "stop"


class _ThinkSplitter:
    """Some models write their thinking into the answer between <think> and </think>: move it to the thinking."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.inside = False
        self.held = ""

    def feed(self, text: str):
        text = self.held + text
        self.held = ""
        while text:
            tag = self.CLOSE if self.inside else self.OPEN
            at = text.find(tag)
            if at < 0:
                # keep back a piece that might be the start of a tag
                keep = next((n for n in range(len(tag) - 1, 0, -1) if text.endswith(tag[:n])), 0)
                out, self.held = (text[:-keep], text[-keep:]) if keep else (text, "")
                if out:
                    yield ("thinking" if self.inside else "answer"), out
                return
            if at:
                yield ("thinking" if self.inside else "answer"), text[:at]
            self.inside = not self.inside
            text = text[at + len(tag):]
