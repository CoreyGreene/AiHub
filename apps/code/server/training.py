"""Keep: a conversation moved out of History into the training folder (training_dir, on this machine), made ready to
train a model on later. Delete stays as it was: for good.

What one Keep writes, in its own folder (training_dir/<date>-<title>-<model>/):
  sample.json        one training example, in the chat form mlx_lm's LoRA training reads ({"messages": [...]}): the
                     task with the files it changed as they were before, then the answer: the change as a diff and
                     the model's own note. (History keeps only a short summary of each step it took, not every
                     file it read, so the steps themselves can't be replayed as an example.)
  change.diff        its change, from its worktree (or work folder), against the last commit
  conversation.json  the whole History record, untouched (thinking, steps, settings, final check)
  about.json         what it was: model, when, the user's note, the final check, the files, speed
and the same example is added as a line to training_dir/samples.jsonl, every kept one together (to split into
train.jsonl and valid.jsonl when it's time to train), unless the user's note starts "wrong": that one's folder is kept
to look at, but it isn't something to train on. Then it's taken out of History.
"""

import json
import re
import subprocess
import time
from pathlib import Path

from . import history, settings

SYSTEM = ("You are a coding assistant working in a software project. You're given a task and the files it needs, as "
          "they are now. Make the change the task asks for, and only that: answer with the change as a unified diff, "
          "then a short note saying what you changed and why.")
MOST_BEFORE = 400_000   # characters of the files as they were, at most, in one example (past it: the diff alone)


class KeepError(Exception):
    pass


def _folder() -> Path:
    """training_dir, when it's set and the drive it's on is there (never made on the Mac's own disk by mistake)."""
    where = str(settings.get().get("training_dir") or "").strip()
    if not where:
        raise KeepError("No training folder is set (training_dir in settings.local.json).")
    path = Path(where).expanduser()
    if not path.parent.is_dir():
        raise KeepError(f"Can't reach {path.parent}. Is the drive plugged in?")
    path.mkdir(exist_ok=True)
    return path


def _git(top: str, *args: str) -> str:
    p = subprocess.run(["git", "-C", top, *args], capture_output=True, text=True, errors="replace", timeout=120)
    return p.stdout if p.returncode == 0 else ""


def _change(work: str) -> tuple[str, dict]:
    """The work folder's repo's change against its last commit: (a diff of every changed, new or deleted file,
    {path: the file as it was before, "" for a new one})."""
    top = _git(work, "rev-parse", "--show-toplevel").strip()
    if not top:
        return "", {}
    parts = _git(top, "status", "--porcelain", "-z", "--untracked-files=all").split("\0")
    diff, before, i = _git(top, "diff", "HEAD", "--no-color"), {}, 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        name = entry[3:]
        if entry[0] in "RC" or entry[1] in "RC":
            i += 1
        if entry[:2] == "??":   # (a new file: git diff HEAD leaves it out)
            p = subprocess.run(["git", "-C", top, "diff", "--no-index", "--no-color", "/dev/null", name],
                               capture_output=True, text=True, errors="replace", timeout=120)
            diff += p.stdout
            before[name] = ""
        else:
            before[name] = _git(top, "show", f"HEAD:{name}")
    return diff, before


def _answer(conv: dict) -> dict:
    return next((m for m in reversed(conv["messages"]) if m["role"] == "assistant"), {})


def _note(text: str) -> str:
    """The model's own closing note: its answer without Code AI's final check and the notes after it."""
    return re.split(r"\n---\n\*\*(?:Final check|On hold)|\n> ⚠", text or "")[0].strip()


def keep(conv_id: str, note: str = "") -> dict:
    conv = history.get(conv_id)
    if conv is None:
        raise KeepError("That conversation is gone.")
    asked = next((m for m in conv["messages"] if m["role"] == "user"), {})
    answer = _answer(conv)
    if not answer:
        raise KeepError("It has no answer yet, so there's nothing to keep.")
    tree = (asked.get("settings") or {}).get("worktree") or {}
    work = tree.get("path") or asked.get("folder") or ""
    diff, before = _change(work) if work and Path(work).is_dir() else ("", {})
    base = _folder()
    title = re.sub(r"[^a-z0-9]+", "-", conv["title"].lower()).strip("-")[:48] or "conversation"
    name = f"{time.strftime('%Y-%m-%d-%H%M', time.localtime(conv['created']))}-{title}-{conv['model']}"
    out = base / name
    n = 2
    while out.exists():
        out, n = base / f"{name}-{n}", n + 1
    out.mkdir()

    files = "".join(f"\n### {path}\n" + (f"```\n{text}```\n" if text else "(a new file)\n") for path, text in before.items())
    if len(files) > MOST_BEFORE:
        files = "\n(The files are too big to include: " + ", ".join(before) + ")\n"
    user = asked.get("content", "") + ("\n\nThe files, as they are now:\n" + files if before else "")
    said = _note(answer.get("content", ""))
    reply = (f"```diff\n{diff}```\n\n" if diff else "") + said
    sample = {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user},
                           {"role": "assistant", "content": reply}]}
    about = {
        "title": conv["title"], "model": conv["model"], "model_name": answer.get("model_name", conv["model"]),
        "asked": time.strftime("%Y-%m-%d %H:%M", time.localtime(conv["created"])),
        "kept": time.strftime("%Y-%m-%d %H:%M"), "note": note.strip(),
        "status": answer.get("status"), "final_check": answer.get("final_check"),
        "task": (conv.get("task") or {}).get("result"), "worktree": tree or None, "work_folder": work,
        "files": list(before), "change_found": bool(diff), "seconds": answer.get("seconds"),
        "tokens": answer.get("tokens"), "per_second": answer.get("per_second"),
        "settings": asked.get("settings"), "in_samples": not re.match(r"\W*wrong\b", note, re.I),
    }
    (out / "sample.json").write_text(json.dumps(sample, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "change.diff").write_text(diff, encoding="utf-8")
    (out / "conversation.json").write_text(json.dumps(conv, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "about.json").write_text(json.dumps(about, indent=1, ensure_ascii=False), encoding="utf-8")
    good = not re.match(r"\W*wrong\b", note, re.I)
    if good:
        with open(base / "samples.jsonl", "a", encoding="utf-8") as all_kept:
            all_kept.write(json.dumps(sample, ensure_ascii=False) + "\n")
    history.delete(conv_id)   # (only once everything's written)
    return {"kept": True, "folder": str(out), "change_found": bool(diff), "files": list(before), "to_train": good}
