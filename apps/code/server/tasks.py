"""The Task queue tab: a list of different tasks, each its own question with its own settings (the Ask tab's: model,
thinking, time limit, work folder, a new worktree, can change files, can run commands), done one after another.

Go starts the first task still to do; when its answer is finished the next one starts, until none are left or you
press Stop. Each task is an ordinary Ask question (asking.start), so it gets its own conversation in History, the
time-limit rule (jobs.py) and its plan box, and opens on the Ask tab like any other.

The list is kept in task-queue/tasks.json (git-ignored), saved on every change. A task that was going when Code AI
stopped shows as stopped; Go starts it again.

A task's state: queued (to do), running, done, failed (it couldn't start, or the answer failed), stopped, or hold
(needs you: it stopped to ask, changed what a test checks, or its final check still fails after its fix turns; its
work is kept, and the queue goes on to the next task).
"""

import json
import threading
import time
import uuid

from . import asking, history, jobs, models, settings, worktrees

FIELDS = {"prompt": "", "model": "", "thinking": "", "limit_minutes": 20, "folder": "", "worktree": False,
          "worktree_name": "", "can_edit": True, "can_run": True, "plan_first": False, "build_check": True,
          "plan_minutes": 8, "research_model": "", "one_conversation": False,
          "research_thinking": "", "story_minutes": 0, "continues": ""}
DEFAULT_THINKING = "medium"   # the user, 2026-11-28: tasks run unattended, so thinking has a budget unless one says
EDITABLE = ("queued", "stopped", "failed", "hold")

_lock = threading.RLock()
_tasks: list[dict] = []
_loaded = False
_runner = {"thread": None, "stop": False, "current": None}


class TaskError(Exception):
    pass


def _path():
    return settings.folder("tasks_dir") / "tasks.json"


def _load():
    global _loaded
    if _loaded:
        return
    try:
        _tasks[:] = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _tasks[:] = []
    for t in _tasks:
        t.setdefault("story_minutes", settings.story_minutes())   # (added before there was one)
        if t["state"] == "running":
            t.update(state="stopped", message="Code AI stopped while it was working on this.")
    _loaded = True


def _save():
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_tasks, indent=1), encoding="utf-8")
    tmp.replace(path)


def _clean(data: dict) -> dict:
    out = {}
    for key, default in FIELDS.items():
        value = data.get(key, default)
        out[key] = type(default)(value) if value is not None else default
    out["prompt"] = out["prompt"].strip()
    if not out["prompt"]:
        raise TaskError("Write the task first.")
    out["limit_minutes"] = max(1, min(int(out["limit_minutes"] or 20), 240))
    out["plan_minutes"] = max(0, min(int(out["plan_minutes"] or 0), 240))   # (0: a plan over the limit gets the limit)
    out["story_minutes"] = settings.story_minutes(out["story_minutes"])
    if not out["thinking"]:
        m = settings.model(out["model"]) or (settings.models() or [{}])[0]
        if DEFAULT_THINKING in m.get("thinking", []):
            out["thinking"] = DEFAULT_THINKING
    if out["worktree"] and not out["worktree_name"].strip():
        # (no name: one from the prompt, worked out now so the list shows which worktree it'll use)
        out["worktree_name"] = worktrees.slug(out["prompt"])
    out["worktree_name"] = worktrees.slug(out["worktree_name"], words=8) if out["worktree"] else ""
    if out["worktree"] and not out["folder"]:
        raise TaskError("Pick a work folder for the worktree to be made from.")
    if out["continues"]:
        # (Continue, the user, 2026-12-02: the next turn of an earlier task's conversation, in its folder as it is, on
        # top of its changes: never a new worktree)
        if history.get(out["continues"]) is None:
            raise TaskError("The task it carries on from is gone from History, so it can't carry on.")
        if not out["folder"]:
            raise TaskError("The task it carries on from had no work folder.")
        out.update(worktree=False, worktree_name="", research_model="", one_conversation=False, research_thinking="")
    return out


def _find(task_id: str) -> dict:
    found = next((t for t in _tasks if t["id"] == task_id), None)
    if found is None:
        raise TaskError("That task isn't in the list any more.")
    return found


def as_json(task: dict) -> dict:
    """A task as JSON: its settings (what POST /api/tasks takes, so it can be added again as it is) and how it went."""
    made = task.get("worktree_made") or {}
    took = (task["finished"] - task["started"]) / 60 if task.get("finished") and task.get("started") else None
    return {
        **{k: task[k] for k in FIELDS},
        "result": {
            "id": task["id"], "state": task["state"], "message": task.get("message", ""),
            "worktree": {"path": made.get("path"), "branch": made.get("branch"),
                         "existing": made.get("existing", False)} if made else None,
            "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(task["started"])) if task.get("started") else None,
            "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(task["finished"])) if task.get("finished") else None,
            "minutes": round(took, 1) if took is not None else None,
            "final_check": task.get("final_check"),
            "picked_up": {"start_at": task["resume"]["start_at"], "stories": len(task["resume"]["stories"]),
                          "from": task["resume"].get("from", "")} if task.get("resume") else None,
        },
    }


def listing() -> dict:
    """Every task, in order; a running one with its answer's status and plan (jobs.status)."""
    with _lock:
        _load()
        out = []
        for t in _tasks:
            item = dict(t)
            if t["state"] == "running" and t.get("job"):
                st = jobs.status(t["job"]) or {}
                item["live"] = {"status": st.get("status"), "plan": st.get("plan"), "seconds": st.get("seconds")}
            out.append(item)
        return {"tasks": out, "running": _running(), "current": _runner["current"], "start_at": start_at()}


# ---------- Go +: the queue started later (the user, 2026-12-10: "choose how many hours to delay before a start") ----
# The time is kept in task-queue/start-at.json, so a restart of Code AI waits on for it (resume_later). At that time
# the queue starts as Go's Start anyway does: nobody is there to answer the memory pop-up, so the loop check's judge
# loads only if it fits. Go, or Cancel on the page, drops it; a time missed by more than LATE_LIMIT while Code AI was
# off is dropped too, rather than starting the queue as a surprise.
LATE_LIMIT = 60 * 60   # s
_later = {"thread": None}


def _later_path():
    return settings.folder("tasks_dir") / "start-at.json"


def start_at() -> float | None:
    """When Go + starts the queue (seconds since 1970), or None."""
    try:
        return float(json.loads(_later_path().read_text(encoding="utf-8"))["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def go_later(hours: float) -> dict:
    """Start the queue this many hours from now (Go +)."""
    hours = float(hours)
    if not 0 < hours <= 48:
        raise TaskError("Pick between a few minutes and 48 hours.")
    with _lock:
        _load()
        if not any(_is_next(t) for t in _tasks):
            raise TaskError("Nothing to do: every task is done or unticked.")
        _later_path().write_text(json.dumps({"at": time.time() + hours * 3600}), encoding="utf-8")
    _wait_later()
    return listing()


def cancel_later() -> dict:
    _later_path().unlink(missing_ok=True)
    return listing()


def resume_later() -> None:
    """At Code AI's start: wait on for a start time set before it stopped (dropped if long missed)."""
    at = start_at()
    if at is not None and time.time() - at > LATE_LIMIT:
        cancel_later()
    elif at is not None:
        _wait_later()


def _wait_later() -> None:
    with _lock:
        if _later["thread"] is None or not _later["thread"].is_alive():
            _later["thread"] = threading.Thread(target=_later_loop, daemon=True)
            _later["thread"].start()


def _later_loop() -> None:
    while True:
        at = start_at()
        if at is None:
            return
        if time.time() >= at:
            _later_path().unlink(missing_ok=True)
            try:
                go(force=True)
            except TaskError:
                pass   # (nothing left to do by then)
            return
        time.sleep(15)


def add(data: dict) -> dict:
    with _lock:
        _load()
        task = {"id": uuid.uuid4().hex[:12], **_clean(data), "state": "queued", "added": time.time(),
                "job": "", "conversation": "", "worktree_made": None, "message": "", "started": None,
                "finished": None}
        _tasks.append(task)
        _save()
        return task


def edit(task_id: str, data: dict) -> dict:
    with _lock:
        _load()
        task = _find(task_id)
        if task["state"] == "running":
            raise TaskError("It's working on that task: Stop it first to change it.")
        if task["state"] == "done":   # (a finished one, changed: back in the list as a fresh run, as Run again does)
            task.update(job="", conversation="", worktree_made=None, started=None, finished=None, final_check=None,
                        resume=None)
        task.update(_clean(data), state="queued", message="")
        _save()
        return task


def remove(task_id: str) -> None:
    with _lock:
        _load()
        task = _find(task_id)
        if task["state"] == "running":
            raise TaskError("It's working on that task: Stop first.")
        _tasks.remove(task)
        _save()


def _is_next(task: dict) -> bool:
    """To do, and ticked to run: Go works through these, in order."""
    return task["state"] == "queued" and not task.get("skip")


def set_skip(task_id: str, skip: bool) -> dict:
    """Untick a task (the user, 2026-12-07: a checkbox on each row): Go passes it by and it stays in the list to
    do, for a later Go once it's ticked again. Lets Go run just two or three at a time."""
    with _lock:
        _load()
        task = _find(task_id)
        task["skip"] = bool(skip)
        _save()
        return task


def move(task_id: str, step: int) -> None:
    """Up (-1) or down (+1) the list."""
    with _lock:
        _load()
        task = _find(task_id)
        i = _tasks.index(task)
        j = max(0, min(len(_tasks) - 1, i + step))
        _tasks.insert(j, _tasks.pop(i))
        _save()


def again(task_id: str) -> dict:
    """A finished (done, failed or stopped) task back in the list to do, as a fresh question."""
    with _lock:
        _load()
        task = _find(task_id)
        if task["state"] == "running":
            raise TaskError("It's still working on that task.")
        task.update(state="queued", job="", conversation="", worktree_made=None, message="", started=None,
                    finished=None, final_check=None, resume=None)   # (from the start: its research again too)
        _save()
        return task


def _last_plan(conv_id: str) -> tuple[dict | None, str, list]:
    """A conversation's last answer's stories plan (kind "stories", with steps), that answer's text, and the files it
    changed."""
    conv = history.get(conv_id) if conv_id else None
    for msg in reversed((conv or {}).get("messages", [])):
        plan = msg.get("plan") if msg.get("role") == "assistant" else None
        if plan and plan.get("kind") == "stories" and plan.get("steps"):
            return plan, msg.get("content") or "", msg.get("changes") or []
    return None, "", []


WORK_HEAD = "\n---\n**Work ("   # (jobs._split: where an answer's research ends and the stories' work begins)


def _research_part(answer: str) -> str:
    """An answer's research: its stories as written, without the work that followed (each story's report, the
    final check). (2026-11-29: the last story ran on to the answer's end, so a pick-up's story 8 carried the earlier
    run's failures and final check, and the model would have read them as its story.)"""
    return (answer or "").split(WORK_HEAD, 1)[0]


def _clean_detail(detail: str) -> str:
    """A story's text without anything of a run after it (picked up from a run that carried one in already)."""
    for cut in (WORK_HEAD, "\n---\n**Final check", "\n**Final check"):
        detail = (detail or "").split(cut, 1)[0]
    return detail.strip()


def stories_of(task_id: str) -> dict:
    """A finished task's stories from its last run, to pick it up from: {stories: [{title, detail, state}], size,
    suggested start (the first not done)}."""
    with _lock:
        _load()
        task = _find(task_id)
        plan, answer, _ = _last_plan(task.get("conversation", ""))
    if plan is None:
        raise TaskError("Its last run has no stories to pick up from (it had no research, or it stopped first).")
    steps = plan["steps"]
    # (runs before 2026-11-29 kept only a story's first 2,000 characters: the whole one, from the research's answer)
    written = {x["title"]: _clean_detail(x["detail"]) for x in jobs._read_stories(_research_part(answer))}
    for x in steps:
        x["detail"] = _clean_detail(x.get("detail", ""))
        if len(written.get(x.get("text"), "")) > len(x["detail"]):
            x.update(detail=written[x["text"]])
    first = next((k for k, x in enumerate(steps, 1) if x.get("state") != "done"), len(steps))
    return {"stories": [{"title": x.get("text", ""), "detail": x.get("detail", ""), "state": x.get("state", "")}
                        for x in steps], "size": plan.get("size", ""), "start_at": first,
            "worktree_there": _worktree_there(task)}


def _worktree_there(task: dict) -> bool:
    made = task.get("worktree_made") or {}
    import os
    return not task.get("worktree") or bool(made.get("path") and os.path.isdir(made["path"]))


def pickup(task_id: str, data: dict) -> dict:
    """Put a finished task back in the list, to carry on from its earlier research: data's stories (as given:
    the user may have changed them), from story start_at on, in the same worktree. No new research. Settings in data
    (model, thinking, story_minutes) replace the task's. It waits for Go."""
    with _lock:
        _load()
        task = _find(task_id)
        if task["state"] in ("running", "queued"):
            raise TaskError("Pick up a task that has finished, failed or stopped.")
        plan, answer, changes = _last_plan(task.get("conversation", ""))
        stories = []
        for x in data.get("stories") or []:
            title = str(x.get("title") or "").strip()
            detail = _clean_detail(str(x.get("detail") or ""))
            if title or detail:
                stories.append({"title": title or detail.split("\n", 1)[0][:80], "detail": detail})
        if not stories:
            raise TaskError("Keep at least one story.")
        if len(stories) > jobs.MAX_STORIES:
            raise TaskError(f"At most {jobs.MAX_STORIES} stories.")
        start = max(1, min(int(data.get("start_at") or 1), len(stories)))
        if start > 1 and not _worktree_there(task):
            raise TaskError("Its worktree is gone, so the earlier stories' changes are too: start at story 1.")
        old = (plan or {}).get("steps") or []
        said = jobs.story_sections(answer)
        notes = {}
        for k in range(1, start):   # (the stories before start: what each said it did, for the ones after)
            step = old[k - 1] if k <= len(old) else {}
            notes[str(k)] = step.get("note") or jobs._tail(said.get(k, ""), 2000)
        before = ""
        step = old[start - 1] if start <= len(old) else {}
        if step.get("state") in ("failed", "out of time", "stopped", "needs you"):   # (what went wrong there last time)
            before = step.get("report") or ("It was stopped or cut off partway. The end of what it said:\n"
                                            + jobs._tail(said.get(start, ""), 2500))
            files = sorted({c.get("path", "") for c in changes if c.get("path")})
            if files:
                before += "\nFiles that run changed (all its stories): " + ", ".join(files)
        changed = {k: data[k] for k in ("model", "thinking", "story_minutes") if data.get(k) not in (None, "")}
        merged = _clean({**{k: task[k] for k in FIELDS}, **changed})
        task.update(merged, state="queued", job="", conversation="", worktree_made=task.get("worktree_made"),
                    message="", started=None, finished=None, final_check=None,
                    resume={"stories": stories, "start_at": start, "notes": notes, "before": before,
                            "size": (plan or {}).get("size", ""), "from": task.get("conversation", "")})
        _save()
        return task


def _running() -> bool:
    thread = _runner["thread"]
    return thread is not None and thread.is_alive()


def go(force: bool = False) -> dict:
    """Start working through the tasks. First the loop check's judge: if it can't be in memory beside a queued task's
    model (room_for), nothing starts and the listing comes back with "room" saying why, for the page's pop-up (or
    codeai_tasks_go's answer) to ask; force: start anyway (its loop checks then go by the line count alone)."""
    with _lock:
        _load()
        queued = [t for t in _tasks if _is_next(t)]
        if not queued:
            raise TaskError("Nothing to do: every task is done or unticked (Run again puts one back).")
        if _running():
            return listing()
    _later_path().unlink(missing_ok=True)   # (Go now: a later start is no longer wanted)
    room = None if force else _judge_room(queued)
    if room and not room["fits"]:
        return {**listing(), "room": room}
    with _lock:
        if not _running():
            _runner["stop"] = False
            _runner["thread"] = threading.Thread(target=_run, daemon=True)
            _runner["thread"].start()
    return listing()


def _judge() -> str:
    judge = str(settings.get().get("loop_judge") or "")
    return judge if settings.model(judge) else ""


def _worker(task: dict) -> str:
    return task.get("model") or (settings.models() or [{}])[0].get("id", "")


def _judge_room(queued: list[dict]) -> dict | None:
    """The first queued task's model (or research model) that the judge won't fit beside, with the numbers
    (models.room_for, and "worker" and "judge" by name); else the last fit checked; None when there's no judge or
    every task's model is the judge."""
    judge = _judge()
    last = None
    for model_id in dict.fromkeys(m for t in queued for m in (t.get("research_model"), _worker(t)) if m):
        if not judge or model_id == judge:
            continue
        last = {**models.room_for([model_id, judge], models.judge_headroom()),
                "worker": settings.model(model_id)["name"],
                "judge": settings.model(judge)["name"]}
        if not last["fits"]:
            return last
    return last


def _load_judge(task_id: str, worker: str, judge: str) -> None:
    """Once the task's model has loaded, the judge beside it (models.beside: only if it fits), so it's there when
    a loop check comes instead of being loaded then. Gives up when the queue moves on or stops."""
    while _runner["current"] == task_id and not _runner["stop"]:
        if models.is_ready(worker):
            models.beside(judge, models.judge_headroom())
            return
        time.sleep(2)


def stop() -> dict:
    """Stop the task being worked on, and don't start the next."""
    with _lock:
        _runner["stop"] = True
        current = next((t for t in _tasks if t["id"] == _runner["current"]), None)
        if current and current.get("job"):
            jobs.remove(current["job"])
    return listing()


def _run():
    judge = _judge()
    models.hold_judge(judge)
    try:
        _work_through(judge)
    finally:
        models.hold_judge(None)


def _work_through(judge: str):
    while True:
        with _lock:
            if _runner["stop"]:
                break
            task = next((t for t in _tasks if _is_next(t)), None)
            if task is None:
                break
            _runner["current"] = task["id"]
            task.update(state="running", started=time.time(), message="")
            _save()
        try:
            started = asking.start(task["prompt"], task["model"], task["thinking"], task["can_edit"], task["folder"],
                                   task["can_run"], task["limit_minutes"], task["worktree"],
                                   conversation=task.get("continues", ""),
                                   worktree_name=task.get("worktree_name", ""), plan_first=task.get("plan_first", False),
                                   build_check=task.get("build_check", True),
                                   plan_minutes=task.get("plan_minutes", 8),
                                   research_model=task.get("research_model", ""),
                                   one_conversation=task.get("one_conversation", False),
                                   research_thinking=task.get("research_thinking", ""),
                                   resume=task.get("resume"), story_minutes=task.get("story_minutes", 0))
        except asking.AskError as err:
            with _lock:
                task.update(state="failed", message=str(err), finished=time.time())
                _save()
            continue
        with _lock:
            task.update(job=started["job"], conversation=started["conversation"], worktree_made=started["worktree"])
            _save()
        worker = _worker(task)
        if judge and worker != judge:
            threading.Thread(target=_load_judge, args=(task["id"], worker, judge), daemon=True).start()
        final = {}
        while True:   # wait for its answer to finish
            final = jobs.status(started["job"]) or {"status": "done"}
            if final["status"] not in jobs.ACTIVE:
                break
            time.sleep(2)
        with _lock:
            state = {"done": "done", "stopped": "stopped"}.get(final["status"], "failed")
            if state == "done" and final.get("hold"):
                state = "hold"   # (finished, but it's the user's to look at: jobs._answer says why)
            task.update(state=state, message=final.get("message", ""), finished=time.time(),
                        final_check=final.get("final_check"))
            if state == "stopped":
                # (the user, 2026-12-07: a task stopped by its own Stop, on the Ask page or anywhere, stops the whole
                # queue, as the queue's Stop does: the next task doesn't start until Go)
                _runner["stop"] = True
            _save()
        try:   # the finished task, as JSON, kept with its conversation (History shows it)
            history.set_field(task["conversation"], "task", as_json(task))
        except (OSError, ValueError, KeyError):
            pass
    with _lock:
        _runner["current"] = None
