"""Whose turn is it: checks on what you said, by its words. Used by Always listening (listener.py) and the Talk page
(through /api/transcribe).

  unfinished()  it sounds cut off ("...and", "...the", "um", a trailing comma): wait a little longer for the rest
  just_noises() nothing to answer while she's talking: "mm-hmm", "yeah", "okay" (she carries on)
  echo()        the mic heard her own voice from the speakers, not you
  has_voice()   by its sound, not its words: is there a voice in it at all? (Whisper always writes something, even
                for a click, a breath or silence: "you", "Thank you.")
"""

import re
from difflib import SequenceMatcher

import numpy as np

# words a sentence doesn't end on
TRAILING = {
    "and", "or", "but", "so", "because", "cause", "if", "then", "than", "that", "which", "who", "when", "where",
    "while", "until", "unless", "although", "though", "since", "like", "with", "without", "about", "for", "from",
    "into", "onto", "of", "to", "in", "on", "at", "by", "as", "the", "a", "an", "my", "your", "our", "their", "his",
    "her", "its", "this", "these", "those", "some", "any", "is", "are", "was", "were", "be", "i", "we", "you",
    "um", "uh", "er", "erm", "hmm", "maybe", "also", "plus", "can", "could", "would", "should", "will", "please",
}
NOISES = {"mm", "mmm", "hmm", "mhm", "uh", "um", "huh", "ah", "oh", "yeah", "yep", "yup", "yes", "ok", "okay",
          "right", "sure", "cool", "nice", "uh-huh", "mm-hmm", "uhhuh", "mmhmm", "got", "it", "i", "see"}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9'-]+", text.lower())


def unfinished(text: str) -> bool:
    text = text.strip()
    if not text:
        return False
    if re.search(r"(,|\.\.\.|…|-|—)$", text):
        return True
    said = words(text)
    return bool(said) and said[-1] in TRAILING


def just_noises(text: str) -> bool:
    said = words(text)
    return not said or (len(said) <= 3 and all(w in NOISES for w in said))


def echo(text: str, spoken: str) -> bool:
    """Is what the mic heard mostly what she was saying?"""
    heard, hers = " ".join(words(text)), " ".join(words(spoken))
    if not heard or not hers:
        return False
    if heard in hers:
        return True
    match = SequenceMatcher(None, heard, hers).find_longest_match(0, len(heard), 0, len(hers))
    return match.size >= 0.6 * len(heard)


def has_voice(audio, loud: list[bool], rate: int, frame: int) -> bool:
    """Is there a voice in the loud parts (loud: one per frame)? A voice hums: its sound repeats itself 60 to 400
    times a second, for a moment at least, in any word said out loud. Clicks, knocks and breaths don't."""
    x = np.asarray(audio, dtype=np.float32)
    pitch = np.fft.rfftfreq(len(x), 1 / rate)
    softly = pitch ** 8 / (pitch ** 8 + 170 ** 8)  # take out the rumble of a bump (gently: a sharp edge rings)
    clear = np.fft.irfft(np.fft.rfft(x) * softly, len(x))
    level = [np.sqrt(np.mean(x[i:i + frame] ** 2)) for i in range(0, len(x), frame)]
    size, shortest, longest = rate // 25, rate // 400, rate // 60  # 40 ms at a time
    lags = np.arange(longest)
    for at in range(0, len(x) - size + 1, rate // 100):
        middle = (at + size // 2) // frame
        if middle >= len(loud) or not loud[middle]:
            continue
        piece = clear[at:at + size]
        piece = piece - piece.mean()
        if np.std(piece) <= 0.4 * level[middle]:  # not the part that was loud
            continue
        # how alike it is to itself, a little later (1 = the same)
        alike = np.fft.irfft(abs(np.fft.rfft(piece, 4 * size)) ** 2)[:longest]
        power = np.concatenate([[0], np.cumsum(piece ** 2)])
        alike = alike / np.sqrt(np.maximum(power[size - lags] * (power[size] - power[lags]), 1e-9))
        down = np.flatnonzero(alike < 0)
        if not len(down) or down[0] >= longest:
            continue
        hum = alike[max(shortest, down[0]):].max()
        higher = alike[down[0]:shortest].max(initial=0)  # repeats faster than a voice: a beep (the chime)
        if hum >= 0.6 and higher <= 0.95 * hum:
            return True
    return False
