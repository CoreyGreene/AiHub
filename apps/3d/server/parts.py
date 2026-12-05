"""Flatten parts: picks thin parts of a version and swaps them for flat pictures (a new version).

The work is done by server/parts_worker.py in trellis-mac's Python (it has trimesh, scipy and
OpenCV; ours doesn't), kept running so a model is read once and each tap after that is quick.
It holds no AI model, only the mesh being picked (a few hundred MB at most), and is let go
after a few idle minutes. One request at a time.
"""

import json
import os
import subprocess
import threading
import time
from pathlib import Path

from . import trellis

MARK = "@@PARTS "
WORKER = Path(__file__).with_name("parts_worker.py")
IDLE_SECONDS = 300


class PartsError(Exception):
    pass


_proc: subprocess.Popen | None = None
_lock = threading.Lock()
_last_used = 0.0
_watch = None
_count = 0


def _log():
    return open(trellis.log_path().with_name("parts.log"), "a", encoding="utf-8")


def _start() -> None:
    global _proc, _watch
    folder, python = trellis._paths()
    if not python.exists():
        raise PartsError(f"TRELLIS isn't set up: no {python}. Flattening uses its Python.")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    log = _log()
    log.write(f"\n===== parts worker started {time.ctime()} =====\n")
    log.flush()
    _proc = subprocess.Popen([str(python), "-u", str(WORKER)], cwd=folder, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=log, text=True, bufsize=1)
    _answer(None)
    if _watch is None:
        _watch = threading.Thread(target=_let_go_when_idle, daemon=True)
        _watch.start()


def _answer(job_id) -> dict:
    with _log() as log:
        for line in _proc.stdout:
            if not line.startswith(MARK):
                log.write(line)
                continue
            msg = json.loads(line[len(MARK):])
            if msg.get("ready") or msg.get("id") == job_id:
                if "error" in msg:
                    raise PartsError(_plain(msg["error"]))
                return msg
    raise PartsError("Flattening stopped unexpectedly. Its log: logs/parts.log")


def _plain(error: str) -> str:
    """The worker's error, without the Python name in front."""
    return error.split(": ", 1)[1] if ": " in error else error


def ask(cmd: str, **fields) -> dict:
    global _last_used, _count
    with _lock:
        if _proc is None or _proc.poll() is not None:
            _start()
        _count += 1
        job_id = f"p{_count}"
        _proc.stdin.write(json.dumps({"id": job_id, "cmd": cmd, **fields}) + "\n")
        _proc.stdin.flush()
        try:
            return _answer(job_id)
        finally:
            _last_used = time.time()


def stop() -> None:
    global _proc
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()
        try:
            _proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _proc.kill()
    _proc = None


def _let_go_when_idle() -> None:
    while True:
        time.sleep(30)
        if _proc is not None and not _lock.locked() and time.time() - _last_used > IDLE_SECONDS:
            with _lock:
                stop()


def preview_name(version_id: str) -> str:
    """The picking preview's file, in the model's folder (one per version, overwritten each tap)."""
    return f".pick-{version_id}.glb"

