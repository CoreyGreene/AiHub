"""Always listening, on this Mac: Talk waits for the wake word through the Mac's own microphone, then holds a
conversation out of its speakers, with no page open.

  waiting    listening for the wake phrase, one of two ways (wake_mode):
             "phrase": a short stretch of speech (a few seconds at most) is written down by Whisper on this Mac and
                       checked for the phrase (wake_phrase), then thrown away. Any phrase works, and the rest of what
                       was said in the same breath is the first question ("Hello Octavia, what's running?").
             "model":  a wake word model (openWakeWord, a few MB, on the processor), for "Hey Jarvis".
             Nothing said is kept or sent.
  listening  after the wake word (a chime), what you say is recorded until you pause
  thinking   written down (Whisper) and answered by Octavia (her.py), a sentence at a time
  speaking   played through the speakers; talking over it stops it and listens (see _conversation)
After an answer it listens a little longer for a follow-up without the wake word. The end phrase
returns it to waiting immediately.
"""

import io
import queue
import threading
import time
import wave
from collections import deque

import numpy as np

from . import devices, ears, her, phrase_examples, settings, turns

RATE = 16000
FRAME = 1280  # 80 ms, what the wake word model reads at a time


class Listener:
    def __init__(self):
        self.state = "off"
        self.message = ""
        self.log: list[dict] = []  # the latest exchanges, for the page: {who, text}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frames: queue.Queue = queue.Queue(maxsize=500)
        self._floor = 200.0  # the room's own loudness (int16 RMS), followed while waiting
        self._wake_checks = 0
        self._wake_result = ""
        self._yours = 0.0  # how loud you were when you woke her (0: not known)
        self.voice = 0.0  # how loud her voice is right now (what's playing), for Octavia on the desktop
        self._echo = 0.1  # how loud her voice is in the mic, per bit of loudness played (learned as she talks)

    # ---------- on and off ----------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.message = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.state = "off"

    def status(self) -> dict:
        s = settings.get()
        said = s["wake_phrase"] if s["wake_mode"] == "phrase" else s["wake_word_said"]
        return {"on": self.state != "off", "state": self.state, "message": self.message,
                "wake_word": said, "end_phrase": s["end_phrase"], "end_phrase_aliases": s["end_phrase_aliases"],
                "wake_checks": self._wake_checks, "last_wake_result": self._wake_result, "log": self.log[-20:]}

    def _speech_gate(self, s: dict, kind: str) -> float:
        minimum = s["speech_level"]
        if phrase_examples.ready(kind, s[f"{kind}_phrase"]):
            minimum = min(minimum, 150)
        return max(minimum, self._floor * 3)

    def _note(self, who: str, text: str) -> None:
        self.log.append({"who": who, "text": text, "time": time.time()})
        del self.log[:-40]

    # ---------- the loop ----------

    def _run(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as err:
            self.message = f"Always listening needs its packages ({err.name}): python3 start.py installs them."
            self.state = "off"
            return
        s = settings.get()
        try:
            waker = PhraseWaker(self) if s["wake_mode"] == "phrase" else ModelWaker()
        except WakeError as err:
            self.message = str(err)
            self.state = "off"
            return

        def heard(indata, frames, when, status):  # the microphone's own thread: hand the frames over
            try:
                self._frames.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass

        # Open the microphone (the one picked: devices.py), listen, and if it goes away (unplugged, or another
        # device plugged in under it), open it again: Always listening stays on.
        while not self._stop.is_set():
            devices.refresh()
            mic, note = devices.pick("input")
            try:
                stream = sd.InputStream(device=mic, samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME,
                                        callback=heard)
                stream.start()
            except Exception as err:
                self.state = "waiting"
                self.message = f"Waiting for a microphone ({err}). Trying again every 5 seconds."
                self._stop.wait(5)
                continue
            self.message = note
            self.state = "waiting"
            try:
                self._listen(stream, waker)
            finally:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            if not self._stop.is_set():
                self.message = "The microphone went away: opening it again…"
                self._stop.wait(2)
        self.state = "off"

    def _listen(self, stream, waker) -> None:
        """Wait for the wake phrase until stopped, or until the microphone stops sending (it went away)."""
        silent_since = last_frame = time.time()
        while not self._stop.is_set():
            frame = self._get()
            if frame is None:
                if not stream.active or time.time() - last_frame > 3:
                    return
                continue
            last_frame = time.time()
            rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
            # a microphone macOS hasn't allowed gives pure silence: say so
            if rms > 0:
                silent_since = time.time()
                if self.message.startswith("The Mac"):
                    self.message = ""
            elif time.time() - silent_since > 4:
                self.message = ("The Mac isn't letting Talk use the microphone. Allow it in System Settings → "
                                "Privacy & Security → Microphone for the app Ai-Hub runs in (for example "
                                "Terminal), then turn Always listening off and on.")
            self._floor = 0.98 * self._floor + 0.02 * min(rms, self._floor * 3 + 50)
            self._yours = 0.0
            woke = waker.feed(frame, rms)
            if woke is not None:
                waker.reset()
                if not her.answering():  # she isn't there to answer: no chime, no reply
                    continue
                self._conversation(waker, woke)
                waker.reset()
                self.state = "waiting"
                last_frame = time.time()

    def _get(self, timeout: float = 0.5):
        try:
            return self._frames.get(timeout=timeout)
        except queue.Empty:
            return None

    def _drain(self) -> None:
        while not self._frames.empty():
            self._frames.get_nowait()

    # ---------- a conversation ----------

    def _conversation(self, waker, first: str = "") -> None:
        """Talk until the end phrase, or until nothing more is said. The microphone is heard the whole time, also
        while she thinks and speaks, so nothing you say is lost:
          - talking while she thinks: she waits; if it's more of what you were saying, it's all asked together
          - talking over her (clearly louder than her own voice in the mic): she stops; what you say is next
            ("mm-hmm", or her own voice coming back, and she carries on where she was)
          - a pause after words that sound unfinished ("...and", "um") waits longer before she answers
          - a click, a breath, or a voice much quieter than yours isn't you, whatever Whisper makes of it: it
            changes nothing
        first: what was said in the same breath as the wake phrase, or ""."""
        import sounddevice as sd

        s = settings.get()
        _chime(up=True)
        self._drain()
        end_phrases = {tuple(_words(p)) for p in (s["end_phrase"], *s["end_phrase_aliases"])} - {()}
        history: list[dict] = []
        speech = _Speech()
        asked, ask_at = first, (time.time() + s["carry_on_seconds"] if first else None)
        answer: _Answer | None = None
        checked = ""            # the words so far, when a pause after unfinished-sounding words is waited out
        give_up = time.time() + s["first_words_seconds"]
        self.state = "listening"
        if first:
            self._note("you", first)

        def stop_playing():
            if answer and answer.playing:
                sd.stop()
                answer.cut()

        while not self._stop.is_set():
            now = time.time()
            frame = self._get(timeout=0.03)

            # --- her answer: take what's ready, and play it unless you're talking
            if answer:
                answer.take(self)
                if answer.playing and now >= answer.playing["end"]:
                    answer.finish_sentence()
                if not answer.playing and answer.waiting and not speech.speaking:
                    sentence = answer.waiting.pop(0)
                    sd.play(sentence["data"], sentence["rate"], device=devices.pick("output")[0])
                    answer.start_sentence(sentence)
                    self.state = "speaking"
                if answer.over():
                    if answer.said:
                        self._note("hub", " ".join(answer.said))
                    history += answer.kept
                    answer = None
                    give_up = time.time() + s["follow_up_seconds"]
                    self.state = "listening"

            self.voice = answer.level_now() if answer and answer.playing else 0.0

            # --- your voice
            if frame is not None:
                rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
                # people talking across the room are much quieter than you were when you woke her
                gate = max(self._speech_gate(s, "end"), self._yours * s["others_level"])
                start_after = 0.0
                level = answer.level_now() if answer else 0.0
                if level:  # she's talking (or just was): only a voice clearly louder than hers in the mic is you
                    self._learn_echo(rms, level, speech.speaking)
                    gate = max(gate, self._echo * level * 2.5)
                if answer and answer.playing:
                    start_after = s["barge_seconds"]  # her voice can blip: talking over her has to last
                was = speech.speaking
                speech.feed(frame, rms > gate, start_after)
                if speech.speaking and not was:
                    stop_playing()  # you're talking: she stops (and starts again if it wasn't you)
                    self.state = "listening"

            # --- you paused: is that the end of what you're saying?
            if speech.speaking and frame is not None:
                pause, longest = speech.quiet, speech.seconds() >= s["longest_seconds"]
                if pause == 0:
                    checked = ""
                elif pause >= s["pause_seconds"] or longest:
                    if not checked:
                        try:
                            checked = ears.transcribe(_wav(speech.audio()), "audio/wav") or " "
                        except ears.NotHeard as err:
                            self.message, checked = str(err), " "
                        # a few words and no voice in the sound: Whisper made them up
                        noise = len(_words(checked)) <= 3 and not turns.has_voice(
                            speech.audio(), speech.loud, RATE, FRAME)
                    if longest or noise or not turns.unfinished(checked) or pause >= s["unfinished_pause_seconds"]:
                        text, checked = checked.strip(), ""
                        audio = speech.audio()
                        speech.reset()
                        outcome = self._heard(text, audio, answer, end_phrases, s, noise)
                        if outcome == "end":
                            if answer:
                                stop_playing()
                                answer.cancel(self)
                            break
                        if outcome == "ignore":  # not words, or not you: carry on as before
                            if answer:
                                answer.resume()
                            continue
                        if answer:  # you said something new: her answer gives way
                            stop_playing()
                            together = answer.nothing_said() and outcome != "wake"
                            history += answer.cancel(self)
                            if together:  # she hadn't said anything yet: it was all one thing, asked together
                                text = f"{answer.text} {text}".strip()
                            answer = None
                        if outcome == "wake":
                            _chime(up=True)
                            self._drain()
                            asked, ask_at = "", None
                            give_up = time.time() + s["first_words_seconds"]
                            self.state = "listening"
                            continue
                        self._note("you", text)
                        asked, ask_at = f"{asked} {text}".strip(), time.time()

            # --- ask, once you've stopped
            if asked and ask_at and time.time() >= ask_at and not speech.speaking:
                answer = _Answer(history[-40:], asked, s["voice"])
                asked, ask_at = "", None
                self.state = "thinking"

            if not answer and not speech.speaking and not asked and time.time() > give_up:
                break
        if answer:
            stop_playing()
            history += answer.cancel(self)
        self.voice = 0.0
        _chime(up=False)
        self._drain()

    def _heard(self, text: str, audio, answer, end_phrases, s, noise: bool) -> str:
        """What a stretch of your speech was: "end" (the end phrase), "wake" (the wake phrase alone: she stops and
        listens), "ignore" (nothing to answer: no voice in it, noises while she talks, or her own voice), or "words"."""
        said = tuple(_words(text))
        if said in end_phrases or (len(said) <= 3 and phrase_examples.matches("end", s["end_phrase"], audio)):
            self._note("you", text or s["end_phrase"])
            return "end"
        if s["wake_mode"] == "phrase":  # "Hello Octavia, ..." said again: the rest is the question
            rest = match(text, s["wake_phrase"])
            if rest is not None:
                return "wake" if not rest.strip(" .,!?") else "words"
        if noise or not text.strip(" .,!?"):
            return "ignore"
        if answer and turns.echo(text, answer.speaking_text()):
            self._echo = min(1.0, self._echo * 2)  # her voice is louder in this mic than thought
            return "ignore"
        if answer and turns.just_noises(text):
            return "ignore"
        return "words"

    def _learn_echo(self, mic: float, played: float, talking: bool) -> None:
        """How loud her voice is in the mic, for each bit of loudness played: followed while you're quiet."""
        if talking or played < 300:
            return
        ratio = mic / played
        if ratio < self._echo * 3:
            self._echo = 0.8 * self._echo + 0.2 * ratio


class _Speech:
    """Your voice in the microphone: frames in, loud or not. It starts once it has been loud for start_after
    seconds of the last 0.8 (speech has little gaps between sounds), and keeps the moment before that too, so your
    first word isn't cut."""

    def __init__(self):
        self.lead: deque = deque(maxlen=10)  # 0.8 s
        self.recent: deque = deque(maxlen=10)  # loud or not, the last 0.8 s
        self.reset()

    def reset(self) -> None:
        self.frames: list | None = None  # None: you aren't talking
        self.loud: list[bool] = []  # which of the frames were loud
        self.quiet = 0.0  # how long it's been quiet since you last spoke
        self.recent.clear()

    @property
    def speaking(self) -> bool:
        return self.frames is not None

    def feed(self, frame, loud: bool, start_after: float) -> None:
        step = FRAME / RATE
        if self.frames is None:
            self.lead.append(frame)
            self.recent.append(loud)
            if loud and sum(self.recent) * step >= start_after:
                self.frames, self.loud, self.quiet = list(self.lead), list(self.recent), 0.0
                self.lead.clear()
            return
        self.frames.append(frame)
        self.loud.append(loud)
        self.quiet = 0.0 if loud else self.quiet + step

    def seconds(self) -> float:
        return len(self.frames or []) * FRAME / RATE

    def audio(self):
        return np.concatenate(self.frames)


class _Answer:
    """Her answer to what you said: worked out in its own thread (her.turn: Octavia thinks, Talk speaks), so the
    microphone is heard meanwhile;
    its sentences are played one at a time (by the conversation)."""

    def __init__(self, history: list[dict], text: str, voice_id: str):
        self.text = text
        self.events: queue.Queue = queue.Queue()
        self.cancelled = threading.Event()
        self.waiting: list[dict] = []  # sentences ready to play: {text, data, rate}
        self.playing: dict | None = None  # the one playing: + {start, end}
        self.last: dict | None = None  # the one played or cut last (its sound can still be in the room)
        self.cut_at: dict | None = None  # the sentence you talked over, and how far it got
        self.said: list[str] = []
        self.did: list[str] = []
        self.kept: list[dict] = []  # the turn's messages, once it's done
        self.done = False
        threading.Thread(target=self._run, args=(history, text, voice_id), daemon=True).start()

    def _run(self, history, text, voice_id) -> None:
        try:
            for event in her.turn(history, text, voice_id, self.cancelled.is_set):
                self.events.put(event)
        except Exception as err:  # said on the page; the conversation goes on
            self.events.put({"error": f"Couldn't answer ({type(err).__name__})."})
        finally:
            self.events.put(None)

    def take(self, listener: "Listener") -> None:
        """What the thread has made since last time."""
        import base64

        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                return
            if event is None:
                self.done = True
            elif "say" in event:
                with wave.open(io.BytesIO(base64.b64decode(event["audio"]))) as w:
                    data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
                    self.waiting.append({"text": event["say"], "data": data, "rate": w.getframerate()})
            elif "did" in event:
                self.did.append(event["did"])
                listener._note("did", event["did"])
            elif "error" in event:
                listener.message = event["error"]
            elif "done" in event:
                self.kept = event["messages"]

    def start_sentence(self, sentence: dict) -> None:
        now = time.time()
        self.playing = {**sentence, "start": now, "end": now + len(sentence["data"]) / sentence["rate"]}

    def finish_sentence(self) -> None:
        self.said.append(self.playing["text"])
        self.last, self.playing = self.playing, None

    def cut(self) -> None:
        """You started talking: it stopped mid-sentence."""
        p = self.playing
        self.cut_at = {"sentence": p, "fraction": min(1.0, (time.time() - p["start"]) / max(p["end"] - p["start"], 0.01))}
        self.last, self.playing = p, None

    def resume(self) -> None:
        """It wasn't you after all: say that sentence again, from its start."""
        if self.cut_at:
            p = self.cut_at["sentence"]
            self.waiting.insert(0, {"text": p["text"], "data": p["data"], "rate": p["rate"]})
            self.cut_at = None

    def over(self) -> bool:
        """All said, and its sound gone from the room (till then, her voice in the mic is still told from yours)."""
        ringing = self.last and time.time() < self.last["end"] + 0.5
        return self.done and not self.waiting and not self.playing and not self.cut_at and not ringing

    def nothing_said(self) -> bool:
        return not self.said and not self.cut_at and not self.did

    def speaking_text(self) -> str:
        """What she was saying just now (to tell her own voice in the mic from yours)."""
        parts = [self.last, self.cut_at and self.cut_at["sentence"], self.playing]
        return " ".join(p["text"] for p in parts if p)

    def level_now(self) -> float:
        """How loud what she's playing is right now (or was, a moment ago: the room still rings), 0 if nothing."""
        p = self.playing or self.last
        if not p:
            return 0.0
        now = time.time()
        if now > p["end"] + 0.4 or (p is self.last and self.cut_at and now > p["start"] + 0.4 + self.cut_at["fraction"]
                                    * (p["end"] - p["start"])):
            return 0.0
        at = min(now - p["start"], len(p["data"]) / p["rate"])  # just after it ends: its last moment still rings
        lo, hi = int(max(0.0, at - 0.25) * p["rate"]), int(max(0.0, at + 0.05) * p["rate"])
        part = p["data"][lo:hi]
        return float(np.sqrt(np.mean(part.astype(np.float32) ** 2))) if len(part) else 0.0

    def cancel(self, listener: "Listener") -> list[dict]:
        """Stop it. The messages to keep: what you asked, and what she got to say (cut off: "…")."""
        self.cancelled.set()
        if self.done and not self.waiting and not self.playing and not self.cut_at:  # it had all been said
            if self.said:
                listener._note("hub", " ".join(self.said))
            return self.kept
        said = " ".join(self.said)
        if self.cut_at:
            words = self.cut_at["sentence"]["text"].split()
            said = f"{said} {' '.join(words[:int(len(words) * self.cut_at['fraction'])])}…".strip()
        if said:
            listener._note("hub", said)
        if self.did:
            said = f"(Done: {'; '.join(self.did)}) {said}".strip()
        self.cut_at = None
        return [{"role": "user", "content": self.text}, {"role": "assistant", "content": said}] if said else []


class WakeError(Exception):
    pass


class ModelWaker:
    """A wake word model (openWakeWord): wake_word in models_dir/openWakeWord."""

    def __init__(self):
        from openwakeword.model import Model

        s = settings.get()
        folder = settings.model_folder("openWakeWord")
        wake = folder / f"{s['wake_word']}.onnx"
        if not wake.is_file():
            raise WakeError(f"The wake word model isn't here ({wake.name} in SoundModels/openWakeWord).")
        self.model = Model(wakeword_models=[str(wake)], melspec_model_path=str(folder / "melspectrogram.onnx"),
                           embedding_model_path=str(folder / "embedding_model.onnx"), inference_framework="onnx")
        self.name = next(iter(self.model.models))

    def feed(self, frame, rms: float) -> str | None:
        return "" if self.model.predict(frame)[self.name] >= settings.get()["wake_threshold"] else None

    def reset(self) -> None:
        self.model.reset()


class PhraseWaker:
    """The wake phrase, checked by Whisper: short stretches of speech are written down and matched (loosely, so
    "Hello, Octavia." and "hello octavia" both count), then thrown away."""

    def __init__(self, listener: "Listener"):
        if not (ears.model_folder() / "config.json").is_file():
            raise WakeError("The wake phrase needs Whisper in the SoundModels folder.")
        self.listener = listener
        self.reset()

    def reset(self) -> None:
        self.frames, self.quiet = [], 0.0
        self.lead = deque(maxlen=5)

    def feed(self, frame, rms: float) -> str | None:
        """None until the phrase is heard; then what came after it in the same breath ("" if nothing)."""
        s = settings.get()
        loud = self.listener._speech_gate(s, "wake")
        if not self.frames:
            if rms > loud:
                self.frames = [*self.lead, frame]
            else:
                self.lead.append(frame)
            return None
        self.frames.append(frame)
        self.quiet = self.quiet + FRAME / RATE if rms < loud else 0.0
        seconds = len(self.frames) * FRAME / RATE
        if seconds > s["wake_longest_seconds"]:  # a long stretch of talk: not someone waking it
            self.reset()
            return None
        if self.quiet < s["wake_pause_seconds"]:
            return None
        audio = np.concatenate(self.frames)
        self.reset()
        if seconds - s["wake_pause_seconds"] < 0.35:  # a click or a cough
            return None
        self.listener._wake_checks += 1
        try:
            text = ears.transcribe(_wav(audio), "audio/wav")
        except ears.NotHeard:
            text = ""
        self.listener._yours = _loudness(audio)
        rest = match(text, s["wake_phrase"])
        if rest is not None:
            self.listener._wake_result = "whisper"
            return rest
        if len(_words(text)) <= 3 and phrase_examples.matches("wake", s["wake_phrase"], audio):
            self.listener._wake_result = "voice examples"
            return ""
        self.listener._wake_result = "no match"
        return None


def _words(text: str) -> list[str]:
    import re

    return re.findall(r"[a-z0-9']+", text.lower())


def match(text: str, phrase: str) -> str | None:
    """If text has the phrase (near enough: Whisper may spell a name a little differently), what comes after it."""
    from difflib import SequenceMatcher

    words, want = _words(text), _words(phrase)
    if not want:
        return None
    goal = " ".join(want)
    for i in range(len(words)):
        for n in (len(want) - 1, len(want), len(want) + 1):
            if n < 1 or i + n > len(words):
                continue
            if SequenceMatcher(None, " ".join(words[i:i + n]), goal).ratio() >= 0.8:
                rest = text.split()
                # what came after it, as it was written (Whisper's own words and punctuation)
                after = " ".join(rest[i + n:]) if len(rest) == len(words) else " ".join(words[i + n:])
                return after.strip(" ,.!?")
    return None


def _loudness(audio) -> float:
    """How loud the loudest moments of a stretch of speech are, leaving out the odd pop (RMS, like the gate's)."""
    frames = audio[:len(audio) // FRAME * FRAME].reshape(-1, FRAME).astype(np.float32)
    return float(np.percentile(np.sqrt(np.mean(frames ** 2, axis=1)), 90))


def _wav(samples: np.ndarray) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.astype("<i2").tobytes())
    return out.getvalue()


def _chime(up: bool) -> None:
    """Two soft notes: rising when it starts listening, falling when it stops."""
    import sounddevice as sd

    rate = 24000
    notes = (660, 880) if up else (880, 587)
    t = np.arange(int(rate * 0.09)) / rate
    fade = np.minimum(1, np.minimum(t, t[::-1]) * 60)
    tone = np.concatenate([0.18 * np.sin(2 * np.pi * f * t) * fade for f in notes]).astype(np.float32)
    sd.play(tone, rate, device=devices.pick("output")[0])
    sd.wait()


LISTENER = Listener()
