"""Finder AI's index, for a question's work folder: which files a task is about.

Finder AI (apps/finder) keeps an index of a folder in ~/Documents/Finder/<the folder's name>. For a work folder
that's a git worktree (~/Desktop/my-game-fix-login), the index is its main repo's (my-game): git says which
repo a worktree belongs to, and the files' paths are the same in both.

Two uses (jobs.py): before the model starts, Code AI asks the index about the question and puts the files that look
related in its instructions, so it starts out knowing where to look; and the finder_search tool, for later lookups.
With no index for the folder (or Finder AI not answering), both quietly do nothing.
"""

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HUB = os.environ.get("AIHUB_URL", "http://127.0.0.1:8000").rstrip("/")
ROOT = Path.home() / "Documents" / "Finder"
TOP = 10  # files put in front of the model before it starts (6 left the engine code out, 2026-11-28)

DEFINITION = {"type": "function", "function": {
    "name": "finder_search",
    "description": "Ask the project's index which files a task or question is about: the files that fit best, best "
                   "first, each with a short note of what it holds. Use it first when you need to find where "
                   "something is, then read the files it names.",
    "parameters": {"type": "object", "properties": {
        "question": {"type": "string", "description": "What you're looking for, in plain words"}},
        "required": ["question"]}}}


def _git(folder: str, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


# What went wrong with the index, by work folder, for the task to say (the user, 2026-12-02: a broken index must be
# told, not quietly never used). "" or none: it worked, or the folder has no index (that's normal: nothing to say).
_problems: dict[str, str] = {}


def problem_for(work_folder: str) -> str:
    return _problems.get(work_folder, "")


def project_for(work_folder: str) -> dict | None:
    """The Finder project indexing this work folder's repo: {name, output, top, inside}, or None."""
    if not work_folder:
        return None
    top = _git(work_folder, "rev-parse", "--show-toplevel") or work_folder
    common = _git(work_folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    main = Path(common).parent if common.endswith("/.git") else Path(top)   # (a worktree: its main repo)
    output = ROOT / main.name
    file = output / "finder.json"
    if not file.exists():
        return None   # (no index for this repo: nothing wrong)
    # (a hand-edited or half-saved file, 2026-12-02, failed two tasks before they began: now the task goes on
    # without the head start, and says so)
    try:
        marker = json.loads(file.read_text())
    except OSError as err:
        _problems[work_folder] = f"Finder's index file {file} can't be read ({err})."
        return None
    except ValueError as err:
        _problems[work_folder] = f"Finder's index file {file} isn't valid JSON ({err})."
        return None
    name = marker.get("name") if isinstance(marker, dict) else None
    if not name:
        _problems[work_folder] = (f"Finder's index file {file} should be one object with a \"name\", but it's "
                                  + ("one without a name." if isinstance(marker, dict) else f"a {type(marker).__name__}."))
        return None
    if not (output / "index.sqlite").exists():
        _problems[work_folder] = f"Finder's index for {name} has no index.sqlite in {output}: build it in Finder AI."
        return None
    _problems.pop(work_folder, None)
    inside = os.path.relpath(work_folder, top)
    return {"name": name, "output": str(output), "top": top, "inside": "" if inside == "." else inside}


def _start_finder() -> None:
    try:
        urllib.request.urlopen(urllib.request.Request(f"{HUB}/hub/api/apps/finder/start", b"", method="POST"),
                               timeout=10).read()
    except (urllib.error.URLError, OSError):
        return
    for _ in range(30):
        try:
            urllib.request.urlopen(f"{HUB}/finder/api/projects", timeout=3).read()
            return
        except (urllib.error.URLError, OSError):
            time.sleep(1)


def search(work_folder: str, question: str, limit: int = 8) -> list[dict] | None:
    """The index's best files for the question: [{path, lines, note}], paths relative to the work folder. None when
    there's no index (or it didn't answer)."""
    project = project_for(work_folder)
    if project is None or not (question or "").strip():
        return None
    url = (f"{HUB}/finder/api/projects/{urllib.parse.quote(project['name'])}/search?"
           f"limit={limit}&q={urllib.parse.quote(question[:2000])}")
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                found = json.load(response)
            break
        except urllib.error.HTTPError as err:
            if err.code != 503 or attempt == 2:
                _problems[work_folder] = f"Finder AI's search for {project['name']} failed ({err.code} {err.reason})."
                return None
            _start_finder()   # (the hub has Finder AI stopped)
        except (urllib.error.URLError, OSError, ValueError) as err:
            _problems[work_folder] = f"Finder AI didn't answer a search for {project['name']} ({err})."
            return None
    _problems.pop(work_folder, None)
    out = []
    for f in found.get("results", []) if isinstance(found, dict) else found:
        path = f["path"]
        if project["inside"]:   # (a work folder inside the repo: paths from there; files outside it left out)
            if not path.startswith(project["inside"] + "/"):
                continue
            path = path[len(project["inside"]) + 1:]
        if not os.path.exists(os.path.join(work_folder, path)):   # (deleted since it was indexed)
            continue
        note = re.sub(r"\s+", " ", (f.get("note") or "").split("Key words:")[0]).strip()
        out.append({"path": path, "lines": f.get("lines") or "", "note": note[:300]})
    return out


def as_text(found: list[dict]) -> str:
    return "\n".join(f"- {f['path']}" + (f" (lines {f['lines']})" if f["lines"] else "") + f": {f['note']}"
                     for f in found)


def head_start(work_folder: str, question: str) -> str:
    """For the model's instructions before it starts: the files that look related, or "" with no index."""
    found = search(work_folder, question, TOP)
    if not found:
        return ""
    return ("\n\nFiles that look related to this, from the project's index (a starting point, not the answer: read "
            "them to check, and use finder_search or search for anything else):\n" + as_text(found))


def tool(work_folder: str, arguments: str) -> tuple[str, str, bool]:
    """The finder_search tool: (result, summary for the page, ok)."""
    try:
        args = json.loads(arguments or "{}") if isinstance(arguments, str) else dict(arguments or {})
    except ValueError:
        args = {}
    question = str(args.get("question") or args.get("query") or args.get("pattern") or "").strip()
    if not question:
        return "Error: finder_search needs a question.", "no question", False
    found = search(work_folder, question)
    if found is None:
        return "Error: the project's index didn't answer: use search instead.", "index not answering", False
    if not found:
        return "Nothing in the index fits that.", "nothing fits", True
    return as_text(found), f"{len(found)} files", True
