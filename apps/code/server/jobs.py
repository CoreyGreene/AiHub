"""The question queue. Answering takes a while, so asking only adds a job and returns at once; the page (or Claude,
over MCP later) then asks for its progress, and sees the answer grow as it's written.

One worker answers one question at a time (one model in memory); the rest wait in order. A job can be stopped: a
waiting one is dropped, the one being answered stops where it is, and what it wrote so far is kept.

A bulk item (bulk.py) is a job too, with no conversation: it brings its own fresh messages (so nothing from the item
before it), the one folder its tools may see, and on_done, called with its result instead of saving it in History.
"""

import collections
import difflib
import itertools
import json
import os
import queue as queue_module
import re
import threading
import time
import traceback
import uuid

from . import checks, finder, history, models, settings, tools, worktrees
from . import notes as notebook   # (read_notes: "notes" is a local name in places here)

KEEP = 50  # finished jobs remembered for the page to collect

_jobs: dict[str, dict] = {}
_queue: queue_module.Queue = queue_module.Queue()
_lock = threading.Lock()
_worker = None

ACTIVE = ("waiting", "loading", "thinking", "looking", "answering", "checking")


class QueueFull(Exception):
    pass


HIDDEN = ("stop", "changes", "messages", "on_done", "folders", "work_folder")  # kept off the page


def submit(conv_id: str | None, model_id: str, prompt: str, source: str = "you", thinking_level: str = "",
           can_edit: bool = False, bulk: dict | None = None, work_folder: str = "", can_run: bool = False,
           editor_path: str = "", limit_minutes: float = 0, plan_first: bool = False, build_check: bool = True,
           plan_minutes: float = 0, research_model: str = "", one_conversation: bool = False,
           research_thinking: str = "", resume: dict | None = None) -> str:
    """Queue a question in a conversation (the question is already saved in it). bulk: a bulk item's
    {run, index, messages, folders, on_done} instead of a conversation. work_folder: the conversation's one
    folder (Ask → Work folder): its tools see only that folder, like a bulk job's."""
    global _worker
    job_id = uuid.uuid4().hex
    with _lock:
        active = sum(1 for j in _jobs.values() if j["status"] in ACTIVE)
        most = settings.get()["max_queue"]
        if active >= most:
            raise QueueFull(f"The queue is full ({most} questions). Try again when some are answered.")
        _jobs[job_id] = {
            "status": "waiting", "conversation": conv_id, "model": model_id, "prompt": prompt, "source": source,
            "editor_path": editor_path,
            "thinking_level": thinking_level, "can_edit": can_edit, "changes": tools.Changes() if can_edit else None,
            "steps": [], "thinking": "", "answer": "", "tokens": 0, "seconds": 0, "per_second": 0, "message": "",
            "stop": threading.Event(), "queued": time.time(),
            "run": None, "index": None, "messages": None, "folders": None, "on_done": None, "max_steps": 0,
            "limit": limit_minutes or RESCUE_MINUTES,   # minutes before the rule below steps in
            "plan_first": bool(plan_first),
            "plan_limit": plan_minutes or 0,
            # Split research and work (Advanced): the research model writes the stories, the working model (model)
            # does them in order; one_conversation: one conversation through all of them (else each its own)
            "research_model": research_model or "", "work_model": model_id, "one_conversation": bool(one_conversation),
            "research_thinking": research_thinking or "",
            # Picked up (Task queue → Pick up): earlier research's stories, from a story on; no new research
            "resume": resume or None,   # its own thinking level ("" = the working model's)   # Planning time (Advanced): minutes to write the plan (0: the time limit)
            "build_check": bool(build_check),   # Build and test to check its work (Advanced): off, it doesn't build   # Plan first (Advanced): the plan and its steps from the start
            "began": None, "phase_began": None, "paused": "",   # paused: the command it's running (not counted)   # when it started answering, and its current part (try, plan, step)
            "plan": None,   # the 20-minute rule's plan, once it has one: {phase, steps: [{text, state}]}
            "loop_checks": [],   # the loop check's second opinions, each with its reason (saved with the answer)
        }
        _jobs[job_id].update(bulk or {})
        if work_folder:
            # commands only with a work folder: the sandbox fences them to that one folder
            _jobs[job_id].update(folders=[work_folder], work_folder=work_folder, can_run=can_run)
        if _worker is None:
            _worker = threading.Thread(target=_work, daemon=True)
            _worker.start()
    _queue.put(job_id)
    return job_id


def status(job_id: str) -> dict | None:
    """What the page sees: status, the thinking and answer so far, speed, and how many are ahead of it."""
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        out = {k: v for k, v in job.items() if k not in HIDDEN}
        out["changes"] = job["changes"].summary() if job["changes"] else []
        out["stopping"] = job["stop"].is_set()
        out["steps"] = list(job["steps"])
        if job["plan"]:
            out["plan"] = {**job["plan"], "steps": [dict(x) for x in job["plan"]["steps"]]}
        now = time.time()   # (worked out here, so a phone with its clock a little off still shows the right time)
        out["elapsed"] = round(now - job["began"], 1) if job["began"] else 0
        stopped = job.get("paused_at") if job["paused"] else None   # (paused: its clock stands still)
        out["phase_elapsed"] = round((stopped or now) - job["phase_began"], 1) if job["phase_began"] else 0
        out.pop("paused_at", None)
        if job["status"] == "waiting":
            out["ahead"] = sum(1 for k, j in _jobs.items() if j["status"] in ACTIVE and j["queued"] < job["queued"])
        return out


def for_conversation(conv_id: str) -> str | None:
    """The job still working on this conversation, if any (so reopening it shows the answer being written)."""
    with _lock:
        return next((k for k, j in _jobs.items() if j["conversation"] == conv_id and j["status"] in ACTIVE), None)


def queue() -> dict:
    with _lock:
        working = sum(1 for j in _jobs.values() if j["status"] in ACTIVE[1:])
        waiting = sum(1 for j in _jobs.values() if j["status"] == "waiting")
    return {"working": working, "waiting": waiting}


def save_editor(path: str, text: str, revision: str) -> dict:
    # Hold the queue lock through the save so a question can't start in between.
    with _lock:
        if any(j["status"] in ACTIVE for j in _jobs.values()):
            raise tools.EditorConflict("Code AI is still working. Wait for it to finish before saving.")
        return tools.save_editor(path, text, revision)


def listing() -> list[dict]:
    """Every question being answered or waiting, in order."""
    with _lock:
        now = time.time()
        return [
            {"id": k, "status": j["status"], "model": j["model"], "prompt": j["prompt"], "source": j["source"],
             "can_edit": j["can_edit"], "run": j["run"], "index": j["index"],
             "conversation": j["conversation"], "stopping": j["stop"].is_set(), "limit": j["limit"],
             "plan_limit": j.get("plan_limit") or 0,
             "elapsed": round(now - j["began"], 1) if j["began"] else 0,
             "phase_elapsed": round(((j.get("paused_at") if j["paused"] else None) or now) - j["phase_began"], 1)
             if j["phase_began"] else 0, "paused": j["paused"],
             "plan": {"phase": j["plan"]["phase"], "count": len(j["plan"]["steps"]),
                      "step": next((n for n, x in enumerate(j["plan"]["steps"], 1) if x["state"] == "working"), 0)}
             if j["plan"] else None}
            for k, j in sorted(_jobs.items(), key=lambda kj: kj[1]["queued"]) if j["status"] in ACTIVE
        ]


def remove(job_id: str) -> bool:
    """Stop a question. False if it isn't waiting or being answered."""
    with _lock:
        job = _jobs.get(job_id)
        if job is None or job["status"] not in ACTIVE:
            return False
        job["stop"].set()
        if job["status"] == "waiting":
            job.update(status="stopped", message="Taken out of the queue.")
    return True


def _update(job_id: str, **changes):
    with _lock:
        _jobs[job_id].update(changes)


def _next_job() -> str:
    """Wait for the next question. If none comes for a while, let go of the model first (unless Talk
    holds it), then keep waiting."""
    while True:
        try:
            return _queue.get(timeout=max(settings.get()["unload_after_minutes"] * 60, 1))
        except queue_module.Empty:
            models.unload(but=models.kept())
            if models.loaded_ids():
                continue  # Talk's model, held (models.keep): keep it
            return _queue.get()


def _work():
    while True:
        job_id = _next_job()
        job = _jobs[job_id]
        if job["status"] != "waiting":  # stopped while it waited
            continue
        try:
            with tools.scoped(job["folders"]):
                _answer(job_id, job)
        except Exception as err:  # shown to the user; the full error goes to the console
            traceback.print_exc()
            text = str(err).splitlines()[0] if str(err) else type(err).__name__
            _update(job_id, status="failed", message=text)
            _save_answer(job, "failed", text)
        _forget_old()


# The 20-minute rule (the user, 2026-11-28: always on; its time, 20 by default, is the Ask tab's Time limit). A
# question still going after 20 minutes is
# stopped, writes a short numbered plan (20 minutes), then does each step in a fresh short conversation (20 minutes
# each), with the plan and notes from the steps before. From model-bench's "rescue" harness (2026-11-27 night): long
# conversations make local models lose track; short fresh ones don't.
RESCUE_MINUTES = 20   # the default; a question's own limit: job["limit"]
RESCUE_CEILING = 4    # the steps stop for good 4 x 20 minutes after the plan
MAX_PLAN_STEPS = 8
LAST_PLAN_SECONDS = 120   # the last turn to write the plan down, when planning runs out of time

PLAN_PROMPT = """{question}

{why}Look at the files as much as you need (start with the ones listed below, if any), but don't change anything now.
Then answer with a short numbered plan, at most {most} steps, one line each: 1. ... 2. ... Each step a piece of work
that can be done on its own, in order, naming the exact files it touches (check they exist). Decide the approach
first, then the changes. {testing} Answer with the plan and nothing else."""

PLAN_TESTS = ("If there's something to test, the last step tests it with a build or the project's tests (you can't "
              "look at a window).")
PLAN_NO_TESTS = "Don't plan a build or test step: the user will build and check it."

RESCUE_WHY = """You worked on this for {minutes} minutes without finishing, so stop and plan what's left. What you changed
so far is still in the files: {changed}.

What you found so far (use it, don't search for it again):
{learned}

"""

STEP_PROMPT = """The whole job (for reference):
{question}

The plan:
{plan}

Done so far:
{done}

Your job now is step {n} of {count} only: {step}

Do just this step, then finish with a short note for whoever does the next step: which files you changed and
anything they need to know."""


# A task's form (the user, 2026-12-02): Task, Goal, Ignore, Validation. Ignore: what it mustn't change. Validation:
# how it's checked, the tests Code AI's final check runs. The old names still read the same: Leave alone (Ignore),
# Validate and Done when (Validation); Size is gone (nothing read it).
VALIDATION = r"(?:Validation|Validate|Done when)"
IGNORE = re.compile(r"^\W*(?:Ignore|Leave alone)\s*:", re.I | re.M)

# "Validation: me" in a task (the user, 2026-11-30: some changes only they can judge, in the game): a Validation line
# that says me, myself, by hand or manual. Code AI then runs no tests (the model can't either), only the build, and
# the task ends on hold as ready for them to check. With "no build" on that line, not the build either.
VALIDATE = re.compile(r"^\W*(?:validation|validate)\W*:(.*\b(me|myself|mine|hand|manual|manually|i'?ll|i will)\b.*)$",
                      re.I | re.M)


def by_hand(prompt: str) -> str:
    """How the task says the user checks it themselves: "" (they don't), "build" (Code AI still builds) or "nothing"."""
    said = VALIDATE.search(prompt or "")
    if not said:
        return ""
    return "nothing" if re.search(r"\bno build", said.group(1), re.I) else "build"


def _answer(job_id: str, job: dict):
    if job.get("research_model"):   # (Split research and work: the research model first)
        _update(job_id, model=job["research_model"])
    models.ensure(job["model"], on_stage=lambda stage: _update(job_id, status=stage), queue=True)
    if job["stop"].is_set():
        _update(job_id, status="stopped", message="Stopped before it started.")
        return
    m = settings.model(job["model"]) or {}
    # in a worktree of its own it may delete, move and rename files too (backed up, undoable: the user, 2026-11-29)
    job["can_delete"] = bool(job["can_edit"] and tools.own_worktree(job.get("work_folder", "")))
    instructions = tools.instructions(job["can_edit"], job.get("work_folder", ""), job.get("can_run", False),
                                      job.get("build_check", True), job["can_delete"])
    has_editor = bool(job["conversation"]) and job["source"] == "you"
    if has_editor:
        instructions += ("\nUse open_editor when the user asks to open or show a file for live editing. "
                         "It shows one file at a time. Read it separately before making changes.")
        if job["editor_path"]:
            instructions += f"\nThe user has this file open in the editor: {json.dumps(job['editor_path'])}."
    definitions = tools.DEFINITIONS + (tools.EDIT_DEFINITIONS if job["can_edit"] else []) + (
        [tools.DELETE_DEFINITION, tools.MOVE_DEFINITION] if job["can_delete"] else [])
    if has_editor:
        definitions = definitions + [tools.EDITOR_DEFINITION]
    if job.get("build_check", True) and checks.for_folder(job.get("work_folder", "")):
        definitions = definitions + [tools.CHECK_DEFINITION]
    if job.get("can_run"):
        definitions = definitions + [tools.COMMAND_DEFINITION]
    job["by_hand"] = by_hand(job["prompt"]) if job["messages"] is None else ""
    if job["by_hand"]:
        instructions += (
            "\nThe user will check this task's result themselves, so don't run the project's tests for it (run_check "
            "runs none for this task) and don't change a test to fit your change. "
            + ("You may build, to see that it compiles. " if job["by_hand"] == "build" else "Don't build either. ")
            + "Finish by telling them exactly how to check it: where to look, what to do there, and what they should "
              "see if it's right.")
    if job["messages"] is None and IGNORE.search(job["prompt"] or ""):
        # (a model could read "Ignore: the tests" as "don't mind the tests": it's what it mustn't change)
        instructions += ("\nThe task's Ignore line lists what you must not change: leave those files, numbers and "
                         "lines exactly as they are, even where changing them looks helpful.")
    if job["can_edit"] and job["messages"] is None:   # (a way out that isn't forcing it: the task goes on hold)
        definitions = definitions + [tools.NEEDS_DEFINITION]
        instructions += (
            "\nIf you can't finish this properly, don't force it: call needs_you. That's when you can't find the "
            "cause, when the only way to make a test pass would be to change what it checks (its numbers, its "
            "comparisons, what it sets up), when the request can't be done as written or looks wrong to you, or when "
            "you'd have to touch something you were told to leave. A test may be updated for a change the request asks "
            "for (a new name, a thing that's gone); it's never made easier to pass. needs_you puts the task on hold "
            "for the user with your work kept, which is a good outcome; a pass got by bending a rule is not.")
    messages = [{"role": "system", "content": instructions}]
    messages += job["messages"] if job["messages"] is not None else _conversation(job["conversation"])
    earlier = notebook.earlier_turns(job["conversation"]) if job["messages"] is None else 0
    if earlier:   # a follow-up: its notes from the earlier turns, a tool to read them (notes.py)
        definitions = definitions + [notebook.DEFINITION]
        instructions += (   # (the plan and story conversations start from these instructions too)
            f"\nThis conversation's ID is {job['conversation']}. It has {earlier} earlier turn"
            f"{'' if earlier == 1 else 's'}: above you see only the questions and your answers, but your full notes "
            "from them are kept (what you thought, the steps you took, what you changed, the settings), and "
            "read_notes reads them. When you're asked about an earlier answer, or need what you found then, read "
            "your notes before you answer.")
        work_now = job.get("work_folder", "")
        if work_now and job["can_edit"]:
            # (a task carried on, the user, 2026-12-02: the earlier turns' change is the starting point; a follow-up
            # sees the change itself, not only what it said it changed)
            diff, before = worktrees.uncommitted(work_now)
            if diff:
                if len(diff) > CARRY_DIFF:
                    diff = (f"(It's {len(diff):,} characters, too long to show: the files changed are "
                            + ", ".join(before) + ". Read the ones you need.)")
                instructions += (
                    "\n\nThis request carries on from the earlier turns, in the same folder. Their changes are still "
                    "there, not committed: they're the starting point. Make what the newest request asks on top of "
                    "them, and don't undo or redo earlier work unless it says to. The changes so far, against the last "
                    "commit:\n\n```diff\n" + diff + "\n```")
        messages[0]["content"] = instructions
    work = job.get("work_folder", "")
    job["tree_began"] = _tree(job)   # (what already differed from the last commit: a reused worktree's earlier work)
    if finder.project_for(work):   # the project has a Finder index: where to look, before it starts, and the tool
        question = next((x["content"] for x in reversed(messages) if x["role"] == "user"), job["prompt"])
        _update(job_id, status="looking")
        start = finder.head_start(work, question)
        if start:
            messages[0]["content"] += start
            with _lock:
                job["steps"].append({"tool": "finder", "arguments": {"question": question[:200]},
                                     "summary": f"{start.count(chr(10) + '- ')} files that look related", "ok": True})
        definitions = definitions + [finder.DEFINITION]
    trouble = finder.problem_for(work) if work else ""
    if trouble:   # (an index that's there but couldn't be used: said in its steps, its answer and its row)
        with _lock:
            job["finder_problem"] = trouble
            job["steps"].append({"tool": "finder", "arguments": {}, "ok": False,
                                 "summary": "Finder's index not used: " + trouble})
        _say(job_id, f"> ⚠ **Finder's index wasn't used:** {trouble} The task went on without it: fix it so "
                     "the next tasks get their head start.\n\n")
    _update(job_id, status="thinking")
    _update(job_id, began=time.time())
    state = {"started": time.time(), "count": 0, "writing": 0.0, "thought": 0,
             "template": settings.template(m, job["thinking_level"]), "budget": settings.budget(m, job["thinking_level"])}
    question = next((x["content"] for x in reversed(messages) if x["role"] == "user"), job["prompt"])
    if job.get("research_model") or job.get("resume"):
        finish = _split(job_id, job, instructions, definitions, state, has_editor, question)
    elif job.get("plan_first"):   # (Plan first: the plan, then its steps, from the start)
        finish = _rescue(job_id, job, m, instructions, definitions, state, has_editor, question, first=True)
    else:
        _fresh_thinking(job, m, state)
        if job["can_edit"]:
            # work that changes files: past its thinking budget it thinks a little each turn, as a story does, not
            # not at all (2026-11-30: a plain task had its thinking switched off at 4,000 tokens, which also makes
            # Qwen's server read the whole conversation again). A question that only asks still answers from its notes.
            state.update(then="refill")
        before = len(job["answer"])
        finish = _talk(job_id, job, m, messages, definitions, state, has_editor, time.time() + job["limit"] * 60)
        # A task (the form's Task: / Goal: lines) that says it's done with no file different: asked to carry on, twice
        # at most (2026-12-01: "Becky walks faster" ended after 3 minutes on "Let me check the helper functions before
        # editing", nothing changed, and was shown as done). A question that only asks isn't a task, and isn't asked.
        is_task = bool(re.search(r"^\W*(?:Task|Goal)\s*:", question or "", re.I | re.M))
        for _ in range(2):
            if not (finish == "stop" and is_task and job["can_edit"] and job.get("tree_began") is not None
                    and _tree(job) == job["tree_began"] and not NOTHING.search(job["answer"][before:])
                    and not job.get("needs_you") and not job["stop"].is_set()):
                break
            with _lock:
                job["steps"].append({"tool": "nothing", "arguments": {}, "ok": True,
                                     "summary": "it stopped with no file changed: asked to make the change, or say why not"})
            messages.append({"role": "assistant", "content": job["answer"][before:].strip() or "(done)"})
            messages.append({"role": "user", "content": (
                "(Code AI checked: no file in the project is different, so the task isn't done. You stopped without "
                "calling a tool: saying what you'll do next isn't doing it. Carry on now: make the change with your "
                "tools, then finish with your note. If it truly needs no change, answer with one line that starts "
                "NOTHING TO CHANGE: and says why. If you can't do it, call needs_you and say what's in the way.)")})
            _say(job_id, "\n\n*(No file was changed: asked to make the change, or say why none is needed.)*\n\n")
            before = len(job["answer"])
            finish = _talk(job_id, job, m, messages, definitions, state, has_editor,
                           time.time() + max(5.0, job["limit"] / 2) * 60)
        if (finish == "stop" and is_task and job["can_edit"] and job.get("tree_began") is not None
                and _tree(job) == job["tree_began"] and not NOTHING.search(job["answer"][before:])):
            job["no_change"] = True
        if finish == "time":
            finish = _rescue(job_id, job, m, instructions, definitions, state, has_editor, question)
    if finish == "stopped":
        _update(job_id, status="stopped", message="Stopped. What it wrote so far is kept.")
        _save_answer(job, "stopped")
        return
    if finish == "lost":   # (its model went away mid-answer: Code AI or the model was shut down)
        _update(job_id, status="stopped", message=(
            f"Cut off: the model's server broke off its answer, twice more after a retry ({job['broken'][:200]}). "
            "What it wrote so far is kept." if job.get("broken_out") else
            "Cut off: the model stopped mid-answer (Code AI or its model was shut down). What it wrote so far is kept."))
        _save_answer(job, "stopped")
        return
    checked = _final_check(job_id, job, question)
    turns, notes, fixed = max(0, int(settings.get().get("fix_turns", 2))), [], 0
    for turn in range(1, turns + 1):
        if not (checked and not checked["passed"] and finish not in ("unable", "stopped", "lost", "asked")
                and not job["stop"].is_set() and not job.get("needs_you")):
            break
        fixed = turn   # (how many fix turns it had)
        # (the work's all done, and the final check failed: a turn to fix it, then the check again; up to fix_turns of
        # them while each one changes something. 2026-11-30: with one, a broken build used it up, and the test failures
        # found once it built got none)
        tree, at = _tree(job), len(job["answer"])
        again = _final_fix(job_id, job, instructions, definitions, state, has_editor, question, checked, turn, turns,
                           notes)
        if again is None:
            break
        notes.append(f"Fix turn {turn}: " + (_tail(job["answer"][at:].split("\n---\n**Final check again")[0], 1200)
                                             or "(it said nothing)"))
        checked = again
        if not checked["passed"] and tree is not None and _tree(job) == tree:
            _say(job_id, "\n\n*(That fix turn changed no file, so there are no more: another would go the same way.)*")
            break
    empty = [n for n, x in enumerate((job.get("plan") or {}).get("steps") or [], 1) if x.get("empty")]
    if job.get("tests_note") and not job["stop"].is_set():
        _say(job_id, "\n\n> ⚠ **It changed what these tests check. Look at each before trusting a pass:**\n> - "
             + "\n> - ".join(job["tests_note"]))
    # a task that ends with no file changed isn't done, whatever its reason: it's the user's to read (2026-12-01: asked
    # for goblins that swim, it found the game has nothing to build that from and said so, rightly, and was shown as
    # done with "It says it changed files, but no file was changed")
    why_nothing = re.findall(r"^\W*NOTHING TO CHANGE\W*(.*)$", job["answer"], re.M)
    changed_nothing = (bool(re.search(r"^\W*(?:Task|Goal)\s*:", question or "", re.I | re.M)) and job["can_edit"]
                       and not _touched(job) and not job["stop"].is_set() and not job.get("needs_you"))
    if changed_nothing:
        pass   # (its own message, below: on hold)
    elif _claims_changes(job):   # (2026-11-28: one said "I modified main.cpp" after 12 failed edits)
        _say(job_id, "\n\n> ⚠ **It says it changed files, but no file was changed.** Its edits failed: check the "
                     "steps above before trusting this answer.")
        _update(job_id, message="It says it changed files, but no file was changed.")
    elif finish == "cut":
        _update(job_id, message="It was cut off before it said it was finished (see its steps): check its work.")
    elif finish == "length":
        _update(job_id, message="It ran out of room (the longest answer is max_tokens in settings.json).")
    elif finish == "asked":
        pass   # (its own message, below: on hold)
    elif finish == "unable" and (job.get("plan") or {}).get("kind") == "stories":
        steps = job["plan"].get("steps") or []   # (a story failed its checks: not the time limit)
        bad = next((i for i, x in enumerate(steps) if x.get("state") == "failed"), None)
        done = sum(1 for x in steps if x.get("state") == "done")
        _update(job_id, message=(f"Stopped at story {bad + 1}: it " + ("was cut off before it finished. " if str(
                    steps[bad].get("report", "")).startswith("It was cut off") else "failed its checks. ")
                   if bad is not None else "")
                + f"{done} of {len(steps)} stories done, so the work isn't finished.")
    elif finish == "unable":
        _update(job_id, message=f"It hit the {job['limit']:g}-minute limit (see the end of the answer).")
    elif checked and not checked["passed"]:
        _update(job_id, message="The final check failed: " + ", ".join(
            r["name"] for r in checked["results"] if not r["passed"]) + ".")
    elif empty:
        _update(job_id, message="Stor" + ("y " if len(empty) == 1 else "ies ") + ", ".join(map(str, empty))
                + " changed no file: check that nothing was left out.")
    # On hold, for the user (the user, 2026-11-30: not failed, and not passed off as done): it asked for them, a test's
    # rule was changed, or the final check still fails after its fix turns. tasks.py shows the task as "needs you".
    hold = ""
    if job.get("needs_you"):
        hold = "It stopped to ask you: " + " ".join(job["needs_you"].split())[:300]
    elif job.get("tests_note") and not job["stop"].is_set():
        hold = ("It changed what a test checks (see the end of the answer): yours to approve"
                + ("." if not checked or checked["passed"] else ", and the final check fails too."))
    elif checked and not checked["passed"] and fixed:
        hold = (f"The final check still fails after {fixed} fix turn{'' if fixed == 1 else 's'}: " + ", ".join(
            r["name"] for r in checked["results"] if not r["passed"]) + ". It's left for you.")
    elif changed_nothing:
        hold = ("It changed nothing, and says why: " + " ".join(why_nothing[-1].split())[:300] if why_nothing and
                why_nothing[-1].strip() else "It stopped without changing any file: the task isn't done. Its answer "
                "says what it found.")
    if not hold and job.get("by_hand") and _touched(job) and not job["stop"].is_set() and finish != "unable":
        hold = ("It was cut off before it said it was finished (see its steps), so look closely. " if finish in (
                    "cut", "length") else "") + "Ready for you to check" + (
            ": it builds, and no tests were run, as the task asked." if checked and checked["passed"] else
            ": no tests were run, as the task asked (and nothing was built).")
    if hold:
        with _lock:
            job["hold"] = hold
        _update(job_id, message=hold)
        _say(job_id, "\n\n---\n**On hold for you.** " + hold + " Its work is kept in the folder as it is.")
    if job.get("finder_problem"):   # (on its row in the Task queue too, after whatever else it says)
        _update(job_id, message=((job.get("message") or "").rstrip(" .") + ". " if job.get("message") else "")
                + "Finder's index wasn't used: " + job["finder_problem"])
    _update(job_id, status="done")
    _save_answer(job, "done")


HASH_COMMENTS = re.compile(r"\.(txt|py|sh|zsh|bash|ya?ml|toml|cfg|ini|conf|cmake|rb|pl|mk|yarn)$|(^|/)(CMakeLists\.txt|Makefile)$", re.I)


def _code_only(path: str, text: str) -> str:
    """A file's text without its comments, blank lines and spacing: two texts that differ only in those are one."""
    hashed = bool(HASH_COMMENTS.search(path))
    out = []
    for line in text.splitlines():
        line = COMMENT.sub("", line)
        if hashed:
            line = re.sub(r"(^|\s)#.*$", "", line)
        line = "".join(line.split())
        if line:
            out.append(line)
    return "\n".join(out)


def _edit_target(job: dict, name: str, arguments: str) -> tuple | None:
    """Before an edit tool runs: (the file's path, its text now), to see afterwards what the edit did."""
    if name not in ("replace_in_file", "write_file"):
        return None
    try:
        path = str(json.loads(arguments or "{}").get("path") or "")
    except (ValueError, AttributeError):
        return None
    work = job.get("work_folder", "")
    full = path if os.path.isabs(path) else os.path.join(work, path)
    try:
        return full, open(full, encoding="utf-8", errors="replace").read()
    except OSError:
        return None   # (a new file)


def _comment_churn(job: dict, state: dict, editing: tuple, result: str, summary: str) -> tuple[str, str, bool]:
    """After an edit that worked: was it comments and spacing only? The third such edit in a row to one file is told
    so; from the fifth, the edit is undone and refused. (2026-11-30 and 12-01: a number was changed in one edit, then
    its comment rewritten for ten minutes, 35 edits, until the file was mangled and put back with the number lost.)"""
    full, before = editing
    try:
        after = open(full, encoding="utf-8", errors="replace").read()
    except OSError:
        return result, summary, True
    row = state.setdefault("comment_edits", {})
    if _code_only(full, before) != _code_only(full, after):
        row[full] = 0
        return result, summary, True
    row[full] = row.get(full, 0) + 1
    name = os.path.basename(full)
    if row[full] >= 5:
        try:
            with open(full, "w", encoding="utf-8") as f:
                f.write(before)
        except OSError:
            pass
        with _lock:
            job["steps"].append({"tool": "comments", "arguments": {}, "ok": True,
                                 "summary": f"refused: only comments changed in {name}, {row[full]} edits running"})
        return (f"Not done, and {name} is as it was before this edit: this was the {row[full]}th edit in a row to it "
                "that changed only comments or spacing. Its comments are good enough. Leave them, and go on with "
                "the task: the next thing it needs, its checks, or your closing note.", "comments only: refused", False)
    if row[full] >= 3:
        result += (f"\n\n(That's {row[full]} edits in a row to {name} that changed only comments or spacing; what it "
                   "does is as before. Don't polish its comments: go on with the task.)")
    return result, summary, True


def _related_tests(job_id: str, job: dict, question: str, named: list[str]) -> list[str]:
    """More tests for the final check than the task names: the working model is shown what changed and the project's
    tests by name, and picks the few likeliest to break (auto_tests in settings.json: how many; 0: none). The user,
    2026-12-01: "I don't want to do research before giving him a prompt"; that night PADDY was moved, the three checks
    the task named passed, and missionsTest, which nobody named, failed on where his icon used to be. Asked once a job."""
    if "picked_tests" in job:
        return job["picked_tests"]
    job["picked_tests"] = []
    work, most = job.get("work_folder", ""), int(settings.get().get("auto_tests", 4) or 0)
    known = checks.names(work) if work else []
    changed = _touched(job)
    if most <= 0 or len(known) < 2 or not changed or job["stop"].is_set():
        return []
    try:
        import subprocess
        diff = subprocess.run(["git", "-C", work, "diff", "HEAD", "--unified=1", "--no-color"], capture_output=True,
                              text=True, errors="replace", timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        diff = ""
    m = settings.model(job["model"]) or {}
    ask = ("A change was just made in a project, and its tests are about to be run. Pick the tests most likely to "
           "break because of this change: ones that test the thing changed, or that count on how it was before "
           "(where something stood, what a number was, what a name was).\n\nThe request:\n" + (question or "")[:1500]
           + "\n\nFiles changed: " + ", ".join(changed[:40]) + "\n\nThe changes:\n" + diff[:7000]
           + "\n\nThe project's tests, by name:\n" + ", ".join(known)
           + (f"\n\nAlready being run: {', '.join(named)}." if named else "")
           + f"\n\nAnswer with one line and nothing else: TESTS: then up to {most} names from that list, the likeliest "
             "first, with commas between them. TESTS: NONE if none fits.")
    _update(job_id, message="Picking the tests this change is likeliest to affect...")
    out, ends = {"text": "", "thought": 0}, time.time() + 120
    try:
        for kind, piece in models.stream(job["model"], [{"role": "user", "content": ask}],
                                         settings.template(m, "off"), job["stop"], None,
                                         lambda: time.time() > ends or len(out["text"]) > 500):
            if kind == "answer":
                out["text"] += piece
            elif kind == "finish":
                break
    except models.ModelError:
        return []
    said = re.search(r"TESTS\s*:\s*([^\n]*)", out["text"], re.I)
    lower = {k.lower(): k for k in known}
    picked = []
    for w in re.findall(r"[\w.\-]+", said.group(1) if said else ""):
        k = lower.get(w.lower())
        if k and k not in named and k not in picked:
            picked.append(k)
    picked = picked[:most]
    job["picked_tests"] = picked
    with _lock:
        job["steps"].append({"tool": "tests_picked", "arguments": {}, "ok": True,
                             "summary": ("also running " + ", ".join(picked)) if picked else "no more tests picked"})
    _update(job_id, message="")
    return picked


def _final_check(job_id: str, job: dict, question: str, again: bool = False) -> dict | None:
    """Once it has finished, and changed files: Code AI itself builds the project and runs the tests its Validation
    names (the user, 2026-11-28: tasks run at night and are checked in the morning, so every one ends with a build,
    whether or not the model ran one). Its results go at the end of the answer and in job["final_check"]:
    {passed, results: [{name, passed}]}. None when there's nothing to check (Build and test off, no changes, no checks)."""
    work = job.get("work_folder", "")
    if not (job.get("build_check", True) and _touched(job) and work and checks.for_folder(work)):
        return None
    if job.get("by_hand") == "nothing":
        return None
    # (the lines that say how it's checked: "Validation: ...", or the old "Validate: ..." and "Done when: ...")
    done_when = "\n".join(re.findall(r"^\W*" + VALIDATION + r"\W*(.+)$", question or "", re.I | re.M))
    names = (["build"] if checks.find(work, "build") else []) + (
        [] if job.get("by_hand") else checks.named_in(work, done_when))   # (Validation: me: the build only)
    names = list(dict.fromkeys(names))
    if not names:
        return None
    if not job.get("by_hand"):
        # the tests it ran itself count too, whatever they said then (2026-12-01: it ran onfootTest, saw it fail, asked
        # the user about it, and the final check, which hadn't been told of that test, said passed)
        known = set(checks.names(work))
        with _lock:
            ran = [str((x.get("arguments") or {}).get("name") or "").strip() for x in job["steps"]
                   if x.get("tool") == "run_check"]
        names += [n for n in dict.fromkeys(ran) if n in known and n not in names]
    picked = [] if job.get("by_hand") else _related_tests(job_id, job, question, names)
    names += [n for n in picked if n not in names]
    _update(job_id, status="checking")
    with _lock:   # (where the stories end in the run's steps and thinking: the page's "After the stories")
        if job.get("plan") and not again:
            job["plan"].update(after_steps_at=len(job["steps"]), after_thinking_at=len(job["thinking"]))
    _say(job_id, "\n\n---\n**Final check again (after the fix turn):**\n" if again else
         "\n\n---\n**Final check (Code AI, after it finished):**\n")
    if picked and not again:
        _say(job_id, f"\n*(Also run, picked as the tests this change is likeliest to affect: {', '.join(picked)}.)*\n")
    results, reports = [], []
    for name in names:
        if job["stop"].is_set():
            break
        passed, output = checks.passes(work, name)
        if not passed and checks.BEFORE_NOTE in output:
            # (it fails the same without this task's changes: shown, not counted, and no fix turn spent on it)
            results.append({"name": name, "passed": True, "before": True})
            _say(job_id, f"\n- {name}: ⚠ fails, and failed before this task too (not counted)")
            continue
        results.append({"name": name, "passed": passed})
        _say(job_id, f"\n- {name}: {'✅ passed' if passed else '❌ FAILED'}")
        if not passed:
            tail = "\n".join(output.strip().splitlines()[-15:])
            _say(job_id, f"\n\n```\n{tail}\n```\n")
            reports.append(f"{name}:\n{_check_report(output)}")
            if name == "build":
                break   # (no tests without a build)
    checked = {"passed": bool(results) and all(r["passed"] for r in results) and len(results) == len(names),
               "results": results}
    with _lock:
        job["final_check"] = checked
        job["final_report"] = "\n\n".join(reports)   # (for the fix turn: kept off the saved result)
        job["tests_note"] = _tests_weaker(job, question)
    return checked


def _tree(job: dict) -> dict | None:
    """What differs from the last commit in the work folder now (worktrees.changed); None without a git repo."""
    work = job.get("work_folder", "")
    return worktrees.changed(work) if work else None


def _touched(job: dict) -> list[str]:
    """The files this job changed, by any means: its edit tools' (Changes), and whatever else is different in the work
    folder's repo since it began (a command's sed or script: those got no final check before 2026-11-30)."""
    work = job.get("work_folder", "")
    out = {os.path.relpath(f["path"], work) if work and f["path"].startswith(work) else f["path"]
           for f in (job["changes"].summary() if job["changes"] else [])}
    now, began = _tree(job), job.get("tree_began") or {}
    if now is not None:
        out |= {name for name in set(now) | set(began) if now.get(name) != began.get(name)}
    return sorted(out)


CARRY_DIFF = 30_000   # characters of the earlier turns' change shown to a follow-up, at most (else: its files' names)
TEST_FILE = tools.TEST_FILE
ASSERTION = re.compile(r"\b\w*(assert|expect|check|require|verify|should)\w*\s*\(", re.I)
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?[fFuUlL]*\b")
COMPARE = re.compile(r"<=|>=|==|!=|<|>")
COMMENT = re.compile(r"/\*.*?\*/|/\*.*$|//.*$")
STRING = re.compile(r'"(?:\\.|[^"\\])*"')


def _code(line: str) -> str:
    """A line's code: no comments, no text in "quotes", spaces evened out."""
    return " ".join(STRING.sub('""', COMMENT.sub("", line)).split())


def _shape(line: str) -> str:
    """A line's code with every number and comparison blanked: two lines of one shape differ only in those."""
    return COMPARE.sub("?", NUMBER.sub("N", _code(line)))


def _same_data(line: str) -> str:
    """A line's code with its numbers as numbers (-162.697260 and -162.69726 are one), to match a line of a test's
    copy of a data file with the line of the real one."""
    return NUMBER.sub(lambda n: repr(float(re.sub(r"[fFuUlL]+$", "", n.group()))) if re.search(r"\d", n.group()) else n.group(),
                      _code(line))


def _rule_changes(name: str, before: str, after: str, mirrored: frozenset = frozenset()) -> list[str]:
    """Between two texts of one test file: its checks taken out, and its lines that are the same but for a number or
    a comparison (see _tests_weaker). mirrored: the lines this job wrote into files that aren't tests; a test's line
    changed to one of those is its copy of the data kept in step (2026-11-30: PADDY moved in data/planets/verdant.txt
    and in the tests' copy of it, tests/story/data/planets/verdant.txt, was put on hold as a test bent), not listed."""
    out = []
    old, new = before.splitlines(), after.splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag not in ("replace", "delete"):
            continue
        added = new[j1:j2]
        free = list(range(len(added)))   # (each new line is one old line's twin at most, the nearest in order first:
        for k, line in enumerate(old[i1:i2], i1 + 1):   # four route points were each paired with the first new one)
            if not _code(line):
                continue
            check = bool(ASSERTION.search(_code(line)))
            at = next((n for n in free if _shape(added[n]) == _shape(line)), None)
            if at is not None:
                free.remove(at)
                twin = added[at]
                if _code(twin) != _code(line) and _same_data(twin) not in mirrored:
                    out.append(f"{name} line {k}, {'a check' if check else 'what a test sets up'}: "
                               f"`{_code(line)[:120]}` is now `{_code(twin)[:120]}`")
            elif check and not any(ASSERTION.search(_code(a)) for a in added):
                out.append(f"{name} line {k}, a check taken out: `{_code(line)[:120]}`")
    return out


def _tests_weaker(job: dict, question: str) -> list[str]:
    """What this job changed in the rules of the tests, against the last commit, for the user to approve (the task is
    put on hold when there's any) and the fix turns to be told:
      - a test file deleted that the request doesn't name;
      - a check taken out (a line with assert, expect, check, require... gone, and none put in its place);
      - a check, or a line that sets a test up, that's the same but for a number or a comparison (2026-11-30: a failing
        driveTest was made to pass by "> 0.5" becoming "> 0.25" and its speeds going from 20 to 28: as many checks as
        before, so counting them saw nothing).
    A test updated for what the request changes (a name, a thing that's gone) has other differences, and isn't listed.
    It can't tell a number the request did ask to change: that's the user's to say."""
    work = job.get("work_folder", "")
    now, began = _tree(job), job.get("tree_began") or {}
    if not work or now is None:
        return []
    count = lambda text: sum(1 for l in (text or "").splitlines() if ASSERTION.search(_code(l)))
    out = []
    mirrored = set()   # the lines this job wrote into files that aren't tests (see _rule_changes)
    for name in sorted(now):
        if now.get(name) == began.get(name) or TEST_FILE.search(name) or "build" in name.split("/") or not now[name]:
            continue
        try:
            if os.path.getsize(os.path.join(work, name)) > 2_000_000:
                continue
            text = open(os.path.join(work, name), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        was = set((worktrees.committed(work, name) or "").splitlines())
        mirrored |= {_same_data(l) for l in text.splitlines() if l not in was and _code(l)}
    mirrored = frozenset(mirrored)
    for name in sorted(now):
        if now.get(name) == began.get(name) or not TEST_FILE.search(name) or "build" in name.split("/"):
            continue
        before = worktrees.committed(work, name)
        if before is None:
            continue
        if now[name] == "":
            if count(before) and os.path.splitext(os.path.basename(name))[0].lower() not in (question or "").lower():
                out.append(f"{name} was deleted ({count(before)} checks), and the request doesn't name it.")
            continue
        try:
            after = open(os.path.join(work, name), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        out += _rule_changes(name, before, after, mirrored)
    return out[:20] + ([f"...and {len(out) - 20} more like these."] if len(out) > 20 else [])


def _final_fix(job_id, job, instructions, definitions, state, has_editor, question, checked, turn=1, turns=1,
               notes=()) -> dict | None:
    """The final check failed after all the work was done: one turn to fix it, in a fresh conversation (the task,
    the files it changed, the check's report), on the time limit's clock, then the final check again (the user,
    2026-11-29: tests only at the end, and a chance to go back and fix what they find). None if it was stopped."""
    m = settings.model(job["model"]) or {}
    work = job.get("work_folder", "")
    changed = _touched(job)
    failed = ", ".join(r["name"] for r in checked["results"] if not r["passed"])
    which = f"fix turn {turn} of {turns}"
    _say(job_id, f"\n\n---\n**Fix turn {turn} of {turns}: the final check failed ({failed}).**\n\n")
    _update(job_id, status="thinking", message=f"The final check failed ({failed}): {which}.",
            phase_began=time.time())
    with _lock:
        job["steps"].append({"tool": "final_fix", "arguments": {}, "ok": True,
                             "summary": f"the final check failed ({failed}): {which}"})
    # (a fix turn can't delete files: a failing test isn't fixed by taking it away)
    definitions = [d for d in definitions if d is not tools.DELETE_DEFINITION and d is not tools.MOVE_DEFINITION]
    was, job["can_delete"] = job.get("can_delete", False), False
    _fresh_thinking(job, m, state)
    state.update(then="refill")
    text = (f"{question}\n\n(The work on this task is done: its changes are already in the folder. Files changed: "
            f"{', '.join(changed) or 'none'}.\n\nCode AI's final check failed:\n\n{job.get('final_report', '')}"
            "\n\nFind why and fix it, in the code the tests test. The test files can't be changed now: they're "
            "locked for this turn, for your tools and your commands alike. Run the failing checks again (run_check) to "
            "see them pass, then every test the request's Validation line names (a failed build means none has run yet). "
            "Then finish with a short note of what was wrong and what you fixed. If the cause isn't yours to fix, or "
            "you're sure a test itself is wrong, or the only way through is to change what a test checks, call "
            "needs_you and say so: the user decides.)")
    if job.get("tests_note"):
        text += ("\n\n(Code AI also found that the work changed what these tests check. Unless the request asks for "
                 "exactly that, restore_file puts a test back as it was, and then the code has to pass it:\n- "
                 + "\n- ".join(job["tests_note"]) + ")")
    if notes:
        text += ("\n\n(This is " + which + ". What the earlier ones said they did, which wasn't enough; don't just "
                 "do the same again:\n" + "\n".join(notes) + ")")
    tools.lock_tests(True)
    try:
        finish = _talk(job_id, job, m, [{"role": "system", "content": instructions}, {"role": "user", "content": text}],
                       definitions, state, has_editor, time.time() + job["limit"] * 60, capped=False)
    finally:
        tools.lock_tests(False)
        job["can_delete"] = was
    if finish in ("stopped", "lost") or job["stop"].is_set():
        return None
    again = _final_check(job_id, job, question, again=True)
    if again and again["passed"]:
        _update(job_id, message="")   # (the fix turn's note: done with)
    return again


CLAIM = re.compile(r"\b(I(?:'ve| have)? (?:modified|changed|updated|edited|replaced|rewrote|added|created|wrote|fixed|"
                   r"capped|removed|set)|Changed (?:in|files?)|Files changed|has been (?:modified|changed|updated))\b",
                   re.I)


def _claims_changes(job: dict) -> bool:
    """It could change files, changed none, and its answer says it did."""
    if not job["can_edit"] or _touched(job):
        return False
    return bool(CLAIM.search(job["answer"] or ""))


def _say(job_id: str, text: str):
    """A line of Code AI's own in the answer (the 20-minute rule's headings)."""
    with _lock:
        _jobs[job_id]["answer"] += text


def _read_plan(text: str) -> list[str]:
    """Its plan: the last whole numbered list it wrote (a model that rewrites its plan, "Wait, ... 1. ... 2. ...",
    means the latest), from its last "1." on."""
    rows = [(int(x.group(1)), x.group(2).replace("**", "").strip())
            for x in re.finditer(r"^\s*(?:\*\*)?(\d+)[.)]\s*(?:\*\*)?\s*(.+)$", text or "", re.M)]
    starts = [i for i, (n, _) in enumerate(rows) if n == 1]
    if not starts:
        return []
    plans = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(rows)
        plans.append([t for n, t in rows[start:end] if t])
    whole = [p for p in plans if len(p) >= 2]   # (one cut off after its first line: the one before it instead)
    return ((whole or plans)[-1])[:MAX_PLAN_STEPS]


def _fresh_thinking(job: dict, m: dict, state: dict, level: str = "") -> None:
    """A new part (the plan, a step) is a fresh conversation: its thinking back as asked, its budget and the repeat
    detector's count from nothing (thinking turned off in the part before doesn't carry over). level: this part's own
    (the research model's Research thinking), else the question's."""
    level = level or job["thinking_level"]
    state["template"] = settings.template(m, level)
    state["budget"] = settings.budget(m, level)
    state["thought"] = 0
    state["loops"] = 0
    state["full"] = False
    # what happens at its budget (_at_budget): "" thinking off; "write" (research): no more looking, a last think, then
    # write; "refill" (stories): a little each turn
    state.update(then="", wrapped=False, refill=False, short=0, refused=0)


def _allowance(name: str, default: int) -> int:
    return max(0, int((settings.get().get("after_budget") or {}).get(name, default)))


def _at_budget(job, state, loop, messages, thinking_began, what) -> bool:
    """Its thinking budget is used up, and this part doesn't just turn thinking off (2026-11-30: a researcher without
    thinking went on searching, unable to tell it had enough; and turning it off changes the instructions, so the whole
    conversation is read again). True: it goes on, told what to do; False: thinking off, as ever."""
    then = state.get("then")
    if then == "write" and not state["wrapped"]:
        extra = _allowance("write", 4000)
        state.update(wrapped=True, budget=state["thought"] + extra)
        text = (f"(That's all your time for looking. Your thinking so far, as notes:)\n\n"
                + _tail(_without_repeats(job["thinking"][thinking_began:]), 40_000)
                + f"\n\n(Don't look at anything more: your tools no longer answer. Think it through once, briefly, then "
                  f"write {what}, from what you found.)")
        note = f"its thinking budget is used up: no more looking, {extra:,} tokens more to think and write {what}"
    elif then == "refill" and state["short"] < 2:
        extra = _allowance("turn", 1000)
        first = not state["refill"]
        state.update(refill=True, short=state["short"] + (0 if first else 1), budget=state["thought"] + extra)
        mine = job["thinking"][thinking_began:] if first else loop["turn"]
        text = ("(Your thinking " + ("budget is used up" if first else "this turn ran out") + ". Your thinking "
                + ("so far" if first else "this turn") + ", as notes:)\n\n"
                + _tail(_without_repeats(mine), 40_000 if first else 4_000)
                + "\n\n(Act now: make the next change with your tools, or finish with your note. You can think a little "
                  "each turn from here, just enough to get that one thing right.)")
        note = (f"its thinking budget is used up: {extra:,} tokens a turn from here" if first
                else "thought too long this turn: told to act")
    else:
        return False
    messages.append({"role": "user", "content": text})
    with _lock:
        job["steps"].append({"tool": "loop", "arguments": {}, "ok": True, "summary": note})
    return True


def _story_budget(state: dict, story: dict, work: str) -> str:
    """A story's thinking budget from the size of the files it names (its Files: line), now that the research has
    written it: settings' story_thinking per_line tokens a line (15), at most its `most`. The task's own Thinking level is
    the least (and a level with no budget stays unlimited). Says what it set, for the steps; "" when unchanged."""
    least = state["budget"]
    if not least or not work:
        return ""
    rule = settings.get().get("story_thinking") or {}
    per_line, most = float(rule.get("per_line", 15)), int(rule.get("most", 48000))
    lines, counted = 0, 0
    for path in _story_real_files(story, work):
        try:
            with open(path, "rb") as f:
                lines += sum(1 for _ in f)
            counted += 1
        except OSError:
            continue
    worked_out = min(most, int(lines * per_line))
    if worked_out <= least:
        return f"{least:,} tokens (its Thinking level; {lines:,} lines in {counted} file(s))"
    state["budget"] = worked_out
    return f"{worked_out:,} tokens ({lines:,} lines in its {counted} file(s); its Thinking level's {least:,} is the least)"


def _learned(job: dict, since: int = 0, notes: bool = True) -> str:
    """What the first try found, for its plan: the files it read, what it searched, and the end of its notes.
    since: its steps from there on (a research part's own); notes False: without the notes (given apart)."""
    steps = job["steps"][since:]
    read = [s["arguments"].get("path", "") for s in steps if s["tool"] == "read_file" and s.get("ok")]
    searched = [f'{s["arguments"].get("pattern", "")} ({s["summary"]})' for s in steps
                if s["tool"] == "search" and s.get("ok")]
    failed = [f'{s["tool"]} {s["arguments"].get("path", "")}: {s["summary"]}' for s in steps if not s.get("ok")]
    if not notes:
        return "\n".join(x for x in ("Files you read: " + ", ".join(dict.fromkeys(read)) if read else "",
                                      "Searches: " + "; ".join(dict.fromkeys(searched[-12:])) if searched else "") if x)
    notes = _tail(job["thinking"] + "\n" + job["answer"], 8000)
    out = []
    if read:
        out.append("Files you read: " + ", ".join(dict.fromkeys(read)))
    if searched:
        out.append("Searches: " + "; ".join(dict.fromkeys(searched[-8:])))
    if failed:
        out.append("What didn't work: " + "; ".join(failed[-5:]))
    out.append("The end of your notes:\n" + notes)
    return "\n".join(out)


def _rescue(job_id, job, m, instructions, definitions, state, has_editor, question, first=False) -> str:
    """Past 20 minutes: a plan, then its steps, each a fresh conversation with 20 minutes. "stop" when every step is
    done, "unable" when the plan or a step ran out of time, "stopped" when you stopped it."""
    limit = job["limit"]
    minutes = limit * 60
    changed = ", ".join(c.get("path", "") for c in (job["changes"].summary() if job["changes"] else [])) or "none"
    _say(job_id, "**Planning first, as asked.**\n\n" if first else
         f"\n\n---\n**It worked {limit:g} minutes without finishing, so it stopped to plan.**\n\n")
    _update(job_id, plan={"phase": "planning", "steps": [], "minutes": limit, "first": first}, message="")
    _fresh_thinking(job, m, state)
    system = {"role": "system", "content": instructions}
    looking = [d for d in definitions if d in tools.DEFINITIONS or d is finder.DEFINITION]   # (planning: it looks)
    before = len(job["answer"])
    why = "" if first else RESCUE_WHY.format(minutes=f"{limit:g}", changed=changed, learned=_learned(job))
    plan_text = PLAN_PROMPT.format(question=question, why=why, most=MAX_PLAN_STEPS,
                                   testing=PLAN_TESTS if job.get("build_check", True) else PLAN_NO_TESTS)
    plan_text += finder.head_start(job.get("work_folder", ""), question)
    plan_minutes = job.get("plan_limit") or limit
    thinking_before = len(job["thinking"])
    before_steps = len(job["steps"])
    plan_messages = [system, {"role": "user", "content": plan_text}]
    finish = _talk(job_id, job, m, plan_messages, looking, state, has_editor, time.time() + plan_minutes * 60)
    if finish in ("stopped", "lost"):
        _set_plan(job_id, phase="stopped")
        return finish
    plan = _read_plan(job["answer"][before:])
    if finish in ("time", "cut", "length") and not plan:
        # out of planning time with no plan written: one short last turn, no tools and no thinking, to write it
        # (2026-11-28: a run had its plan in its thinking and still ended "unable")
        _say(job_id, f"\n\n*(Out of planning {'time' if finish == 'time' else 'turns'}: one last turn to write the plan down.)*\n\n")
        notes = _learned(job, since=before_steps, notes=False) + "\n\n" + _tail(
            job["thinking"][thinking_before:] + "\n" + job["answer"][before:], 20_000)
        plan = _write_down(job_id, job, m, system, question, notes, "the plan", PLAN_FORM.format(most=MAX_PLAN_STEPS),
                           has_editor, state, _read_plan)
        if not plan:   # (still none: the latest numbered plan in its thinking, if it had one)
            plan = _read_plan(job["thinking"][thinking_before:])
            if plan:
                _say(job_id, "*(It wrote no plan, so the one in its thinking is used:)*\n\n" +
                     "\n".join(f"{n}. {x}" for n, x in enumerate(plan, 1)))
    if finish == "time" and plan:   # (out of time while still writing: its latest whole plan will do)
        _say(job_id, "\n\n*(Out of planning time: it goes ahead with the last plan it wrote.)*")
    if not plan:
        why = f"it hit the {limit:g}-minute limit" if finish == "time" else "it wrote no numbered plan"
        _say(job_id, f"\n\n**I'm unable to do this: {why}.**")
        _set_plan(job_id, phase="unable")
        return "unable"
    plan_lines = "\n".join(f"{n}. {x}" for n, x in enumerate(plan, 1))
    _update(job_id, plan={"phase": "steps", "minutes": limit, "first": first,
                             "steps": [{"text": x, "state": "waiting"} for x in plan]})
    ceiling = time.time() + RESCUE_CEILING * minutes
    done = []
    for n, step in enumerate(plan, 1):
        if time.time() > ceiling:
            _say(job_id, f"\n\n**Stopped at the {RESCUE_CEILING * limit:g}-minute ceiling: {n - 1} of "
                         f"{len(plan)} steps done.**")
            _set_plan(job_id, phase="unable")
            return "unable"
        _say(job_id, f"\n\n---\n**Step {n} of {len(plan)}:** {step}\n\n")
        _set_plan(job_id, step=n, state="working")
        _update(job_id, message="")
        _fresh_thinking(job, m, state)
        if job["can_edit"]:
            state.update(then="refill")   # (a plan's step is work too)
        before = len(job["answer"])
        text = STEP_PROMPT.format(question=question, plan=plan_lines, done="\n".join(done) or "(nothing yet: this is "
                                  "the first step)", n=n, count=len(plan), step=step)
        text += finder.head_start(job.get("work_folder", ""), step)   # (where to look for this step, if indexed)
        finish = _talk(job_id, job, m, [system, {"role": "user", "content": text}], definitions, state, has_editor,
                       min(time.time() + minutes, ceiling))
        done.append(f"Step {n}: {_tail(job['answer'][before:], 2000) or '(no note)'}")   # (its closing note: the end)
        if finish in ("stopped", "lost"):
            _set_plan(job_id, step=n, state="stopped", phase="stopped")
            return finish
        if finish == "asked":   # (it handed the task to the user: the steps stop here)
            _set_plan(job_id, step=n, state="needs you", phase="unable")
            return finish
        if finish == "time":
            _say(job_id, f"\n\n**Step {n} hit the {limit:g}-minute limit, so it stopped there: {n - 1} of "
                         f"{len(plan)} steps done.**")
            _set_plan(job_id, step=n, state="out of time", phase="unable")
            return "unable"
        if finish in ("cut", "length"):
            _say(job_id, f"\n\n**Step {n} was cut off before it finished, so it stopped there: {n - 1} of "
                         f"{len(plan)} steps done.**")
            _set_plan(job_id, step=n, state="failed", phase="unable")
            return "cut"
        _set_plan(job_id, step=n, state="done")
    _set_plan(job_id, phase="done")
    return "stop"


MAX_STORIES = 20   # the most read from what the research wrote (and in a pick-up): a safety limit


def most_stories() -> int:
    """The most stories a research may end with (settings' max_stories)."""
    return max(1, int(settings.get().get("max_stories") or 5))


def _cap_stories(stories: list[dict]) -> list[dict]:
    """No more than most_stories(): the ones past it become part of the last one, so nothing to do is lost."""
    most = most_stories()
    if len(stories) <= most:
        return stories
    last, more = stories[most - 1], stories[most:]
    detail = "\n\n".join([last["detail"]] + [f"Also, in this story: {x['title']}\n{x['detail']}" for x in more])
    return stories[: most - 1] + [{"title": f"{last['title']} (and {len(more)} more)", "detail": detail}]


STORY_MOST = 20_000   # characters of one story kept (a safety limit only: 2026-11-29 a 2,000 cut lost half a good story)


def _tail(text: str, most: int) -> str:
    """The end of text, at most `most` characters, from a line start, saying it was cut."""
    text = (text or "").strip()
    if len(text) <= most:
        return text
    end = text[-most:]
    return "(…the start cut)\n" + (end.split("\n", 1)[1] if "\n" in end[:200] else end)


ERROR_LINE = re.compile(r"\b(error|failed|fatal|undefined|FAIL)\b", re.I)


def _check_report(out: str, most: int = 6000) -> str:
    """A failed check's output for the model: whole when short; else its error lines (a parallel build's first
    error can be far from the end) and then its end."""
    out = (out or "").strip()
    if len(out) <= most:
        return out
    errors = list(dict.fromkeys(l.strip() for l in out.splitlines() if ERROR_LINE.search(l)))[:40]
    head = "\n".join(errors)[: most // 2]
    return ("The error lines:\n" + head + "\n\n" if head else "") + "The end of the output:\n" + _tail(out, most - len(head))

STORIES_PROMPT = """{question}

You're the researcher. Another model will do the work, story by story, in order, from what you write, so make each
story clear enough to do without your notes. You can look at the project (start with the files listed below, if any),
but don't change anything.

First size the job, from a quick look: small (one or two files, a few lines), medium (a few files, or a new piece of
logic), or large (many files, or a design to work out). Research only as much as that size needs, and write the stories
as soon as you know what to change and where: for a small job, that's straight after the quick look. Your time is a
limit, not a target; extra checking only delays the work. Start your answer with the size, on its own line, e.g.
"Size: small".

Then write the stories: at most {most}, in the order they must be done, each a piece of work that can be done and
checked on its own.

Only what the request needs: no side fixes, tidying or extra checks it didn't ask for, however useful they look (put
those in one line at the end, under "Noticed:", and not as stories). Every story changes something: no stories for things
to leave alone or only to check (say those in the story they belong to). Fewer stories is better; one is fine.

Don't invent anything. Every file, key, name and value in a story must be one you saw in the project: copy the pattern of
the closest existing example, and name that example in the story (its file and line). If a number has to be worked out
(a position, a time), say how you worked it out. If you're not sure something exists, look before you write it.

For each story, exactly this:

## Story 1: <a short title>
Do: what to change, exactly (which function or lines, and how)
Files: the files it touches (check they exist)
Done when: how to tell it worked ({testing})

Keep a change and everything it needs together in one story (a new rules key with the code that reads it; a name that's
removed with every file that uses it, its tests too): list every file that names it, and put them all in that story. Two
stories never change the same lines.

The project only has to build once the last story is done: Code AI then builds it and runs the request's tests itself. So
a story's "Done when" never asks for a build or a test. It's something a search can show, true once that story alone is
done: nothing in it waits for a later story. If a later story still changes a file, leave that file out of it.

Answer with the size line, the stories (and the "Noticed:" line, if any), and nothing else."""


def research_prompt() -> str:
    """The research prompt: the user's own (edited on the Advanced tab, saved/research-prompt.txt), else the default."""
    try:
        text = (settings.folder("saved_dir") / "research-prompt.txt").read_text(encoding="utf-8")
        return text if text.strip() else STORIES_PROMPT
    except OSError:
        return STORIES_PROMPT


def save_research_prompt(text: str) -> None:
    """Keep the user's research prompt ("" or the default: back to the default)."""
    path = settings.folder("saved_dir") / "research-prompt.txt"
    if not (text or "").strip() or text.strip() == STORIES_PROMPT.strip():
        path.unlink(missing_ok=True)
    else:
        path.write_text(text, encoding="utf-8")


def _fill_research(question: str, testing: str) -> str:
    """The research prompt with its {question}, {most} and {testing} filled in (only those: other braces in it are
    left as they are). One without {question} gets the request put first."""
    text = research_prompt()
    if "{question}" not in text:
        text = "{question}\n\n" + text
    return text.replace("{question}", question).replace("{most}", str(most_stories())).replace("{testing}", testing)

STORY_BUILDS = """

How to decide what's yours, in this order:
1. Your story names it: do it, even where the request says to leave that file alone (it means: nothing else in it).
2. Another story covers it: leave it, even if the build fails without it.
3. Neither, and your change breaks it: fix it, in whichever file it's in.
Decide once and go on: start editing as soon as you've read the lines you're changing.

The project doesn't have to build when your story is done: Code AI builds it and runs the tests after the last story. If
your story's "Done when" asks for a build or a test, skip that part, and if it needs something another story does, that
part too. You may build to see how you stand. Don't remove or weaken what a test checks."""

STORY_PROMPT = """The whole request, so you know what it's for. You do only your story's part of it, and its "Done when" is for after the
last story:

{question}

(The end of the request.)

The stories, written by a researcher who looked at the project (they're done in order):
{titles}

Done so far:
{done}

Your job now is story {n} of {count} only:
{story}

Do just this story, then finish with a short note for whoever does the next one (under 250 words): which files you changed
and anything they need to know.""" + STORY_BUILDS

WRITE_DOWN = """{question}

Your time to look around is over, and there are no tools now: don't try to look at anything or call anything. From what
you already found (your notes below), write {what} now, as plain text.

{form}

Your notes:
{notes}"""

STORIES_FORM = """Start with the size ("Size: small", "Size: medium" or "Size: large"), then at most {most} stories, each exactly so:

## Story 1: <a short title, under 10 words>
Do: what to change, exactly (which function or lines, and how)
Files: the files it touches
Done when: what a search in those files now finds, or no longer finds (not a build or a test)"""

PLAN_FORM = """A short numbered plan, at most {most} steps, one line each: 1. ... 2. ... Each step names the files it touches."""

TOOL_TEXT = re.compile(r"<tool_call>.*?(?:</tool_call>|$)|<function=.*?(?:</function>|$)", re.S)


def _write_down(job_id, job, m, system, question, notes, what, form, has_editor, state, read) -> list:
    """The last turn when the time to look runs out: no tools, no thinking, its notes, and only "write it down"
    (2026-11-28: given the research prompt again, Qwen tried to search by writing tool calls as text). One written as
    tool calls anyway is asked once more. read: the parser (_read_stories or _read_plan). Returns what it read."""
    state["template"], state["budget"] = settings.template(m, "off"), 0
    state.update(then="", wrapped=False, refill=False)
    text = WRITE_DOWN.format(question=question, what=what, form=form, notes=notes)
    for attempt in (1, 2):
        before = len(job["answer"])
        _talk(job_id, job, m, [system, {"role": "user", "content": text}], [], state, has_editor,
              time.time() + LAST_PLAN_SECONDS)
        written = job["answer"][before:]
        found = read(TOOL_TEXT.sub("", written))
        if found or attempt == 2 or not TOOL_TEXT.search(written):
            return found
        _say(job_id, "\n\n*(It tried to call tools: there are none now. Asked once more, for plain text.)*\n\n")
        text += ("\n\n(You wrote tool calls. There are no tools: they do nothing. Write " + what + " as plain text, "
                 "from your notes.)")
    return []


ONE_CONVERSATION_INTRO = """The whole request:
{question}

A researcher looked at the project and wrote these stories, to be done in order. You'll be given them one at a time:

{stories}"""


def _read_stories(text: str) -> list[dict]:
    """The stories it wrote: "## Story N: title" and the lines under it, in order (or, written as a plain numbered
    list, its items as titles). At most MAX_STORIES."""
    heads = list(re.finditer(r"^\s*#{1,4}\s*Story\s*\d+\s*[:.\-)]\s*(.+)$", text or "", re.M | re.I))
    out = []
    for k, h in enumerate(heads):
        end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
        body = text[h.end():end].strip().strip("-").strip()
        out.append({"title": h.group(1).replace("**", "").strip(), "detail": body[:STORY_MOST]})
    if not out:
        out = [{"title": t, "detail": ""} for t in _read_plan(text)]
    return out[:MAX_STORIES]


STORY_PARTS = ("Do:", "Files:", "Done when:")
THINKING_WORDS = re.compile(r"\b(actually|let me|wait|hmm|I think|maybe I|I'll check)\b", re.I)


SKIP_DIRS = {".git", "build", "node_modules", ".venv", "__pycache__"}
NEW_FILE = re.compile(r"\b(new|create|make|add)\b", re.I)


def _project_files(work: str) -> list[str]:
    """The work folder's files, relative (no build or .git), for checking the paths the stories name."""
    out = []
    for root, dirs, files in os.walk(work):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        rel = os.path.relpath(root, work)
        out += [f if rel == "." else f"{rel}/{f}" for f in files]
        if len(out) > 50000:
            break
    return out


def _story_files(detail: str) -> list[tuple[str, bool]]:
    """The paths on a story's Files: line, each with whether it's marked as a new file."""
    line = re.search(r"^[\s*#>\-]*Files[\s*]*:[\s*]*(.+)$", detail, re.I | re.M)
    if not line:
        return []
    text = line.group(1)
    out = []
    if "`" in text:   # (`quoted` paths: each with the words just before it, to tell if it's new; then the rest)
        bits = text.split("`")
        # (only ones that look like a path: `hoverboardTest`, a test's name in backticks, was taken for a missing file)
        out = [(bits[i].strip(), bool(NEW_FILE.search(bits[i - 1]))) for i in range(1, len(bits) - 1, 2)
               if re.fullmatch(r"[\w.\-/~]+/[\w.\-/]*|[\w.\-]*\w\.\w{1,5}", bits[i].strip())]
        text = " , ".join(bits[0::2])
    for piece in re.split(r"[,;]|\band\b", text):
        named = re.findall(r"[\w./\-]+/[\w./\-]+|[\w.\-]*\w\.\w{1,5}\b", piece)
        out += [(name.strip(), bool(NEW_FILE.search(piece))) for name in named if name.strip()]
    return out


def _story_real_files(story: dict, work: str) -> list[str]:
    """The files a story is about that are really there: the ones on its Files: line, and any other path it names
    (2026-11-30: a story's Files: line said "everything listed above", so its 20 files counted as none, and it got the
    least thinking and time there is)."""
    if not work:
        return []
    detail = story.get("detail", "")
    names = [n for n, _ in _story_files(detail)] + re.findall(r"[\w.\-]+(?:/[\w.\-]+)+|[\w\-]+\.[A-Za-z]{1,5}\b", detail)
    out, by_name = [], None
    for name in dict.fromkeys(names):
        path = name if os.path.isabs(name) else os.path.join(work, name)
        if not os.path.isfile(path) and "/" not in name:
            # (a bare name, its folder said earlier in the sentence: the one file in the project called that)
            if by_name is None:
                by_name = {}
                for f in _project_files(work):
                    by_name.setdefault(os.path.basename(f), []).append(f)
            found = by_name.get(name) or []
            path = os.path.join(work, found[0]) if len(found) == 1 else path
        if os.path.isfile(path) and path not in out:
            out.append(path)
    return out


def _story_minutes(job: dict, story: dict, work: str) -> float:
    """A story's time: Time per story, times one for every story_time.files files it names that are there (5), at
    most story_time.most times over (3). A story over many files isn't done in the time of one over two."""
    rule = settings.get().get("story_time") or {}
    per, most = max(1, int(rule.get("files", 5))), max(1.0, float(rule.get("most", 3)))
    count = len(_story_real_files(story, work))
    return job["limit"] * min(most, max(1, -(-count // per)))


def _squash(name: str) -> str:
    return re.sub(r"[\s_\-]", "", name).lower()


def _missing_files(stories: list[dict], work: str) -> list[str]:
    """A file a story names that isn't in the work folder (and isn't marked new), with the nearest real ones
    (2026-11-28: a researcher, out of time, wrote src/lamps.cpp for game/world/lamps.cpp)."""
    if not work or not os.path.isdir(work):
        return []
    files, out = None, []
    for n, x in enumerate(stories, 1):
        for name, new in _story_files(x["detail"]):
            path = name.removeprefix(work).lstrip("/").removeprefix("./")
            if new or os.path.exists(os.path.join(work, path)):
                continue
            files = files if files is not None else _project_files(work)
            base = os.path.basename(path)
            near = [f for f in files if _squash(os.path.basename(f)) == _squash(base)]   # (BAY 1 LIGHTS.txt for bay1Lights.txt)
            near = near or difflib.get_close_matches(path, files, n=3, cutoff=0.5)
            near = near or difflib.get_close_matches(base, [os.path.basename(f) for f in files], n=3, cutoff=0.6)
            hint = f" (the nearest real ones: {', '.join(near[:3])})" if near else ""
            out.append(f"Story {n} names {name}, which isn't in the project{hint}. Use the real path, or say it's a "
                       "new file.")
    return out


LEAVE_LINE = re.compile(r"^[\s*>\-]*(?:leave alone\b|leave\b|don'?t (?:touch|change)\b|do not (?:touch|change)\b)(.+)$",
                        re.I | re.M)


def _left_alone(stories: list[dict], question: str) -> list[str]:
    """A story whose Files: line names a file or folder the request says to leave (its lines that start "Leave",
    "Leave alone:" or "Don't touch"): 2026-11-30, a research wrote a "Docs" story for a task that said to leave docs/."""
    kept = []
    for line in LEAVE_LINE.findall(question or ""):
        kept += [x.strip("`'\"().,:;") for x in re.findall(r"[\w.\-/]+/[\w.\-/]*|[\w\-]+\.[A-Za-z]{1,5}\b", line)]
    kept = [k for k in dict.fromkeys(kept) if len(k) > 2]
    out = []
    for n, x in enumerate(stories, 1):
        for name, _new in _story_files(x["detail"]):
            hit = next((k for k in kept if name == k.rstrip("/") or name.startswith(k.rstrip("/") + "/")
                        or (not k.endswith("/") and name.endswith("/" + k))), None)
            if hit:
                out.append(f"Story {n} changes {name}, and the request says to leave {hit} as it is: take that out "
                           "of the story (and drop the story if nothing else is left in it).")
    return out


def _story_problems(stories: list[dict], work: str = "", question: str = "") -> list[str]:
    """What's off in the stories' format (2026-11-28: one researcher wrote titles with its musings in them and no
    Do / Files / Done when), and files they name that aren't there: [] when they're all as asked."""
    out = _missing_files(stories, work) + _left_alone(stories, question)
    if len(stories) > most_stories():
        out.append(f"There are {len(stories)} stories, and at most {most_stories()} are allowed: put the ones that belong "
                   "together into one (every change still in there), in order.")
    for n, x in enumerate(stories, 1):
        if len(x["title"]) > 90 or THINKING_WORDS.search(x["title"]):
            out.append(f"Story {n}'s title isn't a short title (keep it under 10 words, with no thinking in it).")
        if not x["detail"]:
            out.append(f"Story {n} has nothing under its title (it needs its Do:, Files: and Done when: lines).")
            continue
        missing = [part for part in STORY_PARTS if part.lower() not in x["detail"].lower()]
        if missing:
            out.append(f"Story {n} has no {', '.join(missing)} line{'s' if len(missing) > 1 else ''}.")
    return out


def _story_text(n: int, story: dict) -> str:
    return f"Story {n}: {story['title']}" + (f"\n{story['detail']}" if story["detail"] else "")


def _split(job_id, job, instructions, definitions, state, has_editor, question) -> str:
    """Split research and work: the research model looks (no changes) and writes up to max_stories stories; then the
    working model does them in order, each in a fresh conversation (or one conversation through them all). One that
    fails or runs out of time stops the run there. "stop", "unable" or "stopped"."""
    limit = job["limit"]
    research, work_model = job["research_model"], job["work_model"]
    names = {i: (settings.model(i) or {}).get("name", i) for i in (research, work_model)}
    research_name = names[research]
    system = {"role": "system", "content": instructions}
    looking = [d for d in definitions if d in tools.DEFINITIONS or d is finder.DEFINITION]
    work = job.get("work_folder", "")
    testing = "what a search in this story's files now finds, or no longer finds"

    resume = job.get("resume") or {}
    start = 1
    if resume:
        # picked up: the earlier research's stories (perhaps changed by the user), from story start_at on; the stories
        # before it are already done, their changes in the worktree
        stories = [{"title": x["title"], "detail": x.get("detail", "")} for x in resume["stories"]]
        start = max(1, min(int(resume.get("start_at") or 1), len(stories)))
        size = resume.get("size", "")
        research_name = "earlier research"   # (not names[research]: the same model can do both)
        _say(job_id, f"**Picked up from earlier research: {len(stories)} stor{'y' if len(stories) == 1 else 'ies'}"
                     + (f", starting at story {start} (" + ("story 1 was" if start == 2 else f"stories 1 to {start - 1} were")
                        + " done before, in this worktree)" if start > 1 else "") + ".**\n\n" + "\n\n".join(
                         f"## Story {n}: {x['title']}\n{x['detail']}" for n, x in enumerate(stories, 1)) + "\n")
    else:
        # --- research
        m = settings.model(research) or {}
        _say(job_id, f"**Research ({research_name}): reading the project, then writing the stories.**\n\n")
        _update(job_id, message="", plan={"phase": "planning", "kind": "stories", "steps": [], "minutes": limit,
                                          "research": research_name, "work": names[work_model]})
        _fresh_thinking(job, m, state, job.get("research_thinking", ""))
        state.update(then="write", what="the stories (the size line first, each exactly in the form asked for)")
        text = _fill_research(question, testing) + finder.head_start(work, question)
        before, thinking_before = len(job["answer"]), len(job["thinking"])
        before_steps = len(job["steps"])
        research_began = before
        finish = _talk(job_id, job, m, [system, {"role": "user", "content": text}], looking, state, has_editor,
                       time.time() + (job.get("plan_limit") or limit) * 60)
        if finish in ("stopped", "lost"):
            _set_plan(job_id, phase="stopped")
            return finish
        stories = _read_stories(job["answer"][before:])
        if finish in ("time", "cut", "length") and not stories:   # (out of time or turns: one last turn to write them down)
            _say(job_id, f"\n\n*(Out of research {'time' if finish == 'time' else 'turns'}: one last turn to write the stories down.)*\n\n")
            notes = _learned(job, since=before_steps, notes=False) + "\n\n" + _tail(
                job["thinking"][thinking_before:] + "\n" + job["answer"][before:], 20_000)
            stories = (_write_down(job_id, job, m, system, question, notes, "the stories",
                                   STORIES_FORM.format(most=most_stories()), has_editor, state, _read_stories)
                       or _read_stories(job["thinking"][thinking_before:]))
        size = re.search(r"^\W*Size\W*\s*(small|medium|large)\b", job["answer"][research_began:], re.I | re.M)
        size = size.group(1).lower() if size else ""
        if not stories:
            _say(job_id, "\n\n**I'm unable to do this: the research wrote no stories.**")
            _set_plan(job_id, phase="unable")
            return "unable"
        problems = _story_problems(stories, work, question)
        if problems:
            # their format checked: off, one short turn (no tools, no thinking, no new research) to write them out again
            _say(job_id, "\n\n*(The stories need fixing, so one turn to write them out again:*\n" + "\n".join(
                f"- *{x}*" for x in problems) + "\n*)*\n\n")
            state["template"], state["budget"] = settings.template(m, "off"), 0
            state.update(then="", wrapped=False, refill=False)
            written = "\n\n".join(f"## Story {n}: {x['title']}\n{x['detail']}" for n, x in enumerate(stories, 1))
            ask = (f"The request:\n{question}\n\nYou wrote these stories for it:\n\n{written}\n\nWhat's wrong with them:\n- "
                   + "\n- ".join(problems) + "\n\nWrite the same stories out again, fixed: no new research (there are no "
                   "tools now: don't call any, and don't check anything), nothing else. Each exactly so:\n\n## Story 1: <a "
                   "short title, under 10 words>\nDo: what to change, exactly (which function or lines, and how)\nFiles: "
                   "the files it touches, each by its path\nDone when: what a search in those files now finds, or no "
                   "longer finds (not a build or a test)")
            again = []
            for attempt in (1, 2):   # (2026-11-30: twice it answered with a tool call to check first, and wrote nothing)
                before = len(job["answer"])
                _talk(job_id, job, m, [system, {"role": "user", "content": ask}], [], state, has_editor,
                      time.time() + LAST_PLAN_SECONDS)
                written_now = job["answer"][before:]
                again = _read_stories(TOOL_TEXT.sub("", written_now))
                if again or not TOOL_TEXT.search(written_now):
                    break
                ask += ("\n\n(You wrote a tool call. There are no tools: it did nothing. Write the stories out now, as "
                        "plain text.)")
            if again and len(_story_problems(again, work, question)) < len(problems):
                stories = again
            else:
                _say(job_id, "\n\n*(The rewrite was no better: the stories as first written are used.)*")
        if len(stories) > most_stories():
            _say(job_id, f"\n\n*({len(stories)} stories, over the {most_stories()} allowed: the last ones are done as one.)*")
            stories = _cap_stories(stories)
    _update(job_id, plan={"phase": "steps", "kind": "stories", "minutes": limit, "research": research_name,
                          "work": names[work_model], "size": size,
                          "steps": [{"text": x["title"], "detail": x["detail"],
                                     "state": "done" if n < start else "waiting",
                                     "note": (resume.get("notes") or {}).get(str(n), "") if n < start else ""}
                                    for n, x in enumerate(stories, 1)]})

    # --- work: the working model, loaded once, the stories in order
    system = {"role": "system", "content": tools.for_stories(instructions)}
    _say(job_id, f"\n\n---\n**Work ({names[work_model]}): {len(stories)} stor{'y' if len(stories) == 1 else 'ies'}, "
                 "in order.**\n")
    _update(job_id, model=work_model)
    models.ensure(work_model, on_stage=lambda stage: _update(job_id, status=stage), queue=True)
    m = settings.model(work_model) or {}
    titles = "\n".join(f"{n}. {x['title']}" for n, x in enumerate(stories, 1))
    done = [f"Story {k}: {(resume.get('notes') or {}).get(str(k)) or '(done in an earlier run)'}"
            for k in range(1, start)]
    talk, broken = None, ""   # (broken: the build's errors after the story before, if any)
    for n, story in enumerate(stories, 1):
        if n < start:   # (picked up further on: done before)
            continue
        _set_plan(job_id, step=n, state="working")
        _update(job_id, message="")
        # where this story starts in the run's steps and thinking (the page shows each story's own)
        _story_mark(job_id, n, steps_at=len(job["steps"]), thinking_at=len(job["thinking"]))
        _fresh_thinking(job, m, state)
        state.update(then="refill")
        sized = _story_budget(state, story, work)   # (worked out now the research has written it)
        limit = _story_minutes(job, story, work)   # (its own time, by how many files it's over)
        with _lock:
            job["plan"]["minutes"] = limit
        if limit != job["limit"]:
            sized = (sized + "; " if sized else "") + f"{limit:g} minutes (it names {len(_story_real_files(story, work))} files)"
        if sized:
            _story_mark(job_id, n, budget=sized)   # (kept on the plan, in History's record)
            with _lock:
                job["steps"].append({"tool": "budget", "arguments": {}, "ok": True,
                                     "summary": f"story {n}'s thinking and time: {sized}"})
        _say(job_id, f"\n\n---\n**Story {n} of {len(stories)}:** {story['title']}\n\n"
                     + (f"*Thinking and time: {sized}*\n\n" if sized else ""))
        before = len(job["answer"])
        head = finder.head_start(work, story["title"] + "\n" + story["detail"])
        if broken:
            head += ("\n\n(The build doesn't pass after the story before. Only fix what your story is about, or what no "
                     "later story will; its errors:\n" + broken + ")")
        if n == start and resume.get("before"):   # (picked up at a story that went wrong last time)
            head = ("\n\n(This story was tried before and didn't work. What happened then:\n" + resume["before"] +
                    "\nThat attempt's changes may still be in the files: look at them before you change anything.)"
                    + head)
        ask = ("Your job now is " + _story_text(n, story).replace("Story", "story", 1) + f" (of {len(stories)}).\n\nDo "
               "just this story, then finish with a short note (under 250 words): which files you changed and anything "
               "the next story needs to know." + STORY_BUILDS + head)
        tree = _tree(job)   # (what's different in the project before this story: to tell if it changed anything)
        if job.get("one_conversation"):
            if talk is None:   # (one conversation through every story: the list once, then each story in turn)
                intro = ONE_CONVERSATION_INTRO.format(question=question, stories="\n\n".join(
                    _story_text(k, x) for k, x in enumerate(stories, 1)))
                talk = [system, {"role": "user", "content": intro + "\n\n" + ask}]
            else:
                talk.append({"role": "user", "content": ask})
            msgs = talk
        else:
            text = STORY_PROMPT.format(question=question, titles=titles, n=n, count=len(stories),
                                       story=_story_text(n, story),
                                       done="\n".join(done) or "(nothing yet: this is the first story)") + head
            msgs = [system, {"role": "user", "content": text}]
        finish = _talk(job_id, job, m, msgs, definitions, state, has_editor, time.time() + limit * 60, capped=False)
        if finish == "time" and int(settings.get().get("story_retries", 1)) > 0 and not job["stop"].is_set():
            # out of time: once more, with its time again (the user did this by hand with Pick up; one story out of
            # time used to end the whole run). A fresh conversation, told what the first go said and changed; in one
            # conversation, it just carries on.
            now = _tree(job) or {}
            files = sorted(k for k in set(now) | set(tree or {}) if now.get(k) != (tree or {}).get(k))
            said = _tail(job["answer"][before:], 2500) or "(it said nothing)"
            _say(job_id, f"\n\n*(Story {n} ran out of its {limit:g} minutes: one more go at it, from where it got to.)*\n\n")
            with _lock:
                job["steps"].append({"tool": "retry", "arguments": {}, "ok": True,
                                     "summary": f"story {n} ran out of time: one more go, told what's done so far"})
            _fresh_thinking(job, m, state)
            state.update(then="refill")
            _story_budget(state, story, work)
            again = ("(This story ran out of its time before it was finished. " + (
                         "Files it has changed so far: " + ", ".join(files[:40]) + ". " if files else
                         "It hasn't changed any file yet. ")
                     + f"You have {limit:g} more minutes: don't start over. Look at what's already changed, then do "
                       "what's left, the most important part first, and finish with your note.)")
            if job.get("one_conversation"):
                msgs.append({"role": "user", "content": again})
            else:
                msgs = [system, {"role": "user", "content": text + "\n\n" + again
                                 + "\n\n(The end of what it said the first time:\n" + said + ")"}]
            finish = _talk(job_id, job, m, msgs, definitions, state, has_editor, time.time() + limit * 60, capped=False)
        if (finish == "stop" and tree is not None and job["can_edit"] and _tree(job) == tree
                and not NOTHING.search(job["answer"][before:]) and not job["stop"].is_set()):
            # it says it's done, and no file is different (2026-11-30: such a story counted as done): asked once
            with _lock:
                job["steps"].append({"tool": "nothing", "arguments": {}, "ok": True,
                                     "summary": f"story {n} finished with no file changed: asked to make the change, or say why not"})
            msgs.append({"role": "assistant", "content": job["answer"][before:].strip() or "(done)"})
            msgs.append({"role": "user", "content": (
                "(Code AI checked: no file in the project is different after your story. If its change is still to "
                "make, make it now with your tools, then finish with your note. If it's already in the files, or truly "
                "isn't needed, answer with one line that starts NOTHING TO CHANGE: and says why.)")})
            _say(job_id, "\n\n*(No file was changed: asked to make the change, or say why none is needed.)*\n\n")
            more = _talk(job_id, job, m, msgs, definitions, state, has_editor,
                         time.time() + max(5.0, limit / 2) * 60, capped=False)
            if more in ("stopped", "lost", "asked"):
                finish = more
            elif _tree(job) == tree and not NOTHING.search(job["answer"][before:]):
                _story_mark(job_id, n, empty=True)
                _say(job_id, f"\n\n> ⚠ **Story {n} changed no file.** The run goes on; the final check decides.\n")
        if job.get("one_conversation"):
            talk.append({"role": "assistant", "content": job["answer"][before:].strip() or "(done)"})
        done.append(f"Story {n}: {_tail(job['answer'][before:], 4000) or '(no note)'}")   # (its closing note: the end)
        _story_mark(job_id, n, note=done[-1].split(": ", 1)[1])   # (kept with the plan: a pick-up later uses it)
        if finish in ("stopped", "lost"):
            _set_plan(job_id, step=n, state="stopped", phase="stopped")
            return finish
        if finish == "asked":   # (it handed the task to the user: the stories stop here, the work so far kept)
            _say(job_id, f"\n\n**Story {n} stopped to ask you, so the run stops here: {n - 1} of {len(stories)} "
                         "stories done.**")
            _story_mark(job_id, n, report="It stopped to ask the user:\n" + (job.get("needs_you") or ""))
            _set_plan(job_id, step=n, state="needs you", phase="unable")
            return finish
        if finish == "time":   # (the stories go in order: one that fails stops the run)
            _say(job_id, f"\n\n**Story {n} ran out of time, so the run stops here: {n - 1} of {len(stories)} "
                         "stories done.**")
            _story_mark(job_id, n, report=f"It ran out of its {limit:g} minutes. Its closing words:\n" + done[-1])
            _set_plan(job_id, step=n, state="out of time", phase="unable")
            return "unable"
        if finish in ("cut", "length"):   # (never counted as done, even if the build passes: 2026-11-30, story 2 was)
            _say(job_id, f"\n\n**Story {n} was cut off before it finished, so the run stops here: {n - 1} of "
                         f"{len(stories)} stories done.**")
            _story_mark(job_id, n, report="It was cut off before it finished. Its closing words:\n" + done[-1])
            _set_plan(job_id, step=n, state="failed", phase="unable")
            return "unable"
        if job.get("build_check", True) and work and n < len(stories):
            # a build after each story, only to tell the next one how it stands (the user, 2026-11-30: a failed one
            # stopped the run, though what it needed was a later story's). The final check is the one that counts: it
            # has a fix turn.
            passed, report = _check_story(job_id, job, story)
            broken = "" if passed else _error_lines(report)
            if not passed:
                _say(job_id, f"\n\n*(The build doesn't pass after story {n} yet: the run goes on, and the final check "
                             "decides.)*\n")
        if job["stop"].is_set():
            _set_plan(job_id, step=n, state="stopped", phase="stopped")
            return "stopped"
        _set_plan(job_id, step=n, state="done")
    _set_plan(job_id, phase="done")
    return "stop"




NOTHING = re.compile(r"^\W*NOTHING TO CHANGE\b", re.M)


def _check_story(job_id, job, story) -> tuple[bool, str]:
    """The check after a story: the build only, and it stops nothing (_split says why). Tests wait for the final check, even ones the story's "Done when"
    names (the user, 2026-11-29: a story's test can need later stories first; Qwen's story 2 named dataTest, which
    couldn't pass until stories 3 to 5, and spent its fix turn on it). A failed final check gets a fix turn of its own
    (_final_fix). (passed, what failed). It shows in the steps."""
    work = job.get("work_folder", "")
    if not checks.find(work, "build"):
        return True, ""
    _update(job_id, status="looking", paused="the build after the story", paused_at=time.time())
    try:
        try:
            out, summary = checks.run(work, "build")
        except checks.CheckError as err:
            out, summary = str(err), "build: failed"
        ok = summary.endswith("passed")
        with _lock:
            job["steps"].append({"tool": "run_check", "arguments": {"name": "build"}, "ok": ok,
                                 "summary": f"after the story: {summary}"})
    finally:
        _update(job_id, paused="")
    return ok, "" if ok else _check_report(out)


def _error_lines(report: str, most: int = 2000) -> str:
    """A failed build's errors, in short, for the next story."""
    lines = list(dict.fromkeys(x.strip() for x in report.splitlines() if re.search(r"\berror:|\bundefined\b", x, re.I)))
    return "\n".join(lines)[:most] or _tail(report, most)


def _story_mark(job_id: str, n: int, **fields) -> None:
    """Keep something on story n of the plan (its closing note, what went wrong): saved with the answer, for a pick-up."""
    with _lock:
        plan = _jobs[job_id]["plan"]
        if plan and 0 < n <= len(plan["steps"]):
            plan["steps"][n - 1].update(fields)


STORY_HEAD = re.compile(r"^\*\*Story (\d+) of \d+:\*\*", re.M)


def story_sections(answer: str) -> dict[int, str]:
    """What an answer said under each "**Story n of m:**" heading (the last time, if a story came up twice), for a
    pick-up from a run before notes were kept on the plan."""
    heads = list(STORY_HEAD.finditer(answer or ""))
    out = {}
    for k, h in enumerate(heads):
        end = heads[k + 1].start() if k + 1 < len(heads) else len(answer)
        text = answer[h.end():end]
        text = text.split("\n**Final check", 1)[0].split("\n---\n**Final check", 1)[0]
        out[int(h.group(1))] = text.strip()
    return out


def _set_plan(job_id: str, step: int = 0, state: str = "", phase: str = ""):
    """The plan box's state: a step's (waiting, working, done, out of time, stopped) and the whole plan's."""
    with _lock:
        plan = _jobs[job_id]["plan"]
        if plan is None:
            return
        if step:
            plan["steps"][step - 1]["state"] = state
        if phase:
            plan["phase"] = phase


def _talk(job_id, job, m, messages, definitions, state, has_editor, deadline, capped=True) -> str:
    """One conversation: the model thinks, uses tools, answers. Its finish: "stop", "length", "stopped", "time" (past
    the deadline: cut off mid-answer, or before its next turn), or "cut" (it didn't finish by itself: it used up
    max_steps, or kept writing its tool calls as plain text). capped=False: no max_steps (a story's work and the fix
    turns, 2026-11-30: three in a row were cut off on turn 31 and taken as finished): the time limit, the loop check
    and the search breaker end it."""
    finish = "stop"
    _update(job_id, phase_began=time.time())   # (the clock on the page: this part's time against the limit)
    thinking_began = len(job["thinking"])   # (its notes at the budget: this conversation's thinking, not the whole job's)
    broken = 0   # turns whose answer the model's server couldn't send (its tool-call reader failed): tried again
    until = [deadline]    # the deadline, moved on by the time its commands take (a build doesn't count, 2026-11-28)
    seen = {}             # the looking calls made in this conversation, since its last change, each with its result (the search breaker)
    same = {"key": None, "result": "", "row": 0}   # the same call with the same result, in a row (any tool)
    asked = {}            # how often each of those was asked for again and shown
    refusals = {}         # how often each exact call was refused, in a row or not (see below)
    closed = False        # it was given its one turn to write a closing note (stuck on one call)
    lines = {}            # its thinking's lines, counted (the repeat detector)
    loop = {"caught": False, "buffer": "", "turn": "", "steps_began": len(job["steps"])}
    skips = {"row": 0, "rest": False, "why": ""}   # repeats skipped in a row; 3: its next turn has no tools
    failed = {}   # failed changes (the same edit sent again, 2026-11-28: one failed 12 times): their count
    most = job.get("max_steps") or settings.get()["max_steps"]  # a bulk task can allow fewer
    capped = capped and bool(definitions)   # (no tools at all: nothing to count)
    unread = 0   # turns whose tool call came as plain text: asked for again
    tools.forget_seen()   # (search lines "already seen" are this conversation's)
    span, warned = deadline - time.time(), False   # (the time check, once, with a quarter of this part's time left)
    # (past the last turn: room for one that its thinking budget or the loop check ended before it could answer)
    for step in itertools.count() if not capped else range(most + 4):
        if time.time() > until[0]:
            return "time"
        out = capped and step >= most   # its turns with tools are used up
        # a turn "without tools", for a model whose server keeps what it has read: the tools stay listed (taking them
        # out changes the start of the conversation, and it's all read again: 2026-11-30, 55 seconds each way, nine
        # times in one story), and a call to look at something isn't run this turn
        soft = bool(skips["rest"] and not out and not state.get("wrapped") and models.vlm(m) and definitions
                    and settings.get().get("vlm_reuse", True))
        closing = bool(state.pop("close_now", False))   # (see below: its one turn to write its closing note)
        if closing:
            soft = False
        rested = skips["rest"] and not out and not soft
        last = out or (skips["rest"] and not soft) or closing
        skips["rest"] = False
        if capped and step == most:   # (it's told: else it goes on calling tools that aren't there)
            messages.append({"role": "user", "content": LAST_TURN})
            with _lock:
                job["steps"].append({"tool": "cut", "arguments": {}, "ok": True,
                                     "summary": f"all {most} of its turns with tools are used: told to say where it got to"})
        if _make_room(job, messages):
            seen.clear()   # (cleared results can be asked for again)
            asked.clear()
            tools.forget_seen()
        if state.get("refill") and state["budget"]:   # (past its budget: a little each turn)
            state["budget"] = state["thought"] + _allowance("turn", 1000)
        calls, said, first, latest = [], "", 0.0, 0.0
        thought = ""   # this turn's thinking (given back with its tool calls: keep_thinking)
        extra = None
        if state.get("loops") and models.vlm(m) and float(settings.get().get("loop_presence_penalty") or 0) > 0:
            # (caught going round in circles in this part: its maker's own cure for "endless repetition", from here on)
            extra = {"presence_penalty": float(settings.get()["loop_presence_penalty"])}
        # the last step has no tools, so it must answer with what it found
        budget = state["budget"]
        loop.update(caught=False, stuck=False, buffer="", turn="", fence=False, looked=0,
                    window=collections.deque(maxlen=2 * STUCK_LINES))   # (a suspect waiting for its check stays)
        cut = lambda: loop["caught"] or (budget and state["thought"] >= budget) or time.time() > until[0]
        for kind, piece in models.stream(job["model"], messages, state["template"], job["stop"],
                                         None if last else definitions, cut, extra):
            if kind == "finish":
                finish = piece
                break
            if kind == "tool":   # (its tokens aren't counted, so neither is its time: the speed shown was too low)
                calls.append(piece)
                continue
            if kind == "error":
                job["broken"] = piece
                continue
            now = time.time()
            first = first or now
            latest = now
            n = models.piece_tokens(m, piece)   # (oMLX sends several tokens a piece)
            state["count"] += n
            with _lock:
                if kind == "thinking":
                    job["thinking"] += piece
                    thought += piece
                    state["thought"] += n
                    _watch_loop(loop, lines, piece)
                else:
                    said += piece
                    job["answer"] += piece
                    job["status"] = "answering"
                    _watch_loop(loop, lines, piece)   # (with thinking off it thinks in its answer: circles there too)
                job["tokens"] = state["count"]
                job["seconds"] = round(now - state["started"], 1)
                spent = state["writing"] + now - first
                job["per_second"] = round(state["count"] / spent, 1) if spent > 0 else 0
            if loop.get("suspect") and _too_early(job, "loop_check_after", 3):
                # too early in the task to wonder whether it's going round in circles (the user, 2026-12-06: Qwen 4 on
                # a 45-minute task was cut off 5 minutes in, while it read the code it was about to change): the line
                # starts counting again
                lines.pop(loop["suspect"][0], None)
                loop["suspect"] = None
            if loop.get("suspect") and state["count"] >= loop.get("next_check", 0):
                # a line over and over: a second opinion, at most one per loop_judge_gap tokens (sooner, the line
                # waits: it isn't cut). It's waiting meanwhile, so the clock and its speed leave that time out.
                took = _second_opinion(job_id, job, loop, lines, state)
                first += took
                until[0] += took
        state["writing"] += latest - first
        if finish == "budget" and time.time() > until[0]:
            return "time"
        if finish == "budget" and loop["caught"]:
            # the repeat detector: the same thought a third time. The first time a nudge, thinking still on; after
            # that, thinking off for the rest of this question (as a used-up budget), so it acts on what it has.
            state["loops"] = state.get("loops", 0) + 1
            again = state["loops"] > 1
            if again:
                state["budget"] = 0
                state["template"] = settings.template(m, "off")
            notes = _without_repeats(loop["turn"], drop=set(loop["window"]) if loop["stuck"] else ()).strip()[-3000:]   # (the loop itself would only start it again)
            messages.append({"role": "user", "content": (
                "(You're going round in circles: you've thought the same thing over and over. Your thinking just now, "
                "as notes:)\n\n" + notes + "\n\n(Stop going over it. From what you already know, decide and act now: "
                "make the change with your tools, or answer." + (" Don't think any more." if again else "") + ")")})
            lines.clear()
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": ("wrote the same few lines over and over: " if loop["stuck"] else "")
                                     + ("thinking turned off" if again else "told to decide and act")})
            _update(job_id, status="thinking", message=(
                "It kept repeating the same thoughts, so it's now working without thinking until this part is done."
                if again else "It was repeating the same thoughts, so it was told to stop and decide."))
            finish = "stop"
            continue
        if finish == "budget" and _at_budget(job, state, loop, messages, thinking_began, state.get("what", "your answer")):
            _update(job_id, status="thinking", message="")
            finish = "stop"
            continue
        if finish == "budget":
            # its thinking budget is used up: no more thinking for this question; it answers from its notes
            state["budget"] = 0
            state["template"] = settings.template(m, "off")
            messages.append({"role": "user", "content": (
                "(Time's up for thinking. Your thinking so far, as notes:)\n\n" +
                _tail(_without_repeats(job["thinking"][thinking_began:]), 40_000) +
                "\n\n(Now give your answer to the question above, using these notes. Don't think any more.)")})
            _update(job_id, status="answering",
                     message=f"Thinking stopped at its budget ({state['thought']:,} tokens); it answered from its notes.")
            finish = "stop"
            continue
        if finish == "broken" and broken < 2 and time.time() < until[0]:
            # (2026-11-29: mlx-vlm's tool-call reader failed on a call Qwen wrote, and the run ended as if the model
            # had gone): the model is still there, so the same turn again, told what went wrong
            broken += 1
            if said:
                messages.append({"role": "assistant", "content": said})
            messages.append({"role": "user", "content": (
                "(Your last tool call couldn't be read, so it wasn't run. Make it again: one tool call at a time, in "
                "the tool-call format, its arguments complete.)")})
            with _lock:
                job["steps"].append({"tool": "retry", "arguments": {}, "ok": True,
                                     "summary": f"the model's server broke off its answer ({job.get('broken', '')[:120]}): tried again"})
            finish = "stop"
            continue
        if finish == "broken":   # (tried twice more: the run ends, saying why)
            finish = "lost"
            job["broken_out"] = True
        if finish == "length" and not calls and not said.strip() and definitions and not state.get("full"):
            # the whole turn went on thinking, up to max_tokens, and it never got to act: as a used-up thinking budget
            # (2026-11-30: such a story was taken as done, with nothing changed)
            state.update(full=True, budget=0, template=settings.template(m, "off"))
            messages.append({"role": "user", "content": (
                "(Your thinking filled the whole answer. Your thinking so far, as notes:)\n\n" +
                _tail(_without_repeats(job["thinking"][thinking_began:]), 40_000) +
                "\n\n(Don't think any more: from these notes, act now with your tools, or answer.)")})
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": "its thinking filled the whole answer: thinking turned off"})
            _update(job_id, status="thinking")
            finish = "stop"
            continue
        if last and definitions and not calls and _left_call(said):
            # (no tools were sent, so the calls it wrote anyway came as plain text: not its answer)
            _put_aside(job, said, TOOL_TEXT.sub("", said).strip())
        if soft and not calls and finish not in ("stopped", "lost") and time.time() < until[0]:
            # (its turn to decide is over: now to do what it just said)
            messages.append({"role": "assistant", "content": said})
            messages.append({"role": "user", "content": "(Now do it: make that change with your tools, or finish "
                                                         "with your answer.)"})
            _put_aside(job, said)
            continue
        if rested and not calls and state.get("wrapped") and finish not in ("stopped", "lost"):
            return finish   # (what it wrote without tools is what it was asked for)
        if rested and not calls and finish not in ("stopped", "lost"):
            # (its turn without tools is over: tools back, to do what it just said)
            messages.append({"role": "assistant", "content": said})
            messages.append({"role": "user", "content": "(Your tools are back. Now do it: make that change, or "
                                                         "finish with your answer.)"})
            continue
        if out and not calls and finish not in ("stopped", "lost"):
            return "cut"
        if definitions and not last and not calls and finish not in ("stopped", "lost") and _left_call(said):
            # its call came as plain text, so nothing ran: not an answer. Asked for again, twice at most.
            unread += 1
            _put_aside(job, said, TOOL_TEXT.sub("", said).strip())
            if unread > 2:
                return "cut"
            messages.append({"role": "assistant", "content": said})
            messages.append({"role": "user", "content": (
                "(That tool call came as plain text, so it wasn't run. Make it again: one tool call at a time, in the "
                "tool-call format, its arguments complete.)")})
            with _lock:
                job["steps"].append({"tool": "retry", "arguments": {}, "ok": True,
                                     "summary": "its tool call came as plain text, so it wasn't run: asked for it again"})
            _update(job_id, status="thinking")
            finish = "stop"
            continue
        if finish in ("stopped", "lost") or not calls:
            return finish
        if closing:
            return "stop"   # (it was given no tools and asked for one all the same: what it wrote is its note)
        broken = unread = 0   # (a whole call came through: the tries again are for failures in a row)
        # it wants to look at something: what it said before (if anything) was it thinking out loud
        with _lock:
            if said:
                job["answer"] = job["answer"][: len(job["answer"]) - len(said)]
                job["thinking"] += ("\n" if job["thinking"] else "") + said
            job["status"] = "looking"
        messages.append({"role": "assistant", "content": said, "tool_calls": calls})
        if thought.strip() and models.vlm(m) and settings.get().get("keep_thinking", True):
            # its thinking goes back with the turn, as its template expects (Qwen3.8 is trained to see its earlier
            # thinking: without it, each past turn reads as if it thought nothing, and it works the same things out
            # again; and the conversation it's given then matches what its server kept, so less is read again)
            messages[-1]["reasoning_content"] = thought.strip()
        state["short"] = 0   # (it acted)
        if state.get("wrapped"):
            # it's past looking (_at_budget): its tools are still listed, since taking them out changes its instructions,
            # but none of them runs. Asked twice; then a turn without any.
            state["refused"] += 1
            for call in calls:
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "name": call["function"]["name"],
                                 "content": f"Not run: the time for looking is over. Write {state.get('what', 'your answer')} "
                                            "now, from what you found."})
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": "asked to look after its time for it: told to write"})
            if state["refused"] >= 2:
                skips.update(row=0, rest=True, why="")
            _update(job_id, status="thinking")
            continue
        for call in calls:
            name = call["function"]["name"]
            arguments = call["function"].get("arguments") or "{}"
            try:
                key = (name, json.dumps(json.loads(arguments or "{}"), sort_keys=True))
            except ValueError:
                key = (name, arguments)
            if key == same["key"] and same["row"] >= 4 and name not in CHANGING:
                # the same call, the same result, four times running: not run a fifth (2026-11-30: one grep 28 times in a
                # row; no check saw it: it wasn't a look-up tool, it thought nothing between, and a command's time
                # isn't counted, so the time limit never came)
                same["row"] += 1
                result, summary, ok = (
                    f"Not run: you've made this exact call {same['row']} times in a row and got the same result every "
                    "time. It won't change. Stop and do something different: make an edit, run a different command, or "
                    "finish with your answer and say what you couldn't work out."), "the same call again: refused", True
            elif soft and name in LOOKING:
                result, summary, ok = ("Not run: no looking this turn. From what you've already seen, make the change "
                                       "now with an edit tool, or give your answer."), "not run: told to decide", True
            elif name in LOOKING and key in seen and asked.get(key, 0) >= 2:
                # (2026-11-30: shown the same 5 lines ten times running, it asked an eleventh)
                skips["row"] += 1
                result, summary, ok = (
                    "Not run: you've had this exact result three times, and it can't change until a file does. Asking "
                    "again won't help. Do something else now: make the edit you have in mind, go on to the next file, "
                    "or finish with your note and say what you couldn't settle."), "asked a fourth time: refused", True
            elif name in LOOKING and key in seen and len(seen[key]) <= 3000:
                asked[key] = asked.get(key, 0) + 1
                # the search breaker: the same look again, with nothing changed since. A short result is given again
                # (it's cheaper than the turns it took to refuse it), and it's told so
                skips["row"] += 1
                result, summary, ok = ("(You made this same call before, and nothing has changed since. Here it is "
                                       "again; now use it: decide, and make the change.)\n" + seen[key],
                                       "the same as before: shown again", True)
            elif name in LOOKING and key in seen:
                skips["row"] += 1
                result, summary, ok = (
                    "You already made this exact call in this conversation, and nothing has changed since (look back "
                    "at its result). Don't repeat it: use what you found, ask for just the part you need, or if what "
                    "you're looking for isn't there, say so and move on."), "the same as before: skipped", True
            elif job.get("by_hand") and name == "run_check" and (
                    job["by_hand"] == "nothing" or str(_short(arguments).get("name") or "").strip().lower() != "build"):
                result, summary, ok = ("Not run: the user is checking this task themselves, so no tests are run for it"
                                       + (" (run_check build still works)." if job["by_hand"] == "build" else
                                          ", and nothing is built.")
                                       + " Finish your change, and tell them how to check it."), "not run: the user checks this one", True
            elif name == "needs_you" and any(d is tools.NEEDS_DEFINITION for d in definitions):
                what = str(_short(arguments).get("what") or "")
                try:
                    what = str(json.loads(arguments or "{}").get("what") or what)   # (whole: _short cuts it)
                except (ValueError, AttributeError):
                    pass
                ok = bool(what.strip())
                if ok:
                    with _lock:
                        job["needs_you"] = what.strip()
                    _say(job_id, "\n\n> ✋ **It stopped to ask you:**\n> " + what.strip().replace("\n", "\n> ") + "\n")
                result, summary = (("Noted: the task is on hold for the user, with your work kept. Stop here.",
                                    "stopped to ask the user") if ok else
                                   ("Say what's wrong and the choices you see, in `what`.", "nothing said"))
            elif name == "finder_search" and any(d is finder.DEFINITION for d in definitions):
                skips["row"] = 0
                result, summary, ok = finder.tool(job.get("work_folder", ""), arguments)
            elif name == "read_notes" and any(d is notebook.DEFINITION for d in definitions):
                skips["row"] = 0
                result, summary, ok = notebook.tool(job["conversation"], arguments)
            else:
                skips["row"] = 0
                running = name in ("run_command", "run_check")
                if running:   # (the clock stops while it builds or tests: only the model's own time counts)
                    what = _short(arguments).get("command") or _short(arguments).get("name") or name
                    _update(job_id, paused=str(what)[:80], paused_at=time.time())
                began = time.time()
                editing = _edit_target(job, name, arguments)
                result, summary, ok = tools.run(
                    name, arguments, job["changes"], job.get("can_run", False),
                    open_editor=(lambda path: _update(job_id, editor_path=path)) if has_editor else None,
                    can_build=job.get("build_check", True), can_delete=job.get("can_delete", False),
                )
                if editing and ok:
                    result, summary, ok = _comment_churn(job, state, editing, result, summary)
                if running:
                    took = time.time() - began
                    until[0] += took
                    with _lock:
                        job["paused"] = ""
                        if job["phase_began"]:
                            job["phase_began"] += took
            if summary.endswith("refused"):
                refusals[key] = refusals.get(key, 0) + 1
            if not summary.endswith("refused"):
                if key == same["key"] and result == same["result"]:
                    same["row"] += 1
                    if same["row"] == 3:
                        state["loops"] = max(1, state.get("loops", 0))   # (its words picked differently from here)
                        result += ("\n\n(That's the third time running you've made this exact call and got this exact "
                                   "result. Don't make it again: act on what it shows.)")
                else:
                    same.update(key=key, result=result, row=1)
            if not ok and any(s["tool"] == name and s["arguments"] == _short(arguments) and not s["ok"] for s in job["steps"]):
                # the same call failed before: say so plainly, or a small model can try it again and again
                result += " (You tried exactly this before and it failed the same way: do something different.)"
            if name in LOOKING:
                if not soft:
                    seen.setdefault(key, result)
            elif ok:
                seen.clear()   # (it changed or ran something: looking again isn't a repeat)
                asked.clear()
                tools.forget_seen()
            if name in CHANGING and not ok:
                failed[key] = failed.get(key, 0) + 1
                if failed[key] >= 2:   # the same failed change again: its next turn without tools, to look first
                    skips.update(row=3, why="edit")
            with _lock:
                job["steps"].append({"tool": name, "arguments": _short(arguments), "summary": summary, "ok": ok})
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "name": name, "content": result})
        left = until[0] - time.time()
        if (not warned and span >= 240 and 0 < left < span / 4 and messages[-1]["role"] == "tool"
                and not state.get("wrapped")):
            # the time check (2026-11-30: a story out of time stops the run, and it couldn't see the clock): told once,
            # on the end of a tool's result, so it can finish and hand over cleanly
            warned = True
            messages[-1]["content"] += (
                f"\n\n(Time check: about {max(1, round(left / 60))} minutes of your time for this part are left. "
                + (f"Stop looking soon and write {state.get('what', 'your answer')}." if state.get("then") == "write" else
                   "Finish the change you're on, leave the files in a state that's right as far as it goes, and give "
                   "your closing answer before the time runs out: say plainly what's done and what isn't.") + ")")
            with _lock:
                job["steps"].append({"tool": "clock", "arguments": {}, "ok": True,
                                     "summary": f"told it has about {max(1, round(left / 60))} minutes left"})
        if job.get("needs_you"):
            return "asked"   # (it handed the task to the user: this part ends here)
        if not closed and (same["row"] >= 5 or (refusals and max(refusals.values()) >= 3)):
            # Stuck on one call (five times running, or refused three times): it isn't cut off, it's given one turn
            # with no tools to write its closing note, and that ends the part as finished; the checks then say whether
            # the work is good. (2026-12-01: twice in one night a part's work was done and it couldn't stop, asking for
            # one search or one grep until the breaker cut it; cut off, a plan's step stops the whole run: "6 of 8
            # steps done", the last two never started.) Taking the tools away costs Qwen one re-read of the conversation.
            closed = True
            state["close_now"] = True
            messages.append({"role": "user", "content": (
                "(You're asking for the same thing over and over, and it won't change. This part ends now: there are "
                "no tools this turn. Write your closing note: what you changed, what you checked, and anything you "
                "couldn't settle.)")})
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": "stuck on one call: no tools, asked for its closing note"})
            _update(job_id, status="thinking")
            continue
        if refusals and max(refusals.values()) >= 6:
            # one exact call refused six times, with other turns between (2026-12-01: a search for BECKY asked 55 times
            # in 8 minutes, each no-tools turn between answering "I'm stuck repeating a search, giving my closing
            # answer now" and then asking again; eight in a row never came). Its work is done or it isn't: the checks
            # say. Words like those, with files changed, count as its ending.
            said = "".join(str(x.get("content") or "") for x in messages[-12:] if x.get("role") == "assistant")
            claims = bool(re.search(r"closing (answer|note)|i('ve| have) finished|is (done|complete|in place)|"
                                    r"have (what|everything) i need|summar", said, re.I))
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": "asked for one thing six times after being refused: this part is ended"})
            _say(job_id, "\n\n*(It kept asking for the same thing after being refused six times, so this part was "
                         "ended" + (": it had said its work was done.)*\n" if claims else ".)*\n"))
            return "stop" if claims and _touched(job) else "cut"
        if same["row"] >= 8:
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True,
                                     "summary": "made the same call 8 times in a row: this part is ended, not finished"})
            _say(job_id, "\n\n*(It made the same call 8 times in a row, so this part was ended.)*\n")
            return "cut"
        if skips["row"] >= 3:
            # the breaker, stronger: three repeats skipped in a row (2026-11-28: one read the same file 19 times), or
            # the same failed change sent twice. Its next turn has no tools, so it works from what it has.
            edit = skips["why"] == "edit"
            skips.update(row=0, rest=True, why="")
            messages.append({"role": "user", "content": (
                "(That same change failed again. No tools for this turn: look at the error above: it shows the "
                "file's real lines, and the line numbers aren't part of the file. Count the spaces at the start of "
                "the line. Say exactly what old_text to use, copied from those lines, and what to change it to.)"
                if edit else
                "(You keep asking for things you already have. No looking for this turn: from what you've already "
                "seen, either say exactly what change to make and where and make it, or give your answer.)")})
            with _lock:
                job["steps"].append({"tool": "loop", "arguments": {}, "ok": True, "summary":
                                     "the same change failed twice: one turn without tools to look first" if edit else
                                     "asked for the same thing again and again: one turn without tools"})
        _update(job_id, status="thinking")
    return "cut"


def _size(messages: list[dict]) -> int:
    """About how many tokens a conversation is (its characters over 3.3: near enough for code and prose)."""
    return int(sum(len(str(x.get("content") or "")) + len(x.get("reasoning_content") or "")
                   + (len(json.dumps(x["tool_calls"])) if x.get("tool_calls") else 0) for x in messages) / 3.3)


def _make_room(job: dict, messages: list[dict]) -> bool:
    """A conversation past settings' context_tokens: its old tool results are cleared, each left as one line saying what
    it was (the newest context_keep stay whole), and its old thinking cut to its last lines. All at once, not a little
    each turn: the model's server keeps what it has read, and a change early in the conversation means reading it all
    again, so it's done rarely and makes it much shorter. (2026-11-30: a story's conversation reached 195,000 tokens in
    39 minutes; writing slowed from 40 to 24 tokens a second, and the server twice lost its place and read it all again,
    3 minutes each. SWE-agent keeps only the last 5 results whole, and did better for it.)"""
    most = int(settings.get().get("context_tokens") or 0)
    before = _size(messages)
    if not most or before < most:
        return False
    keep = max(2, int(settings.get().get("context_keep") or 8))
    results = [i for i, x in enumerate(messages) if x["role"] == "tool"]
    old = results[:-keep]
    cleared = 0
    for i in old:
        text = str(messages[i].get("content") or "")
        if len(text) <= 600 or text.startswith("(Cleared"):
            continue
        first = text.split("\n", 1)[0][:200]
        messages[i]["content"] = (f"(Cleared to save room: {messages[i].get('name', 'this tool')}'s result, "
                                  f"{len(text.splitlines())} lines. It began: {first}\nIf you need it, ask again, for "
                                  "just the part you need.)")
        cleared += 1
    last = old[-1] if old else -1
    for x in messages[:last + 1]:
        if x["role"] == "assistant" and len(x.get("reasoning_content") or "") > 1500:
            x["reasoning_content"] = "(…your earlier thinking, cut to its end)\n" + x["reasoning_content"][-1200:]
            cleared += 1
    if not cleared:
        return False
    after = _size(messages)
    with _lock:
        job["steps"].append({"tool": "room", "arguments": {}, "ok": True, "summary": (
            f"the conversation was about {before:,} tokens: old results cleared, now about {after:,}")})
    return True


LAST_TURN = ("(Those were your last turns with tools: there are none now, so don't call any. Answer with what you found. "
             "If you were changing something, say plainly what's done and what isn't.)")


CALL_START = re.compile(r"<tool_call>\s*(?:<function=|\{)|<function=[\w.\-]+>")


def _without_repeats(text: str, most: int = 2, drop=()) -> str:
    """Its thinking with each line at most twice: what it thought, without going round in circles. drop: lines (as
    _watch_loop keeps them) left out altogether: the ones it got stuck on."""
    seen, out = collections.Counter(), []
    for line in (text or "").split("\n"):
        norm = " ".join(re.findall(r"[a-z0-9]+", line.lower()))
        seen[norm] += 1
        if norm not in drop and (len(norm) < 4 or seen[norm] <= most):
            out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def _left_call(text: str) -> bool:
    """It ends on a tool call written as plain text (not one shown in a code block or `quotes`, or talked about)."""
    start = next(CALL_START.finditer(text or ""), None)
    if not start or text[: start.start()].count("```") % 2 or text[: start.start()].endswith("`"):
        return False
    body = text[start.start():].rstrip()
    return body.endswith(("</tool_call>", "</function>")) or not re.search(r"</tool_call>|</function>", body)


def _put_aside(job: dict, said: str, keep: str = "") -> None:
    """What it just wrote isn't its answer: to its thinking (as what it says before a tool call), keeping `keep`."""
    with _lock:
        if said and job["answer"].endswith(said):
            job["answer"] = job["answer"][: len(job["answer"]) - len(said)] + keep
            job["thinking"] += ("\n" if job["thinking"] else "") + said


LOOKING = {"list_files", "find_files", "read_file", "search", "finder_search", "read_notes"}
CHANGING = {"write_file", "replace_in_file", "make_runnable", "delete_file", "move_file", "restore_file"}
STUCK_LINES, STUCK_FEW = 40, 8   # this many lines with no more than so many different ones: stuck
STUCK_WORDS = re.compile(r"(.{4,60}?)\1{14,}.{0,60}$", re.S)   # the same words 15 times over, up to the end
LOOP_LINE = 40     # a thought this long or longer counts (shorter ones, "Let's see.", repeat naturally)
LOOP_TIMES = 3     # the same thought this many times: going round in circles
LOOP_TIMES_CODE = 5   # a quoted line of code this many times (it comes back while it's worked on, so later)
LOOP_RECENT = 12_000   # characters of its latest thinking kept for the second opinion (about 3,000 tokens)
NUMBERED = re.compile(r"^\s*\d+(\s{2,}|\t|[:|]\s)")   # a file's line quoted with its number ("88    bool fired")
CODE_MARKS = re.compile(r"[;{}]|&&|\|\||==|!=|<=|>=|->|::|\+\+|\+=|-=|\s=\s|^\s*(//|#(?!#+\s)|return\b)")


def _code_like(line: str) -> bool:
    """A quoted line of code, not a thought (2026-11-29: Gemma quoted the test's line 88 six times while working on
    it, and was taken for going round in circles). Code in `backticks` inside a sentence is part of the sentence."""
    if NUMBERED.match(line):
        return True
    prose = re.sub(r"`[^`]*`", " ", line)
    if CODE_MARKS.search(prose):
        return True
    letters = sum(c.isalpha() or c.isspace() for c in prose)
    return bool(prose.strip()) and letters / len(prose) < 0.75


def _watch_loop(loop: dict, lines: dict, piece: str) -> None:
    """The repeat detector: count its thinking's lines (lower case, without punctuation). A thought reaching
    LOOP_TIMES, or a quoted line of code (in ``` blocks, numbered, or code-like) reaching LOOP_TIMES_CODE, is a
    suspect: _second_opinion() then decides whether it's going round in circles (caught: cut() stops it) or getting
    somewhere (that line is cleared)."""
    loop["turn"] += piece
    loop["buffer"] += piece
    window = loop.setdefault("window", collections.deque(maxlen=2 * STUCK_LINES))
    if len(loop["buffer"]) - loop.get("looked", 0) >= 400:   # (the same words over and over, all on one line)
        loop["looked"] = len(loop["buffer"])
        if STUCK_WORDS.search(loop["buffer"][-1500:]):
            loop["caught"] = loop["stuck"] = True
    loop["recent"] = (loop.get("recent", "") + piece)[-LOOP_RECENT:]
    while "\n" in loop["buffer"]:
        line, loop["buffer"] = loop["buffer"].split("\n", 1)
        loop["looked"] = 0
        if line.strip().startswith("```"):
            loop["fence"] = not loop.get("fence")
            continue
        code = loop.get("fence") or _code_like(line)
        norm = " ".join(re.findall(r"[a-z0-9]+", line.lower()))
        if re.search(r"[a-z]{2}", norm):
            # stuck: only a few different lines, however short, in its last STUCK_LINES (2026-11-30: 2,566 times "Let me
            # stop and edit files.", too short to count as a thought). Plain enough to need no second opinion.
            window.append(norm)
            most, few = (2 * STUCK_LINES, 4) if loop.get("fence") else (STUCK_LINES, STUCK_FEW)
            if len(window) >= most and len(set(list(window)[-most:])) <= few:
                loop["caught"] = loop["stuck"] = True
        if code:   # (counted apart: the same line as prose and quoted isn't one thought three times)
            norm = "code: " + re.sub(r"^\d+ ", "", norm)
        if len(norm) >= LOOP_LINE and norm not in loop.setdefault("cleared", set()):
            lines[norm] = lines.get(norm, 0) + 1
            if lines[norm] >= (LOOP_TIMES_CODE if code else LOOP_TIMES) and not loop.get("suspect"):
                loop["suspect"] = (norm, line.strip())


def _step_line(s: dict) -> str:
    return f"- {s.get('tool')} {json.dumps(s.get('arguments') or {})[:150]}: {str(s.get('summary', ''))[:150]}"


def _loop_question(line: str, prompt: str, recent: str, steps: list[dict], began: int, checks: list[dict]) -> str:
    """What the second opinion is asked: the repeated line, the task, its earlier verdicts in this run (each with its
    reason) and what the model has done since the last one, and the end of its thinking. Its thinking runs over
    several turns, with tools used in between: without that list, a model that starts each turn by saying the task
    again looked like circles to the judge (2026-11-29, past runs: 18 of 23 called loops, most of them runs that went
    fine). With its earlier verdicts it can tell "still finding things" from "said progress, and nothing new since"
    (the user, 2026-11-29: instead of a fixed number of second opinions)."""
    judged = [c for c in checks if c.get("verdict")]
    since = steps[judged[-1]["steps_at"]:] if judged else steps[began:]   # (steps: the job's, all of them)
    earlier = "\n".join(
        f"{c['n']}. {c['minutes']} min in, {c['tokens']:,} tokens: the line \"{c['line'][:120]}\". You said "
        f"{c['verdict'].upper()}: {c.get('reason') or '(no reason)'}" for c in judged[-8:])
    done = "\n".join(_step_line(x) for x in since[-20:]) or "- (nothing)"
    return (
        "Another AI model is working on a coding task. While thinking, it has written this line again and "
        f"again:\n\n> {line[:400]}\n\nIts task (the start):\n\n{prompt[:1500]}\n\n"
        + (f"You have checked it before in this run (oldest first):\n\n{earlier}\n\n"
           f"What it has done with its tools since your last check:\n\n{done}\n\n" if judged else
           f"What it has done with its tools so far (the latest last):\n\n{done}\n\n")
        + f"The end of its thinking so far:\n\n<thinking>\n{recent}\n</thinking>\n\n"
        "Its thinking runs over several turns: between them it uses its tools (the list above) and sees what "
        "they give. Saying the task again at the start of a turn, or quoting the same code while working on it, "
        "is normal.\n\nIs it going round in circles (the same reasoning again and again with nothing new: no "
        "new facts, no new files or lines looked at, no decision coming), or making progress (each pass adds "
        "something: a new fact, a narrower cause, a new file looked at, a step towards a decision or a change)?"
        + (" Use your earlier checks: if you said it was making progress, has it found anything new since? Saying "
           "the same thing as at your last check, with nothing new, is going round in circles." if judged else "")
        + "\n\nAnswer on one line: LOOP or PROGRESS, then a colon and one short reason (what is new, or what it "
        "keeps repeating). For example: PROGRESS: it found where the speed is reset.")


def _too_early(job: dict, setting: str, least: float) -> bool:
    """Still in the first part of the task: less than the setting's share of its time limit gone (at least `least`
    minutes), so a big task gets longer before its thinking is suspected of going round in circles."""
    share = float(settings.get().get(setting) or 0)
    wait = max(least, share * float(job.get("limit") or RESCUE_MINUTES)) if share > 0 else 0
    return bool(job.get("began")) and time.time() - job["began"] < wait * 60


def _second_opinion(job_id: str, job: dict, loop: dict, lines: dict, state: dict) -> float:
    """A line of its thinking kept coming up (see _watch_loop): is it going round in circles? The line count alone
    took a model working hard on one line of code for a loop (2026-11-29), so a second model (settings' loop_judge, a
    quick one) reads its latest thinking, with its own earlier verdicts in this run, and says LOOP or PROGRESS with a
    reason. Only when that model is loaded already or fits beside the working one with headroom_gb free: else (or
    when it's off, the same model, or gives no clear answer) the line count decides, as before. At most one second
    opinion per loop_judge_gap tokens (the caller waits). Every check is kept in job["loop_checks"] (History shows
    them). LOOP: caught (cut() stops it). PROGRESS: the line is cleared and it goes on. Returns the seconds it took."""
    began = time.time()
    norm, line = loop.pop("suspect")
    loop["suspect"] = None
    s = settings.get()
    judge = s.get("loop_judge") or ""
    jm = settings.model(judge) if judge else None
    verdict, why, reason, notes = "", "", "", ""
    if not judge:
        why = "no second opinion set"
    elif jm is None:
        why = f"there's no model '{judge}' for a second opinion"
    elif judge == job["model"]:
        why = "the second-opinion model is the one working"
    elif not models.beside(judge, models.judge_headroom()):
        why = f"no room to load {jm['name']} beside it"
    else:
        _update(job_id, message=f"A thought kept coming up: asking {jm['name']} whether it's going round in "
                                "circles...")
        question = _loop_question(line, job["prompt"], loop.get("recent", ""), list(job["steps"]),
                                  loop.get("steps_began", 0), job["loop_checks"])
        # (a short think first: with none it all but guessed, on past runs: the same kind of run called both ways)
        level = s.get("loop_judge_thinking") or "off"
        most = settings.budget(jm, level) or 1000
        ends = time.time() + 120

        def ask(messages, thinking):
            out = {"text": "", "notes": "", "thought": 0}
            for kind, piece in models.stream(judge, messages, settings.template(jm, thinking), job["stop"], None,
                                             lambda: time.time() > ends or len(out["text"]) > 600
                                             or out["thought"] > most):
                if kind == "answer":
                    out["text"] += piece
                elif kind == "thinking":
                    out["notes"] += piece
                    out["thought"] += 1
                elif kind == "finish":
                    break
            return out, re.search(r"\b(LOOP|PROGRESS)\b\s*[:\-\u2013\u2014]?\s*([^\n]*)", out["text"], re.I)

        try:
            first, found = ask([{"role": "user", "content": question}], level)
            notes = first["notes"]
            if not found and first["thought"] > most and time.time() < ends:
                # its thinking ran out before it answered (past runs: 8 in 23): its notes, and the answer now
                _, found = ask([{"role": "user", "content": question + "\n\n(Your thinking so far, as notes:)\n\n"
                                 + first["notes"][-6000:] + "\n\n(Now answer on one line: LOOP or PROGRESS, a colon "
                                 "and one short reason.)"}], "off")
            if found:
                verdict = found.group(1).lower()
                reason = found.group(2).strip()[:300]
                said = "it is going round in circles" if verdict == "loop" else "it is making progress"
                why = f"{jm['name']} says {said}"
            else:
                why = f"{jm['name']} gave no clear answer"
        except models.ModelError as err:
            why = f"{jm['name']} couldn't answer ({err})"
        loop["next_check"] = state["count"] + int(s.get("loop_judge_gap") or 0)
    # with no verdict (no judge, or no clear answer) the line count decides, but not before loop_alone_after of the
    # task's time (the user, 2026-12-06: both "loops" that night were lines of code it was working on, called by the
    # count alone)
    early = not verdict and _too_early(job, "loop_alone_after", 5)
    if early:
        why += "; too early in the task for the line count alone to call it a loop"
    making = verdict == "progress" or early
    with _lock:
        job["loop_checks"].append({
            "n": len(job["loop_checks"]) + 1, "time": time.time(),
            "minutes": round((time.time() - (job["began"] or began)) / 60, 1),
            "tokens": state["count"], "steps_at": len(job["steps"]), "line": line[:300],
            "by": judge if verdict else "line count", "verdict": verdict, "early": early, "reason": reason,
            "why": why, "judge_thinking": notes[-4000:], "seconds": round(time.time() - began, 1)})
        job["steps"].append({"tool": "loop_check", "arguments": {"line": line[:200]}, "ok": making,
                             "summary": f"{'carrying on' if early else 'making progress' if making else 'going round in circles'}: {why}"
                                        + (f" ({reason})" if reason else "")})
    if early:
        lines.pop(norm, None)   # (it may still come back: counted again from nothing)
        _update(job_id, message=f"A thought kept coming up, but {why}. It carries on.")
    elif making:
        loop["cleared"].add(norm)
        lines.pop(norm, None)
        _update(job_id, message=f"A thought kept coming up, but {why}" + (f": {reason}" if reason else "")
                                + ". It carries on.")
    else:
        loop["caught"] = True
    return time.time() - began


def _conversation(conv_id: str) -> list[dict]:
    """The conversation so far as questions and answers (not the files looked at on the way: it can look again),
    leaving out questions that got no answer (failed, or stopped before a word), so it goes question, answer..."""
    messages = []
    for m in history.get(conv_id)["messages"]:
        if m["role"] == "assistant" and (m.get("status") == "failed" or not m["content"]):
            if messages and messages[-1]["role"] == "user":
                messages.pop()
            continue
        if m["role"] == "user" and messages and messages[-1]["role"] == "user":
            messages.pop()  # a question left with no answer at all (the server stopped mid-answer)
        messages.append({"role": m["role"], "content": m["content"]})
    return messages


def _short(arguments: str) -> dict:
    """A tool call's arguments, for the page."""
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
        return {k: (v if len(str(v)) <= 200 else str(v)[:197] + "...") for k, v in args.items()}
    except (ValueError, TypeError):
        return {"raw": str(arguments)[:200]}


def _save_answer(job: dict, status: str, error: str = ""):
    m = settings.model(job["model"]) or {}
    if job["on_done"]:  # a bulk item: its run keeps the result
        try:
            job["on_done"](job, status, error)
        except Exception:
            traceback.print_exc()
        return
    history.add(job["conversation"], {
        "role": "assistant", "content": job["answer"] or error, "thinking": job["thinking"], "status": status,
        "steps": job["steps"], "thinking_level": job["thinking_level"], "can_edit": job["can_edit"],
        "changes": job["changes"].summary() if job["changes"] else [],
        "model": job["model"], "model_name": m.get("name", job["model"]), "seconds": job["seconds"],
        "tokens": job["tokens"], "per_second": job["per_second"], "time": time.time(),
        **({"plan": job["plan"]} if job["plan"] else {}),
        **({"research_model": job["research_model"]} if job.get("research_model") else {}),
        **({"final_check": job["final_check"]} if job.get("final_check") else {}),
        **({"loop_checks": job["loop_checks"]} if job.get("loop_checks") else {}),
    })


def _forget_old():
    with _lock:
        finished = [k for k, j in _jobs.items() if j["status"] not in ACTIVE]
        for key in finished[:-KEEP]:
            del _jobs[key]
