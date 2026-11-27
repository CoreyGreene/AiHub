"""Searching a project's index: by meaning (vectors) and by words (keywords), merged, best file first.

Meaning finds a file whose note says the same thing in other words; words find exact names (BIG MAMA, StepGame)
that meaning can miss. The two rankings are merged by rank (reciprocal rank fusion), one row per file (its best
piece). Scores alone can't tell a weak match from no match, so `check` has Code AI's model read the top notes and
say which really fit the question.
"""

import json
import re
from pathlib import Path

import httpx
import numpy as np

from . import index, notes
from .embed import EmbedError, embedder

RRF_K = 60
STOP = set("""a an and are as at be but by can do does for from how i if in into is it its me my of on or so that the
their then there this to was what when where which who why will with you your about any some find file files""".split())

CHECK_PROMPT = """A person is looking for the files a question or task is about. Below are notes about some files,
numbered. Decide which of them really fit: the file would need to be read or changed for this question or task.

Answer with only a JSON list of the numbers that fit, best first, like [2, 1]. If none fit, answer []."""


class SearchError(Exception):
    pass


def keyword_query(question: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9_]{2,}", question) if w.lower() not in STOP]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words))


def search(output: Path, question: str, cfg: dict, limit: int = 10) -> dict:
    question = question.strip()
    if not question:
        raise SearchError("Type what you're looking for.")
    if not (output / "index.sqlite").exists():
        raise SearchError("This project isn't built yet. Press Build first.")
    db = index.connect(output)
    try:
        if index.model_changed(db, cfg.get("embed_model", "")):
            raise SearchError("The embedding model has changed since the last build. Press Build to remake the vectors.")
        rows = db.execute("SELECT id, path, lines, text, vector FROM notes").fetchall()
        if not rows:
            raise SearchError("The index is empty. Press Build first.")
        match = keyword_query(question)
        hits = (db.execute("SELECT rowid FROM words WHERE words MATCH ? ORDER BY bm25(words) LIMIT 200",
                           (match,)).fetchall() if match else [])
    finally:
        db.close()

    try:
        qvec = embedder.query(question, cfg)
    except EmbedError as err:
        raise SearchError(str(err))
    matrix = np.frombuffer(b"".join(r[4] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    scores = matrix @ qvec
    by_id = {r[0]: (r, float(s)) for r, s in zip(rows, scores)}

    files: dict[str, dict] = {}

    def entry(row, score):
        f = files.setdefault(row[1], {"path": row[1], "meaning": -1.0, "meaning_rank": None, "word_rank": None,
                                      "lines": "", "note": ""})
        if score > f["meaning"]:
            f.update(meaning=round(score, 3), lines=row[2], note=row[3])
        return f

    rank = 0
    for i in np.argsort(-scores):
        f = entry(*by_id[rows[i][0]])
        if f["meaning_rank"] is None:
            rank += 1
            f["meaning_rank"] = rank
    rank = 0
    for (rowid,) in hits:
        f = entry(*by_id[rowid])
        if f["word_rank"] is None:
            rank += 1
            f["word_rank"] = rank

    for f in files.values():
        f["score"] = sum(1 / (RRF_K + r) for r in (f["meaning_rank"], f["word_rank"]) if r)
    ranked = sorted(files.values(), key=lambda f: -f["score"])[:limit]
    for f in ranked:
        f["score"] = round(f["score"] * RRF_K / 2, 3)  # 1.0 = first by both meaning and words
        f["words"] = f.pop("word_rank") is not None
        f.pop("meaning_rank")
    return {"question": question, "results": ranked, "checked": False}


def check(found: dict, cfg: dict, top: int = 5) -> dict:
    """Have Code AI's model read the top notes and mark which fit (fits: true/false); none = no good match."""
    results = found["results"][:top]
    if not results:
        return found
    listing = "\n\n".join(f"{n}. {r['path']}" + (f" (lines {r['lines']})" if r["lines"] else "") + f"\n{r['note']}"
                          for n, r in enumerate(results, 1))
    messages = [{"role": "system", "content": CHECK_PROMPT},
                {"role": "user", "content": f"Question or task: {found['question']}\n\n{listing}"}]
    try:
        with httpx.Client(timeout=httpx.Timeout(10.0, read=300.0)) as client:
            answer = notes.chat(client, cfg, messages)
    except notes.BuildError as err:
        raise SearchError(str(err))
    picked = re.search(r"\[[\d,\s]*\]", answer)
    if not picked:
        raise SearchError(f"Code AI's answer wasn't a list of numbers: {answer[:200]}")
    order = [n for n in json.loads(picked.group(0)) if 1 <= n <= len(results)]
    for n, r in enumerate(results, 1):
        r["fits"] = n in order
    # the ones that fit first, in the model's order; the rest after, as they were
    found["results"] = ([results[n - 1] for n in dict.fromkeys(order)]
                        + [r for r in found["results"] if not r.get("fits")])
    found["checked"] = True
    return found
