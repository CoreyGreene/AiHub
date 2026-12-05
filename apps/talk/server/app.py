"""Talk: the ears and the voice. It hears (Whisper: the hub's mic buttons, and the Talk page), listens for Octavia's
name on the Mac while she's open (listener.py), passes what you say to her (her.py: her own app thinks and does
things) and says her answer out loud (voice.py), a sentence at a time.

    GET  /                      the Talk page (web/)
    POST /api/transcribe        a recording (the body) -> {text, unfinished, noises}  (the mic buttons, and Talk)
    GET  /api/voices            {voices: [{id, name, about}], voice}           the voice picker
    POST /api/voice  {id}       pick the voice (kept on this machine)
    POST /api/say    {text, voice}        that text said, as audio/wav (to hear a voice)
    POST /api/speak  {text, voice}        that text said out loud on the Mac's speakers, her mouth moving with it
                                          (/api/live): Octavia's connector, when Claude has her say something
    POST /api/turn   {history, text, voice, image?}  one turn (image: the iPhone camera's JPEG, for her), as lines of JSON as it goes: Octavia answers, Talk speaks (her.py)
    POST /api/assistant/here {url, name, wake_phrase, end_phrase, end_phrase_aliases, voice} | {url, gone}
                                Octavia's check-in, every few seconds while she's open (her.py)
    GET  /api/assistant          who answers: {name, wake_phrase, end_phrase, voice, here} (the iPhone app, the Talk page)
    GET  /api/thinking-model     her thinking model (Code AI's, kept loaded by her app), asked of her
    POST /api/thinking-model {load}  when a bigger model is loaded: load hers anyway, or keep it (passed to her)
    GET  /api/live               Always listening as it happens: server-sent events {state, level} (Octavia)
    GET  /api/listening          Always listening: {on, state, message, wake_word, log}
    POST /api/listening {on}     turn it on or off (kept on this machine)
    GET  /api/devices            {inputs, outputs, mic, speakers}: the microphones and speakers, and the ones picked
    POST /api/devices {mic, speakers}   pick them by name ("" = the Mac's default; kept on this machine)
"""

import json
import threading
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import devices, ears, her, phrase_examples, settings, turns, voice
from .listener import LISTENER, _wav, _words, match

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_last_talk = 0.0


@app.middleware("http")
async def fresh_page(request, call_next):
    """The page's files are checked for changes every time, so an update shows at once (no old copy)."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["cache-control"] = "no-cache"
    return response


def _unloader():
    """Let go of Whisper and the voices once nothing has been said for a while."""
    while True:
        time.sleep(30)
        if LISTENER.state in ("listening", "thinking", "speaking"):
            continue
        idle = time.time() - max(ears.last_used(), _last_talk)
        if idle > settings.get()["unload_after_minutes"] * 60:
            # listening for a wake phrase uses Whisper all the time: keep it then
            if not (LISTENER.state == "waiting" and settings.get()["wake_mode"] == "phrase"):
                ears.unload()
            if not her.present():  # while she's open, her voice stays ready
                voice.unload()


threading.Thread(target=_unloader, daemon=True).start()


def _listen_while_shes_here():
    """Always listening runs only while Octavia is open (she checks in): her name means nothing without her."""
    while True:
        want = settings.get()["always_listening"] and her.present()
        if want and LISTENER.state == "off":
            LISTENER.start()
        elif not want and LISTENER.state != "off":
            LISTENER.stop()
            if settings.get()["always_listening"]:
                LISTENER.message = "Listening starts when Octavia is open on the Mac."
        time.sleep(2)


threading.Thread(target=_listen_while_shes_here, daemon=True).start()


@app.post("/api/transcribe")
async def transcribe(request: Request) -> dict:
    data = await request.body()
    if not data:
        raise HTTPException(400, "Nothing was recorded.")
    if len(data) > settings.get()["max_mb"] * 1024 * 1024:
        raise HTTPException(400, "That recording is too long.")
    try:
        text = await _in_thread(ears.transcribe, data, request.headers.get("content-type", "audio/webm"))
    except ears.NotHeard as err:
        raise HTTPException(400, str(err))
    # for the Talk page's turn-taking: does it sound cut off (wait for more), or is it just "mm-hmm"
    return {"text": text, "unfinished": turns.unfinished(text), "noises": turns.just_noises(text)}


async def _in_thread(fn, *args):
    import anyio

    return await anyio.to_thread.run_sync(lambda: fn(*args))


@app.get("/api/voices")
def voices() -> dict:
    return {"voices": voice.voices(), "voice": settings.get()["voice"]}


class VoiceRequest(BaseModel):
    id: str


@app.post("/api/voice")
def pick_voice(req: VoiceRequest) -> dict:
    if req.id not in [v["id"] for v in voice.voices()]:
        raise HTTPException(400, "There's no voice by that name.")
    settings.set_local("voice", req.id)
    return voices()


class SayRequest(BaseModel):
    text: str
    voice: str = ""


@app.post("/api/say")
async def say(req: SayRequest):
    text = req.text.strip()[:500]
    if not text:
        raise HTTPException(400, "Nothing to say.")
    wav = await _in_thread(voice.speak, text, req.voice or settings.get()["voice"])
    return Response(wav, media_type="audio/wav")


_saying = {"on": False, "level": 0.0}  # /api/speak, playing now: how loud (for /api/live)


@app.post("/api/speak")
async def speak(req: SayRequest) -> dict:
    text = req.text.strip()[:500]
    if not text:
        raise HTTPException(400, "Nothing to say.")
    if LISTENER.state in ("listening", "thinking", "speaking") or _saying["on"]:
        raise HTTPException(409, "She's talking with you right now.")
    wav = await _in_thread(voice.speak, text, req.voice or settings.get()["voice"])
    await _in_thread(_out_loud, wav)
    return {"said": text}


def _out_loud(wav: bytes) -> None:
    """Play it on the speakers Talk uses, and say how loud it is as it goes."""
    import io
    import wave

    import numpy as np
    import sounddevice as sd

    with wave.open(io.BytesIO(wav)) as w:
        rate, data = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    _saying["on"] = True
    try:
        sd.play(data, rate, device=devices.pick("output")[0])
        start, length = time.time(), len(data) / rate
        while time.time() - start < length:
            at = int((time.time() - start) * rate)
            piece = data[max(0, at - rate // 20):at + rate // 20].astype(np.float32)
            _saying["level"] = float(np.sqrt(np.mean(piece ** 2))) if len(piece) else 0.0
            time.sleep(0.04)
        sd.wait()
    finally:
        _saying.update(on=False, level=0.0)


class TurnRequest(BaseModel):
    text: str
    history: list[dict] = []
    voice: str = ""
    image: str = ""  # the iPhone's camera, when it's on: a JPEG (base64), passed on to her


@app.post("/api/turn")
def turn(req: TurnRequest):
    """One turn: the answer as lines of JSON as it's written and spoken. Stopping the request (the page does when
    you interrupt) stops the turn."""
    global _last_talk
    _last_talk = time.time()
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "Say something first.")
    stopped = threading.Event()

    def lines():
        global _last_talk
        try:
            for event in her.turn(req.history[-40:], text, req.voice or settings.get()["voice"], stopped.is_set, req.image):
                _last_talk = time.time()
                yield json.dumps(event) + "\n"
        finally:
            stopped.set()

    return StreamingResponse(lines(), media_type="application/x-ndjson")


@app.get("/api/assistant")
def assistant() -> dict:
    """Who answers (the iPhone app, the Talk page): her name, phrases and voice, as she says them while she's open."""
    s = settings.get()
    return {"name": s["name"], "wake_phrase": s["wake_phrase"], "end_phrase": s["end_phrase"], "voice": s["voice"],
            "here": her.present()}


@app.get("/api/thinking-model")
def thinking_model() -> dict:
    """Her thinking model (Code AI's, kept loaded by her app): asked of her, for the Talk page."""
    return her.ask("GET", "/api/thinking-model") or {"state": ""}


class ThinkingModelRequest(BaseModel):
    load: bool


@app.post("/api/thinking-model")
def answer_thinking_model(req: ThinkingModelRequest) -> dict:
    return her.ask("POST", "/api/thinking-model", {"load": req.load}) or {"state": ""}


@app.get("/api/live")
async def live():
    """Always listening as it happens, for Octavia on the desktop: server-sent events {state, level}, level being
    how loud her voice is (0 to 1), about 20 a second while something changes, else every few seconds."""
    import asyncio

    async def events():
        last, beat = None, 0.0
        while True:
            if _saying["on"]:  # /api/speak
                now = ("speaking", round(min(1.0, _saying["level"] / 6000), 2))
            else:
                now = (LISTENER.state, round(min(1.0, LISTENER.voice / 6000), 2))
            if now != last or time.time() > beat:
                yield f"data: {json.dumps({'state': now[0], 'level': now[1]})}\n\n"
                last, beat = now, time.time() + 5
            await asyncio.sleep(0.05)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


@app.post("/api/assistant/here")
def assistant_here(hello: dict) -> dict:
    """Octavia checking in (every few seconds while she's open), or saying she's gone. The answer says whether Talk
    is ready for her: Whisper and her voice loaded (warm), and listening for her name (or Always listening is off)."""
    found = her.here(hello)
    listening = LISTENER.state != "off" or not settings.get()["always_listening"]
    return {**found, "listening": listening, "ready": found["warm"] and listening}


@app.get("/api/assistant/here")
def assistant_here_status() -> dict:
    return her.status()


@app.get("/api/listening")
def listening() -> dict:
    return {**LISTENER.status(), "her": her.status()}


class ListeningRequest(BaseModel):
    on: bool


@app.post("/api/listening")
def set_listening(req: ListeningRequest) -> dict:
    settings.set_local("always_listening", req.on)
    if req.on and her.present():
        LISTENER.start()
    elif not req.on:
        LISTENER.stop()
    else:
        LISTENER.message = "Listening starts when Octavia is open on the Mac."
    time.sleep(0.5)
    return listening()


@app.get("/api/devices")
def list_devices() -> dict:
    if LISTENER.state == "off":
        devices.refresh()  # read the list again (only safe with no microphone open)
    s = settings.get()
    return {**devices.listing(), "mic": s.get("mic", ""), "speakers": s.get("speakers", "")}


class DevicesRequest(BaseModel):
    mic: str = ""
    speakers: str = ""


@app.post("/api/devices")
def pick_devices(req: DevicesRequest) -> dict:
    settings.set_local("mic", req.mic)
    settings.set_local("speakers", req.speakers)
    if LISTENER.state != "off":  # open the new microphone
        LISTENER.stop()
        LISTENER.start()
        time.sleep(0.5)
    return list_devices()


@app.get("/api/phrase-examples")
def phrase_example_status() -> dict:
    s = settings.get()
    return {"phrases": {"wake": s["wake_phrase"], "end": s["end_phrase"]},
            "counts": phrase_examples.counts(s), "minimum": phrase_examples.MIN_EXAMPLES,
            "wake_mode": s["wake_mode"]}


@app.post("/api/phrase-examples/{kind}")
def record_phrase_example(kind: str, test: bool = False) -> dict:
    import sounddevice as sd

    status = phrase_example_status()
    if kind not in status["phrases"]:
        raise HTTPException(404, "Choose the wake or goodbye phrase.")
    if kind == "wake" and status["wake_mode"] != "phrase":
        raise HTTPException(409, "Voice examples for waking need phrase mode.")
    if LISTENER.status()["on"]:
        raise HTTPException(409, "Turn Always listening off before recording examples.")
    if test and status["counts"][kind] < status["minimum"]:
        raise HTTPException(409, "Record more examples before testing.")
    phrase = status["phrases"][kind]
    try:
        with sd.InputStream(device=devices.pick("input")[0], samplerate=phrase_examples.RATE,
                            channels=1, dtype="int16") as mic:
            samples, overflow = mic.read(3 * phrase_examples.RATE)
        if overflow:
            raise phrase_examples.SampleError("The recording dropped some audio. Try again.")
        if test:
            samples = samples[:, 0]
            matched = phrase_examples.matches(kind, phrase, samples)
            try:
                heard = ears.transcribe(_wav(samples), "audio/wav")
            except ears.NotHeard:
                heard = ""
            if kind == "wake":
                whisper_matched = match(heard, phrase) is not None
            else:
                aliases = settings.get()["end_phrase_aliases"]
                whisper_matched = any(_words(heard) == _words(option) for option in (phrase, *aliases))
            return {"matched": matched, "heard": heard, "whisper_matched": whisper_matched}
        phrase_examples.add(kind, phrase, samples[:, 0])
    except sd.PortAudioError as err:
        raise HTTPException(400, "Couldn't record from the selected Mac microphone.") from err
    except phrase_examples.SampleError as err:
        raise HTTPException(400, str(err)) from err
    return phrase_example_status()


@app.delete("/api/phrase-examples")
def clear_phrase_examples() -> dict:
    phrase_examples.clear()
    return phrase_example_status()


app.mount("/", StaticFiles(directory=settings.ROOT / "web", html=True), name="web")
