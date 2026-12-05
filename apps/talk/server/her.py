"""Octavia, the assistant who answers here: her own app (the Octavia repo) has the mind and the body;
Talk has the ears and the voice.

While she's open she checks in every few seconds (POST /api/assistant/here: where to reach her, her name, her
phrases, her voice). Talk listens for her name only while those keep coming, and before it chimes it checks once
more that she answers (answering()): if she doesn't, there's no chime and no reply. What you say goes to her as words
(POST <her>/api/turn); her answer comes back as sentences, and Talk says each one (voice.py).
"""

import json
import threading
import time

import httpx

from . import ears, voice

FRESH = 15  # seconds since her last check-in that she still counts as here
HELLO = ("name", "wake_phrase", "end_phrase", "end_phrase_aliases", "voice")

_her = {"url": "", "at": 0.0, "hello": {}}
_warm_state = {"done": False}  # her voice and Whisper loaded since she arrived


def here(hello: dict) -> dict:
    """Her check-in (or {gone: true} when she stops)."""
    if hello.get("gone"):
        if hello.get("url") in ("", None, _her["url"]):
            _her.update(url="", at=0.0, hello={})
    else:
        arrived = not present()
        _her.update(url=str(hello.get("url") or "").rstrip("/"), at=time.time(),
                    hello={k: hello[k] for k in HELLO if hello.get(k)})
        if arrived:  # she's just opened: have Whisper and her voice ready before you say her name
            _warm_state["done"] = False
            threading.Thread(target=_warm, args=(hello.get("voice") or "",), daemon=True).start()
    return status()


def _warm(voice_id: str) -> None:
    import io
    import wave

    try:
        quiet = io.BytesIO()
        with wave.open(quiet, "wb") as w:  # half a second of silence: enough to load Whisper
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b"\0" * 16000)
        ears.transcribe(quiet.getvalue(), "audio/wav")
    except Exception:  # (nothing heard in silence: fine, it's loaded)
        pass
    try:
        if voice_id:
            voice.speak("Hi.", voice_id)
    except Exception:  # (it loads when she first speaks, then)
        pass
    _warm_state["done"] = True


def present() -> bool:
    return bool(_her["url"]) and time.time() - _her["at"] < FRESH


def status() -> dict:
    return {"here": present(), "url": _her["url"] if present() else "", "name": _her["hello"].get("name", ""),
            "warm": _warm_state["done"]}


def answering() -> bool:
    """Is she there right now? (Asked before the chime.)"""
    if not present():
        return False
    try:
        return httpx.get(_her["url"] + "/api/here", timeout=1.5).status_code < 400
    except httpx.HTTPError:
        return False


def ask(method: str, path: str, body: dict | None = None) -> dict | None:
    """A quick question for her server (her thinking model, for the Talk page); None if she isn't there."""
    if not present():
        return None
    try:
        r = httpx.request(method, _her["url"] + path, json=body, timeout=5)
        return r.json() if r.status_code < 400 else None
    except (httpx.HTTPError, ValueError):
        return None


def overlay(data: dict) -> dict:
    """Her name, phrases and voice, as she last said them, over Talk's own settings."""
    if present():
        data.update(_her["hello"])
    return data


def turn(history: list[dict], text: str, voice_id: str, stop=lambda: False, image: str = ""):
    """One turn, answered by her: the same events Talk's pages and the iPhone app always had, {"say", "audio"},
    {"did"}, {"error"} and last {"done", "messages"}. Talk adds the audio. image: what the iPhone's camera sees
    (a JPEG, base64), passed on for her to look at if she needs to."""
    if not present():
        yield {"error": "Octavia isn't open on the Mac. Open her to talk."}
        yield {"done": True, "messages": []}
        return
    try:
        with httpx.stream("POST", _her["url"] + "/api/turn", json={"history": history, "text": text, "image": image},
                          timeout=httpx.Timeout(10, read=900)) as r:
            if r.status_code >= 400:
                yield {"error": f"She couldn't answer ({r.status_code})."}
                yield {"done": True, "messages": []}
                return
            for line in r.iter_lines():
                if stop():
                    return  # leaving the stream stops her turn too
                if not line.strip():
                    continue
                event = json.loads(line)
                if "say" in event:
                    import base64
                    event["audio"] = base64.b64encode(voice.speak(event["say"], voice_id)).decode()
                yield event
    except httpx.HTTPError as err:
        yield {"error": f"Couldn't reach her ({type(err).__name__})."}
        yield {"done": True, "messages": []}
