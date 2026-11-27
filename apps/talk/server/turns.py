"""Whose turn is it: checks on what you said, by its words. Used by Always listening (listener.py) and the Talk page
(through /api/transcribe).

  unfinished()  it sounds cut off ("...and", "...the", "um", a trailing comma): wait a little longer for the rest
  just_noises() nothing to answer while she's talking: "mm-hmm", "yeah", "okay" (she carries on)
  echo()        the mic heard her own voice from the speakers, not you
"""

import re
from difflib import SequenceMatcher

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
