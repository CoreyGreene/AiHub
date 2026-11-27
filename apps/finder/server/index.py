"""The index: <output>/index.sqlite, one row per note (or per piece of a long file's note) with its vector.

A file's rows are remade only when its note's hash changes; if the embedding model changes, every vector is
remade (the notes stay). Built from the notes folder, so the index always matches what the notes say.
"""

import re
import sqlite3
from pathlib import Path

import numpy as np

from .embed import embedder
from .notes import HASH_LINE, note_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL,      -- the file, relative to the indexed folder
  lines TEXT NOT NULL,     -- "" for a whole file, else "a–b"
  hash TEXT NOT NULL,      -- the file's sha256 when its note was made
  text TEXT NOT NULL,      -- the note (this piece of it)
  vector BLOB NOT NULL     -- float32, length 1
);
CREATE INDEX IF NOT EXISTS notes_path ON notes (path);
-- keyword search over the same rows (rowid = notes.id); the path's words count too
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5 (path, text, tokenize = "unicode61 tokenchars '_'");
"""

SECTION = re.compile(r"^## Lines (\d+)–(\d+)\s*$", re.M)


def connect(output: Path) -> sqlite3.Connection:
    db = sqlite3.connect(output / "index.sqlite")
    db.executescript(SCHEMA)
    if db.execute("SELECT count(*) FROM words").fetchone()[0] != db.execute("SELECT count(*) FROM notes").fetchone()[0]:
        _refill_words(db)  # an index from before keyword search, or out of step
    return db


def _path_words(path: str) -> str:
    """game/flight/PlanetSpin.cpp -> "game flight PlanetSpin cpp Planet Spin", so names in paths can be found."""
    parts = re.split(r"[/\\._\-\s]+", path)
    split = [w for p in parts for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", p)]
    return " ".join(parts + split)


def _refill_words(db: sqlite3.Connection) -> None:
    db.execute("DELETE FROM words")
    db.executemany("INSERT INTO words (rowid, path, text) VALUES (?, ?, ?)",
                   [(i, _path_words(p), t) for i, p, t in db.execute("SELECT id, path, text FROM notes")])
    db.commit()


def read_note(output: Path, rel: str) -> tuple[str, list[tuple[str, str]]] | None:
    """(hash, [(lines, text), ...]) from a note file, or None if it has none."""
    path = note_path(output, rel)
    if not path.exists():
        return None
    raw = path.read_text(errors="replace")
    found = HASH_LINE.search(raw[:500])
    if not found:
        return None
    body = raw[raw.index("-->", found.start()) + 3:].strip()
    marks = list(SECTION.finditer(body))
    if not marks:
        return found.group(1), [("", body)]
    parts = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        parts.append((f"{m.group(1)}–{m.group(2)}", body[m.end():end].strip()))
    return found.group(1), parts


def model_changed(db: sqlite3.Connection, model: str) -> bool:
    row = db.execute("SELECT value FROM meta WHERE key = 'embed_model'").fetchone()
    return row is None or row[0] != model


def update(output: Path, rels: list[str], cfg: dict, progress=None, stop=None) -> int:
    """Make vectors for the notes of these files where they're missing or out of date. Returns how many files."""
    db = connect(output)
    try:
        model = cfg.get("embed_model", "")
        if model_changed(db, model):
            db.execute("DELETE FROM notes")
            db.execute("DELETE FROM words")
            db.execute("INSERT OR REPLACE INTO meta VALUES ('embed_model', ?)", (model,))
            db.commit()
        have = {p: h for p, h in db.execute("SELECT path, hash FROM notes GROUP BY path")}
        todo = []
        for rel in rels:
            note = read_note(output, rel)
            if note and have.get(rel) != note[0]:
                todo.append((rel, note))
        for i, (rel, (digest, parts)) in enumerate(todo):
            if stop is not None and stop.is_set():
                break
            if progress:
                progress(i, len(todo), rel)
            vecs = embedder.vectors([f"File: {rel}\n{text}" for _, text in parts], cfg)
            db.execute("DELETE FROM words WHERE rowid IN (SELECT id FROM notes WHERE path = ?)", (rel,))
            db.execute("DELETE FROM notes WHERE path = ?", (rel,))
            for (lines, text), vec in zip(parts, vecs):
                cur = db.execute("INSERT INTO notes (path, lines, hash, text, vector) VALUES (?, ?, ?, ?, ?)",
                                 (rel, lines, digest, text, vec.tobytes()))
                db.execute("INSERT INTO words (rowid, path, text) VALUES (?, ?, ?)",
                           (cur.lastrowid, _path_words(rel), text))
            db.commit()
        if progress:
            progress(len(todo), len(todo), "")
        return len(todo)
    finally:
        db.close()


def remove(output: Path, rels: list[str]) -> None:
    """Drop these files' rows (their files are gone)."""
    if not (output / "index.sqlite").exists():
        return
    db = connect(output)
    try:
        for rel in rels:
            db.execute("DELETE FROM words WHERE rowid IN (SELECT id FROM notes WHERE path = ?)", (rel,))
            db.execute("DELETE FROM notes WHERE path = ?", (rel,))
        db.commit()
    finally:
        db.close()


def nearest(output: Path, vector: np.ndarray, limit: int = 10) -> list[dict]:
    """The notes closest in meaning to a vector, best first (score 1 = the same meaning)."""
    db = connect(output)
    try:
        rows = db.execute("SELECT path, lines, text, vector FROM notes").fetchall()
    finally:
        db.close()
    if not rows:
        return []
    matrix = np.frombuffer(b"".join(r[3] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    scores = matrix @ vector
    best = np.argsort(-scores)[:limit]
    return [{"path": rows[i][0], "lines": rows[i][1], "score": round(float(scores[i]), 4), "note": rows[i][2]}
            for i in best]
