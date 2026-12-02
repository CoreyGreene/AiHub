"""The tools in apps/: start one when its tile is opened, stop it, and say what's running.

Each tool runs as its own program (its own start.py and .venv, since their Python
packages clash), on its own port on this computer only. Memory is the tool and
everything it started (a model server, the TRELLIS worker), the same number
Activity Monitor shows as "Memory".
"""

import ctypes
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import settings

STOP_SECONDS = 15  # how long a tool gets to end by itself

_lock = threading.Lock()
_procs: dict[str, subprocess.Popen] = {}
_state: dict[str, str] = {}  # starting / failed (running and stopped are looked up)
_errors: dict[str, str] = {}


def apps() -> list[dict]:
    return settings.get()["apps"]


def find(app_id: str) -> dict | None:
    return next((a for a in apps() if a["id"] == app_id), None)


def folder(app: dict) -> Path:
    return (settings.ROOT / app["folder"]).resolve()


def log_path(app: dict) -> Path:
    logs = settings.ROOT / "logs"
    logs.mkdir(exist_ok=True)
    return logs / f"{app['id']}.log"


def set_up(app: dict) -> bool:
    """A tool is set up once its .venv exists. The hub never makes one itself:
    some install several GB (PyTorch), so that's done by hand, once."""
    return (folder(app) / ".venv").exists()


def answering(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def state(app: dict) -> str:
    """running / starting / stopped / failed / not_set_up"""
    with _lock:
        s = _state.get(app["id"])
    if s == "starting":
        return s
    if answering(app["port"]):
        return "running"
    if not set_up(app):
        return "not_set_up"
    return s or "stopped"


def start(app: dict) -> None:
    """Start the tool if it isn't running yet; returns at once (it starts in the background)."""
    if state(app) in ("running", "starting") or not set_up(app):
        return
    models = settings.folder("models_dir") / app.get("models", "")  # Lights AI has no models
    env = {
        **os.environ,
        "AIHUB": "1",
        "AIHUB_MODELS_DIR": str(models),
        "AIHUB_SAFETY_DIR": str(settings.folder("models_dir") / settings.get()["safety_models"]),
        "AIHUB_URL": f"http://127.0.0.1:{os.environ.get('AIHUB_PORT', '8000')}",  # the hub, for tools that use others
    }
    log = open(log_path(app), "a")
    log.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} starting {app['name']}\n")
    log.flush()
    proc = subprocess.Popen(
        [sys.executable, "start.py", "--host", "127.0.0.1", "--port", str(app["port"])],
        cwd=folder(app), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True,  # its own process group, so Stop ends everything it started
    )
    with _lock:
        _procs[app["id"]] = proc
        _state[app["id"]] = "starting"
        _errors.pop(app["id"], None)
    threading.Thread(target=_wait_until_up, args=(app, proc), daemon=True).start()


def _wait_until_up(app: dict, proc: subprocess.Popen) -> None:
    deadline = time.time() + settings.get()["start_seconds"]
    while time.time() < deadline:
        if answering(app["port"]):
            with _lock:
                _state.pop(app["id"], None)
            return
        if proc.poll() is not None:
            break
        time.sleep(0.4)
    _end(proc)
    with _lock:
        _state[app["id"]] = "failed"
        _errors[app["id"]] = _last_lines(log_path(app)) or "It didn't start."


def _last_lines(path: Path, n: int = 12) -> str:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-n:]).strip()


def stop(app: dict) -> None:
    with _lock:
        proc = _procs.pop(app["id"], None)
        _state.pop(app["id"], None)
    if proc and proc.poll() is None:
        _end(proc)
    else:
        # Started some other way (or by an earlier hub): end whatever answers on its port.
        _end_programs(_tree(_listener(app["port"])))


def _end(proc: subprocess.Popen) -> None:
    """End a tool the hub started: everything in its process group."""
    _end_programs([pid for pid in _programs() if _group(pid) == proc.pid], proc)


def _end_programs(pids: list[int], proc: subprocess.Popen | None = None) -> None:
    """Ask them to end, and wait until they all have (start.py ends at once, the tool itself takes a moment). Any
    still there after a while (a live feed held open, say) are ended for them, so none is left behind."""
    for pid in pids:
        _signal(pid, signal.SIGTERM)
    deadline = time.time() + STOP_SECONDS
    while True:
        if proc:
            proc.poll()  # (once it's ended, let it go: until then it still counts as there)
        pids = [pid for pid in pids if _alive(pid)]
        if not pids or time.time() > deadline:
            break
        time.sleep(0.1)
    for pid in pids:
        _signal(pid, signal.SIGKILL)


def stop_all() -> None:
    """When the hub stops: every tool that's running, also one an earlier hub started (nothing is left behind)."""
    for app in apps():
        with _lock:
            proc = _procs.get(app["id"])
        if (proc and proc.poll() is None) or answering(app["port"]):
            stop(app)


def _group(pid: int) -> int:
    try:
        return os.getpgid(pid)
    except OSError:
        return 0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


# ---- memory -------------------------------------------------------------------

def _programs() -> dict[int, tuple[int, str]]:
    """Every program on the computer: pid -> (its parent's pid, its command line)."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="], capture_output=True, text=True,
                         errors="replace").stdout
    found = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2:
            found[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return found


def _tree(root: int | None, programs: dict | None = None) -> list[int]:
    if not root:
        return []
    kids: dict[int, list[int]] = {}
    for pid, (ppid, _command) in (programs if programs is not None else _programs()).items():
        kids.setdefault(ppid, []).append(pid)
    todo, seen = [root], []
    while todo:
        pid = todo.pop()
        seen.append(pid)
        todo.extend(kids.get(pid, []))
    return seen


def _listener(port: int) -> int | None:
    out = subprocess.run(["lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
                         capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None


class _RUsage(ctypes.Structure):  # rusage_info_v2 (macOS)
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
        "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime",
        "child_user_time", "child_system_time", "child_pkg_idle_wkups", "child_interrupt_wkups",
        "child_pageins", "child_elapsed_abstime", "diskio_bytesread", "diskio_byteswritten")]


_libc = ctypes.CDLL("libc.dylib") if sys.platform == "darwin" else None


def _footprint(pid: int) -> int:
    """Memory one program uses: its footprint on a Mac (counts graphics memory too), else its RSS."""
    if _libc:
        info = _RUsage()
        if _libc.proc_pid_rusage(pid, 2, ctypes.byref(info)) == 0:
            return info.phys_footprint
        return 0
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return 0


SMALL = 256 * 2**20  # a program under this is added to its tool's "pages and small programs"


def _program_name(command: str, tool: str) -> str:
    """What a big program of a tool's is called: its model (--model's last folder), else the tool. (The path runs to
    the next option: a folder with a space in it, /Volumes/Samsung 2TB/..., was named "Samsung".)"""
    found = re.search(r"--model[ =](.+?)(?= --|$)", command)
    return found.group(1).strip().rstrip("/").rsplit("/", 1)[-1] if found else tool


def _parts(pids: list[int], programs: dict, tool: str) -> list[dict]:
    """A tool's programs, each with its memory, biggest first; the small ones added together at the end."""
    sizes = sorted(((_footprint(pid), programs.get(pid, (0, ""))[1]) for pid in pids), reverse=True, key=lambda x: x[0])
    out = [{"name": _program_name(command, tool), "memory": size} for size, command in sizes if size >= SMALL]
    small = [size for size, _command in sizes if size < SMALL]
    if sum(small):
        out.append({"name": "Pages and small programs" if out else "Its pages", "memory": sum(small)})
    return out


def _hub_pids(programs: dict) -> list[int]:
    """The hub's own programs: itself, and the AI Hub window when that started it (not the tools under them)."""
    me = os.getpid()
    parent = programs.get(me, (0, ""))[0]
    window = "AI Hub.app/" in programs.get(parent, (0, ""))[1]
    return [me] + ([parent] if window else [])


def memory(app: dict, programs: dict | None = None) -> list[dict]:
    """The memory of a tool and everything it started, program by program: [{name, memory}]."""
    with _lock:
        proc = _procs.get(app["id"])
    root = proc.pid if proc and proc.poll() is None else _listener(app["port"])
    programs = programs if programs is not None else _programs()
    return _parts(_tree(root, programs), programs, app["name"])


def mac_memory() -> dict:
    """{used, total} in bytes for the whole computer (used = apps + wired + compressed, like Activity Monitor)."""
    if sys.platform != "darwin":
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        kb = lambda k: int(info[k].split()[0]) * 1024  # noqa: E731
        return {"used": kb("MemTotal") - kb("MemAvailable"), "total": kb("MemTotal")}
    total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout)
    vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout.splitlines()
    page = int(vm[0].split("page size of")[1].split()[0])
    pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in (l.split(":") for l in vm[1:] if ":" in l)}
    app_pages = pages.get("Anonymous pages", 0) - pages.get("Pages purgeable", 0)
    used = (app_pages + pages.get("Pages wired down", 0) + pages.get("Pages occupied by compressor", 0)) * page
    return {"used": used, "total": total}


def status() -> dict:
    out, programs = [], _programs()
    for app in apps():
        s = state(app)
        parts = memory(app, programs) if s == "running" else []
        out.append({
            "id": app["id"], "name": app["name"], "about": app.get("about", ""), "state": s,
            "tile": app.get("tile", True),
            "memory": sum(p["memory"] for p in parts), "parts": parts,
            "error": _errors.get(app["id"], "") if s == "failed" else "",
        })
    hub = sum(_footprint(pid) for pid in _hub_pids(programs))
    # total: all of AI Hub's memory, for the one number in its bar (the tools' parts and the hub's add up to it)
    return {"apps": out, "hub": hub, "total": hub + sum(a["memory"] for a in out), "mac": mac_memory()}
