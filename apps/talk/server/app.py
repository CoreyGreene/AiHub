"""Talk: talk with your local AI. It hears (Whisper), thinks (Code AI's model, through AiHub), does things (actions.py)
and answers out loud (voice.py), a sentence at a time. Also the hub's mic buttons' hearing.

    GET  /                      the Talk page (web/)
    POST /api/transcribe        a recording (the body) -> {text, unfinished, noises}  (the mic buttons, and Talk)
    GET  /api/voices            {voices: [{id, name, about}], voice}           the voice picker
    POST /api/voice  {id}       pick the voice (kept on this machine)
    POST /api/say    {text, voice}        that text said, as audio/wav (to hear a voice)
    POST /api/turn   {history, text, voice}  one turn, as lines of JSON as it goes (brain.py says which)
    GET  /api/assistant          the AI Assistant page: {name, wake_phrase, end_phrase, persona, voice, voices, think_model}
    POST /api/assistant {name?, persona?, voice?, think_model?}   change them (the phrases follow the name)
    GET  /api/thinking-model     {state, model, bigger, message}: Code AI's model, kept loaded (thinker.py says which)
    POST /api/thinking-model {load}  when a bigger model is loaded: load the talking model anyway, or keep it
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

from . import actions, brain, devices, ears, phrase_examples, settings, thinker, turns, voice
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
            voice.unload()


threading.Thread(target=_unloader, daemon=True).start()
thinker.start()  # Code AI's model, loaded now and kept loaded while Talk runs
if settings.get()["always_listening"]:
    LISTENER.start()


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


class TurnRequest(BaseModel):
    text: str
    history: list[dict] = []
    voice: str = ""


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
            for event in brain.turn(req.history[-40:], text, req.voice or settings.get()["voice"], stopped.is_set):
                _last_talk = time.time()
                yield json.dumps(event) + "\n"
        finally:
            stopped.set()

    return StreamingResponse(lines(), media_type="application/x-ndjson")


class MoveRequest(BaseModel):
    what: str
    change: str = ""


@app.post("/api/move")
def try_move(req: MoveRequest) -> dict:
    """Her move tool, without talking (for trying it): {message}."""
    return {"message": actions.run("move", {"what": req.what, "change": req.change})}


@app.get("/api/move/last")
def last_move() -> dict:
    """The last move the model wrote, as it wrote it, and what was wrong with it, if anything."""
    return dict(actions.LAST_TRY)


@app.get("/api/assistant")
def assistant() -> dict:
    """The AI Assistant page: her name (and the phrases that follow it), personality, voice and thinking model."""
    s, raw = settings.get(), settings.raw()
    return {"name": s["name"], "wake_phrase": s["wake_phrase"], "end_phrase": s["end_phrase"],
            "persona": s["persona"], "voice": s["voice"], "voices": voice.voices(), "think_model": s["think_model"],
            "always_listening": s["always_listening"], **_personalities(raw, s)}


def _personalities(raw: dict, s: dict) -> dict:
    """The ready-made personalities (their text with her name in it), and which one she has now ("" = her own)."""
    import json as _json

    shared = _json.loads((settings.ROOT / "server" / "settings.json").read_text())
    name = raw.get("name") or "Octavia"
    found = [{"id": p["id"], "name": p["name"], "about": p.get("about", ""),
              "text": (p.get("text") or shared["persona"]).replace("{name}", name)}
             for p in shared.get("personalities", [])]
    now = " ".join(s["persona"].split())
    return {"personalities": found, "personality": next((p["id"] for p in found if " ".join(p["text"].split()) == now), "")}


class AssistantRequest(BaseModel):
    name: str | None = None
    persona: str | None = None
    voice: str | None = None
    think_model: str | None = None


@app.post("/api/assistant")
def set_assistant(req: AssistantRequest) -> dict:
    """Change any of them (kept on this machine). The wake and goodbye phrases follow the name."""
    s = settings.get()
    if req.name is not None:
        name = " ".join(req.name.split())
        if not 1 <= len(name) <= 30 or not all(c.isalpha() or c in " '-" for c in name):
            raise HTTPException(400, "A name is 1 to 30 letters (spaces, ' and - are fine too).")
        settings.set_local("name", name)
    if req.persona is not None:
        text = req.persona.strip()
        if not text:
            raise HTTPException(400, "Write a little about who she is and how she talks.")
        # her name in it becomes {name}, so it follows her name if that changes
        settings.set_local("persona", text.replace(settings.get()["name"], "{name}"))
    if req.voice is not None:
        if req.voice not in [v["id"] for v in voice.voices()]:
            raise HTTPException(400, "There's no voice by that name.")
        settings.set_local("voice", req.voice)
    if req.think_model is not None and req.think_model != s["think_model"]:
        settings.set_local("think_model", req.think_model)
        thinker.changed()
    return assistant()


@app.get("/api/thinking-model")
def thinking_model() -> dict:
    return thinker.status()


class ThinkingModelRequest(BaseModel):
    load: bool  # True: load the talking model over the bigger one; False: keep the bigger one


@app.post("/api/thinking-model")
def answer_thinking_model(req: ThinkingModelRequest) -> dict:
    return thinker.answer(req.load)


@app.get("/api/live")
async def live():
    """Always listening as it happens, for Octavia on the desktop: server-sent events {state, level}, level being
    how loud her voice is (0 to 1), about 20 a second while something changes, else every few seconds."""
    import asyncio

    async def events():
        last, beat = None, 0.0
        while True:
            now = (LISTENER.state, round(min(1.0, LISTENER.voice / 6000), 2))
            if now != last or time.time() > beat:
                yield f"data: {json.dumps({'state': now[0], 'level': now[1]})}\n\n"
                last, beat = now, time.time() + 5
            await asyncio.sleep(0.05)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


@app.get("/api/listening")
def listening() -> dict:
    return LISTENER.status()


class ListeningRequest(BaseModel):
    on: bool


@app.post("/api/listening")
def set_listening(req: ListeningRequest) -> dict:
    settings.set_local("always_listening", req.on)
    if req.on:
        LISTENER.start()
    else:
        LISTENER.stop()
    time.sleep(0.5)
    return LISTENER.status()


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
