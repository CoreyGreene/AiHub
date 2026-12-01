"""Does Always listening ignore noise, and keep short words? Runs its real conversation loop on made-up sound and the
Mac's own `say` voices, with a pretend clock, Whisper and Octavia: no mic, no speakers, no models, nothing loaded.

    apps/talk/.venv/bin/python apps/talk/checks/noise_check.py      (from AI Hub's folder)

The pretend Whisper is as bad as the real one: for anything that isn't a word it writes "you" (or "Thank you.").
"""

import base64
import subprocess
import sys
import tempfile
import types
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
played = []
sys.modules["sounddevice"] = types.SimpleNamespace(
    play=lambda *a, **k: played.append(1), stop=lambda: None, wait=lambda: None, query_devices=lambda: [])

from server import listener as L  # noqa: E402
from server import phrase_examples, settings, turns  # noqa: E402

RATE, FRAME = L.RATE, L.FRAME
S = {**settings.raw(), "wake_phrase": "Hello Octavia", "end_phrase": "Goodbye Octavia", "name": "Octavia",
     "end_phrase_aliases": ["Bye Octavia"], "mic": "", "speakers": "", "wake_mode": "phrase"}
settings.get = lambda: S
phrase_examples.ready = lambda kind, phrase: True  # trained, as here: the gate is at its lowest (150)
phrase_examples.matches = lambda *a: False
rng = np.random.default_rng(7)


# ---------- sounds ----------

def band(seconds, low, high):
    """A puff of noise between two pitches, swelling and dying away."""
    n = int(RATE * seconds)
    x = np.fft.rfft(rng.normal(size=n))
    f = np.fft.rfftfreq(n, 1 / RATE)
    x[(f < low) | (f > high)] = 0
    return np.fft.irfft(x, n) * np.hanning(n)


def click(seconds):
    n = int(RATE * seconds)
    return np.pad(rng.normal(size=n) * np.exp(-np.arange(n) / (n / 4)), (0, FRAME))


def thump():
    t = np.arange(int(RATE * 0.15)) / RATE
    return np.sin(2 * np.pi * 90 * t) * np.exp(-t * 25)


def say(voice, text):
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run(["say", "-v", voice, "-o", f.name, "--data-format=LEI16@16000", text], check=True)
        with wave.open(f.name) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
    loud = np.flatnonzero(abs(x) > 300)
    return x[loud[0]:loud[-1] + 1]


def at_level(x, level):
    """Its loudest 80 ms as loud as level (the mic's 16-bit loudness)."""
    pieces = [x[i:i + FRAME] for i in range(0, max(1, len(x) - FRAME + 1), 160)]
    return x * level / max(np.sqrt(np.mean(p ** 2)) for p in pieces)


NOISES = {"silence": lambda: np.zeros(4000), "mouse click": lambda: click(0.008), "key": lambda: click(0.04),
          "breath": lambda: band(0.5, 200, 3000), "long breath": lambda: band(1.5, 200, 3000),
          "sniff": lambda: band(0.4, 800, 6000), "knock": thump, "mic pop": lambda: band(0.2, 20, 120)}


# ---------- a pretend clock, Whisper and Octavia ----------

class Clock:
    now = 1000.0

    def time(self):
        return Clock.now


class Answer(L._Answer):
    """She answers 3 seconds after being asked, with one 1.5 s sentence."""
    made = []

    def _run(self, *a):
        self.at = Clock.now + 3
        Answer.made.append(self)

    def take(self, listener):
        if Clock.now >= getattr(self, "at", 1e18):
            self.at = 1e18
            out = L._wav(np.zeros(int(RATE * 1.5), dtype="<i2"))
            for e in ({"say": "Here you go.", "audio": base64.b64encode(out)}, {"done": 1, "messages": []}, None):
                self.events.put(e)
        super().take(listener)

    def cancel(self, listener):
        self.cancelled.set()
        return super().cancel(listener)


L.time, L._Answer, L._chime = Clock(), Answer, lambda up: None


class Ears:
    NotHeard = type("NotHeard", (Exception,), {})

    @staticmethod
    def transcribe(data, kind):
        audio = np.frombuffer(data[44:], "<i2")
        loud = [np.sqrt(np.mean(audio[i:i + FRAME].astype(float) ** 2)) for i in range(0, len(audio), FRAME)]
        return Ears.now if max(loud) > 2500 else Ears.noise  # the real words here are all said at 4000


L.ears = Ears


def talk(sounds, first="", yours=4000.0, noise="you"):
    """Run the conversation on sounds ([(second it starts, samples, the words in it)]). What was noted, and when it
    ended."""
    Answer.made.clear()
    start = Clock.now
    track = rng.normal(size=RATE * 60) * 25
    marks = []
    for at, x, words in sounds:
        track[int(at * RATE):int(at * RATE) + len(x)] += x
        marks.append((at, words))
    track = np.clip(track, -32000, 32000).astype("<i2")
    ear = L.Listener()
    ear._floor, ear._yours = 30.0, yours
    ears_at = [0]
    Ears.noise = noise

    def get(timeout=0.5):
        i = ears_at[0]
        ears_at[0] += FRAME
        Clock.now += FRAME / RATE
        if i + FRAME > len(track):
            ear._stop.set()
            return None
        heard = [w for at, w in marks if w and at * RATE <= i]
        Ears.now = heard[-1] if heard else noise
        return track[i:i + FRAME]

    ear._get = get
    ear._conversation(None, first)
    return [(n["who"], n["text"]) for n in ear.log], Clock.now - start


failed = 0


def check(name, ok, about=""):
    global failed
    failed += not ok
    if not ok or "-v" in sys.argv:
        print("ok  " if ok else "FAIL", name, about)


# 1. By the sound alone: noise has no voice in it, short words do (every level, starting anywhere in a frame)
def voice_in(x, shift):
    track = rng.normal(size=int(RATE * 1.8) + len(x)) * 25
    track[int(RATE * 0.8) + shift:][:len(x)] += x
    track = track[:len(track) // FRAME * FRAME]
    loud = [np.sqrt(np.mean(f ** 2)) > 150 for f in track.reshape(-1, FRAME)]
    return turns.has_voice(track, loud, RATE, FRAME)


WORDS = ["yes", "no", "stop", "you", "okay", "goodbye"]
have = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout
VOICES = [v for v in ("Daniel", "Moira", "Karen", "Samantha", "Aman", "Tessa") if f"{v} " in have]
n = 0
for level in (400, 1000, 4000):
    for shift in (0, 300, 600, 900):
        for name, make in NOISES.items():
            x = make()
            n += 1
            check(f"{name} at {level} has no voice", not voice_in(at_level(x, level) if x.any() else x, shift))
for level in (600, 1500, 4000):
    for v in VOICES:
        for w in WORDS:
            n += 1
            check(f"{v} saying {w} at {level} has a voice", voice_in(at_level(say(v, w), level), 450))
print(f"sounds: {n} tried, voices used: {', '.join(VOICES) or 'none'}")

# 2. Through the real conversation loop
word = {w: at_level(say(VOICES[0], w), 4000) for w in (*WORDS, "goodbye octavia", "hello octavia")}
kids = at_level(say(VOICES[-1], "no it is mine give it back I had it first you always do that"), 500)
HER = ("hub", "Here you go.")

quiet_end = talk([])[1]
for name, make in NOISES.items():
    x = make()
    x = at_level(x, 1500) if x.any() else x
    for noise in ("you", "You", "Thank you.", "OU"):
        log, ended = talk([(2, x, "")], noise=noise)
        check(f"{name} heard as {noise!r}: not you", log == [], log)
        check(f"{name} heard as {noise!r}: the wait isn't restarted", ended < quiet_end + 2.5, ended)
    log, _ = talk([(1.6, x, "")], first="play basketball")
    check(f"{name} as she thinks: not merged, her answer stays",
          log == [("you", "play basketball"), HER] and [a.text for a in Answer.made] == ["play basketball"], log)
    log, _ = talk([(5.2, x, "")], first="play basketball")
    check(f"{name} as she talks: she goes on", log == [("you", "play basketball"), HER], log)

_, plain = talk([], first="play basketball")
for when in (0.3, 2, 8):
    log, ended = talk([(when, kids, "")], first="play basketball")
    check(f"kids across the room at {when} s: ignored", log == [("you", "play basketball"), HER], log)
    check(f"kids across the room at {when} s: nothing held up", abs(ended - plain) < 0.3, (ended, plain))

for w in ("yes", "no", "stop", "you", "okay"):
    log, _ = talk([(1, word[w], w.capitalize() + ".")])
    check(f"{w!r} from you is kept", ("you", w.capitalize() + ".") in log and HER in log, log)
    log, _ = talk([(1, word[w], w.capitalize() + "."), (1, kids, "")])
    check(f"{w!r} from you over the kids is kept", ("you", w.capitalize() + ".") in log, log)
log, ended = talk([(1, word["goodbye octavia"], "Goodbye, Octavia.")])
check("the goodbye phrase ends it", log == [("you", "Goodbye, Octavia.")] and ended < 4, (log, ended))
log, _ = talk([(2, word["hello octavia"], "Hello Octavia")], first="play basketball")
check("the wake phrase alone stops her", HER not in log, log)

print("All good." if not failed else f"{failed} failed.")
sys.exit(bool(failed))
