"""How much of the Mac's memory its graphics chip (the models) may use, and changing it.

macOS keeps the limit in a system setting, iogpu.wired_limit_mb (0 = its own choice). Changing it needs an administrator:
macOS asks for the password in its own box on the Mac's screen, and the hub never sees it. A restart of the Mac puts it
back to normal.
"""

import ctypes
import subprocess
import sys
import threading

from . import settings

SETTING = "iogpu.wired_limit_mb"
ASK_SECONDS = 180          # how long the password box may stay open
_asking = threading.Lock()  # one password box at a time
_normal = 0


def _sysctl(name: str) -> int | None:
    out = subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else None


def _normal_bytes() -> int:
    """macOS's own limit, as Metal says it (asked while nothing is changed, once)."""
    global _normal
    if not _normal:
        try:
            metal = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
            objc = ctypes.CDLL("/usr/lib/libobjc.dylib")
            metal.MTLCreateSystemDefaultDevice.restype = ctypes.c_void_p
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            send = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
            device = metal.MTLCreateSystemDefaultDevice()
            _normal = send(device, objc.sel_registerName(b"recommendedMaxWorkingSetSize")) if device else 0
        except (OSError, AttributeError, ValueError):
            _normal = 0
    return _normal


def _more_mb() -> int:
    """The raised limit: all the Mac's memory but graphics_keep_gb, which macOS and the other apps need."""
    keep = max(8, int(settings.get().get("graphics_keep_gb", 16)))
    return (_sysctl("hw.memsize") or 0) // 2**20 - keep * 1024


def status() -> dict | None:
    """{limit, more, raised}: the limit now and what More would make it, in bytes. None where there's no such setting
    (not an Apple silicon Mac), or no room to raise it."""
    if sys.platform != "darwin":
        return None
    now = _sysctl(SETTING)
    if now is None:
        return None
    limit, more = now * 2**20 if now else _normal_bytes(), _more_mb() * 2**20
    if not limit or (not now and more <= limit):
        return None
    return {"limit": limit, "more": more, "raised": bool(now)}


def change(raised: bool) -> dict:
    """Raise the limit (or put it back to normal), once macOS has the password. {ok, message, graphics}."""
    if status() is None:
        return {"ok": False, "message": "This computer has no such setting.", "graphics": None}
    if not _asking.acquire(blocking=False):
        return {"ok": False, "message": "The password box is open already, on the Mac's screen.", "graphics": status()}
    try:
        mb = int(_more_mb()) if raised else 0
        why = (f"AI Hub wants to let the models use up to {mb // 1024} GB of memory." if raised
               else "AI Hub wants to put the models' memory limit back to normal.")
        script = (f'do shell script "/usr/sbin/sysctl {SETTING}={mb}" with prompt "{why}" with administrator privileges')
        try:
            done = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True,
                                  timeout=ASK_SECONDS)
        except subprocess.TimeoutExpired:
            return {"ok": False, "message": "Nobody typed the password in time.", "graphics": status()}
        if done.returncode:
            cancelled = "-128" in done.stderr
            return {"ok": False, "message": "Cancelled: nothing was changed." if cancelled
                    else "macOS didn't change it: " + done.stderr.strip()[-160:], "graphics": status()}
        if _sysctl(SETTING) != mb:   # (the setting itself, not what the command said)
            return {"ok": False, "message": "macOS didn't keep the change.", "graphics": status()}
        return {"ok": True, "message": "", "graphics": status()}
    finally:
        _asking.release()
