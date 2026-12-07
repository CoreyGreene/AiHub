"""CodeAi's MCP connector: lets Claude (or Codex, or any MCP client) send questions to the local models.

It's a small program the client starts itself and talks to over stdin/stdout (MCP's "stdio" kind), and all it does
is call CodeAi's own API through AiHub (http://localhost:8000/code, or CODEAI_URL). If CodeAi isn't running, it asks
AiHub to start it and waits. Claude's questions go
in the same queue as yours, show "Claude asked" on the page, and are kept in History.

Hand-rolled on purpose (no packages to install): MCP over stdio is JSON-RPC 2.0, one message per line.

    Tools: codeai_ask, codeai_result, codeai_queue, codeai_stop, codeai_models, codeai_history,
           codeai_bulk_start, codeai_bulk_status, codeai_bulk_stop,
           codeai_task_add, codeai_tasks, codeai_tasks_go, codeai_tasks_stop, codeai_task_remove,
           codeai_task_stories, codeai_task_pickup (the Task queue tab)
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("CODEAI_URL", "http://localhost:8000/code").rstrip("/")
HUB = BASE.rsplit("/", 1)[0]  # AiHub, which starts CodeAi when it isn't running
PROTOCOL = "2025-06-18"
DONE = ("done", "stopped", "failed")
MAX_WAIT = 600  # longest one codeai_result call waits for an answer, in seconds


class ApiError(Exception):
    pass


def _send(method: str, path: str, body: dict | None = None, url: str = ""):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request((url or BASE) + path, data, {"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _start_codeai() -> None:
    """Ask AiHub to start CodeAi, then wait (up to 2 minutes) until it answers."""
    _send("POST", "/hub/api/apps/code/start", url=HUB)
    for _ in range(120):
        time.sleep(1)
        state = next(a["state"] for a in _send("GET", "/hub/api/status", url=HUB)["apps"] if a["id"] == "code")
        if state == "running":
            return
        if state != "starting":
            raise ApiError(f"CodeAi didn't start ({state}). The user can see why on the AI Hub page ({HUB}).")
    raise ApiError("CodeAi took too long to start.")


def api(method: str, path: str, body: dict | None = None):
    for attempt in (1, 2):
        try:
            return _send(method, path, body)
        except urllib.error.HTTPError as err:
            if err.code == 503 and attempt == 1:  # AiHub is up but CodeAi isn't: start it, then try again
                _start_codeai()
                continue
            try:
                detail = json.load(err).get("detail")
            except ValueError:
                detail = None
            raise ApiError(detail or f"CodeAi answered {err.code}.")
        except (urllib.error.URLError, OSError):
            raise ApiError(f"AI Hub isn't running at {HUB}. Ask the user to start it: python3 start.py in the Ai-Hub folder.")


# ---------- what Claude sees ----------

def describe_job(job_id: str, j: dict) -> str:
    """A job's state as text for Claude: the answer when it's done, else where it's got to."""
    status = j["status"]
    lines = [f"job: {job_id}", f"conversation: {j['conversation']}", f"model: {j['model']}", f"status: {status}"]
    if j.get("steps"):
        lines.append("looked at: " + "; ".join(f"{s['tool']} {json.dumps(s['arguments'])} -> {s['summary']}" for s in j["steps"]))
    if j.get("changes"):
        lines.append("changed files: " + ", ".join(f["path"] + ("" if f["existed"] else " (new)") for f in j["changes"])
                     + "  (backed up; the user can Undo them on the CodeAi page)")
    if status == "waiting":
        lines.append(f"{j.get('ahead', 0)} question(s) ahead of it in the queue.")
    if status in DONE:
        lines.append(f"took {j['seconds']} s at {j['per_second']} tokens/s")
        if j.get("message"):
            lines.append(j["message"])
        lines.append("\nanswer:\n" + (j["answer"] or "(no answer)"))
    else:
        lines.append(f"\nNot finished: call codeai_result with job {job_id} again (written so far: {len(j['answer'])} characters).")
    return "\n".join(lines)


def wait_for(job_id: str, seconds: float) -> str:
    deadline = time.time() + min(max(seconds, 0), MAX_WAIT)
    while True:
        j = api("GET", f"/api/jobs/{job_id}")
        if j["status"] in DONE or time.time() >= deadline:
            return describe_job(job_id, j)
        time.sleep(1)


def ask(prompt: str, model: str = "", thinking: str = "", conversation: str = "", wait_seconds: float = 0,
        can_change_files: bool = False) -> str:
    started = api("POST", "/api/ask", {"prompt": prompt, "model": model, "thinking": thinking,
                                       "conversation": conversation, "source": "claude",
                                       "can_edit": bool(can_change_files)})
    if wait_seconds:
        return wait_for(started["job"], wait_seconds)
    return (f"Queued. job: {started['job']}\nconversation: {started['conversation']}\n"
            "Get the answer with codeai_result (it can wait for it). Ask follow-ups with this conversation id.")


def result(job: str, wait_seconds: float = 120) -> str:
    return wait_for(job, wait_seconds)


def queue() -> str:
    jobs = api("GET", "/api/queue")
    if not jobs:
        return "The queue is empty."
    return "\n".join(f"{j['id']}  {j['status']}  {j['model']}  asked by {j['source']}: {j['prompt'][:100]}" for j in jobs)


def stop(job: str) -> str:
    api("DELETE", f"/api/queue/{job}")
    return f"Stopped {job}. What it wrote so far is kept."


def models() -> str:
    data = api("GET", "/api/models")
    lines = []
    for m in data["models"]:
        levels = ", ".join(t["id"] for t in m["thinking"]) or "none"
        lines.append(f"{m['id']}: {m['name']} ({m['note']}) thinking: {levels}" + ("  [default]" if m["id"] == data["default"] else ""))
    lines.append("\nFolders the models can read: " + ", ".join(f["path"] for f in data.get("folders", [])))
    return "\n".join(lines)


def history(conversation: str = "") -> str:
    if not conversation:
        convs = api("GET", "/api/history")[:30]
        return "\n".join(f"{c['id']}  {c['model']}  {c['questions']} question(s): {c['title']}" for c in convs) or "No conversations yet."
    conv = api("GET", f"/api/history/{conversation}")
    parts = [f"# {conv['title']}"]
    for m in conv["messages"]:
        who = ("Claude" if m.get("from") == "claude" else "User") if m["role"] == "user" else m.get("model_name", "Model")
        parts.append(f"\n## {who}\n{m['content']}")
    return "\n".join(parts)


def bulk_start(file, folder: str = "", model: str = "", thinking: str = "", can_change_files: bool | None = None,
               name: str = "", output: str = "") -> str:
    if isinstance(file, str):  # a path to a bulk file on this Mac
        path = Path(file).expanduser()
        try:
            file = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise ApiError(f"Can't read the bulk file {path}: {err}")
    run = api("POST", "/api/bulk", {"file": file, "folder": folder, "model": model, "thinking": thinking,
                                    "can_change_files": can_change_files, "name": name, "output": output,
                                    "source": "claude"})
    return (f"Started bulk run {run['id']}: {run['name']}, {run['total']} items, in {run['folder']}.\n"
            "Each item is asked on its own with a fresh memory. Follow it with codeai_bulk_status; the user can watch "
            f"it on the CodeAi page (Bulk tab, {BASE}/#bulk/{run['id']}).")


def bulk_status(run: str = "", wait_seconds: float = 0, show: str = "problems") -> str:
    if not run:
        runs = api("GET", "/api/bulk")
        listing = "\n".join(f"{r['id']}  {r['status']}  {r['name']}  {json.dumps(r['counts'])}" for r in runs[:20])
        return f"Runs (newest first):\n{listing or '(none yet)'}"
    deadline = time.time() + min(max(wait_seconds, 0), MAX_WAIT)
    while True:
        r = api("GET", f"/api/bulk/{run}")
        if r["status"] not in ("running", "stopping") or time.time() >= deadline:
            break
        time.sleep(3)
    counts = {}
    for i in r["items"]:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    lines = [f"run {r['id']}: {r['name']}", f"status: {r['status']}", f"items: {json.dumps(counts)} of {len(r['items'])}",
             f"time so far: {round(r['seconds'])} s"]
    picked = [i for i in r["items"] if show == "all" or (show == "problems" and i["status"] in
                                                          ("failed", "unchanged", "error", "stopped"))
              or (show == "problems" and (i.get("review") or "").startswith(("No PASS", "Not reviewed")))]
    for i in picked[:100]:
        lines.append(f"\n#{i['n']} {i['status']}: {json.dumps(i['fields'])}\n  check: {i['check']}\n  review: {i.get('review', '')}\n  model said: "
                     + (i["answer"] or "").strip().replace("\n", " ")[:400])
    return "\n".join(lines)


def bulk_stop(run: str) -> str:
    r = api("POST", f"/api/bulk/{run}/stop")
    return f"Run {run} is {r['status']}. Done items stay done; Carry on (on the page) picks it up again."


def saved_list() -> str:
    bulks, pipes = api("GET", "/api/saved/bulk"), api("GET", "/api/saved/pipeline")
    b = "\n".join(f"- {x['id']}: {x['name']} ({x['items']} items)" for x in bulks) or "(none)"
    p = "\n".join(f"- {x['id']}: {x['name']}: " + " -> ".join(x["steps"]) for x in pipes) or "(none)"
    return f"Saved bulk files:\n{b}\n\nSaved pipelines:\n{p}"


def pipeline_start(pipeline: str, input: str, output: str, model: str = "", thinking: str = "") -> str:
    r = api("POST", "/api/pipelines", {"pipeline": pipeline, "input": input, "output": output, "model": model,
                                       "thinking": thinking, "source": "claude"})
    return (f"Started pipeline run {r['id']}: {r['name']}, {len(r['steps'])} steps, from {r['input']} (the originals "
            f"aren't touched). Follow it with codeai_pipeline_status; the user can watch it at {BASE}/#pipelines/{r['id']}.")


def pipeline_status(run: str = "", wait_seconds: float = 0) -> str:
    if not run:
        runs = api("GET", "/api/pipelines")
        return "Pipeline runs (newest first):\n" + ("\n".join(
            f"{r['id']}  {r['status']}  {r['name']}  step {r['current']} of {len(r['steps'])}" for r in runs[:20]) or "(none)")
    deadline = time.time() + min(max(wait_seconds, 0), MAX_WAIT)
    while True:
        r = api("GET", f"/api/pipelines/{run}")
        if r["status"] != "running" or time.time() >= deadline:
            break
        time.sleep(5)
    lines = [f"pipeline run {r['id']}: {r['name']}", f"status: {r['status']}" + (f" ({r['error']})" if r["error"] else "")]
    for s in r["steps"]:
        lines.append(f"{s['n']}. {s['name']}: {s.get('run_status') or s['status']} {json.dumps(s.get('counts', {}))}, "
                     f"bulk run {s.get('run') or '-'}, changed files in {s['output']} ({s.get('copied', 0)})")
    return "\n".join(lines)


# ---------- the Task queue tab: tasks for the local models, done one after another ----------

def _task_line(n: int, t: dict) -> str:
    line = f"{n}. [{t['state']}] {t['id']}: {t['prompt'].splitlines()[0][:100]}"
    where = (t.get("worktree_made") or {}).get("path") or t.get("folder") or "all folders"
    takes = f"{t.get('story_minutes')} min a story" if t.get("research_model") or t.get("resume") else f"{t['limit_minutes']} min"
    line += f"\n   {t.get('model') or 'default model'}, {takes}, {where}"
    if t.get("worktree") and not t.get("worktree_made"):
        line += f" -> worktree \"{t.get('worktree_name', '')}\" when it starts"
    if t.get("continues"):
        line += "\n   carries on from an earlier task (its conversation and changes)"
    if t.get("resume"):
        line += f"\n   picked up from earlier research: story {t['resume']['start_at']} of {len(t['resume']['stories'])}"
    live = t.get("live") or {}
    plan = live.get("plan")
    if plan and plan.get("steps"):
        done = sum(1 for x in plan["steps"] if x["state"] == "done")
        line += f"\n   plan: {done} of {len(plan['steps'])} steps done ({plan['phase']})"
    if t.get("conversation"):
        line += f"\n   conversation: {t['conversation']} (codeai_history shows it)"
    if t.get("final_check"):   # (Code AI's own build and tests once it finished)
        fc = t["final_check"]
        line += ("\n   Final check " + ("passed: " if fc.get("passed") else "FAILED: ")
                 + ", ".join(f"{r['name']} {'ok' if r['passed'] else 'failed'}" for r in fc.get("results", [])))
    if t.get("message"):
        line += f"\n   {t['message']}"
    return line


def task_add(prompt: str, folder: str = "", worktree: bool = False, name: str = "", model: str = "", thinking: str = "",
             limit_minutes: float = 20, can_change_files: bool = True, can_run: bool = True, start: bool = False,
             plan_first: bool = False, build_check: bool = True, plan_minutes: float = 8,
             research_model: str = "", one_conversation: bool = False, research_thinking: str = "",
             story_minutes: float = 0, continue_task: str = "") -> str:
    if continue_task:
        # (carry on from a finished task: its conversation, in its folder as it is, with its settings unless given)
        earlier = next((t for t in api("GET", "/api/tasks")["tasks"] if t["id"] == continue_task), None)
        if earlier is None or not earlier.get("conversation"):
            return f"There's no finished task {continue_task} to carry on from (codeai_tasks lists them)."
        made = earlier.get("worktree_made") or {}
        body = {"prompt": prompt, "continues": earlier["conversation"], "folder": made.get("path") or earlier["folder"],
                "worktree": False, "model": model or earlier["model"], "thinking": thinking or earlier["thinking"],
                "limit_minutes": limit_minutes if limit_minutes != 20 else earlier["limit_minutes"],
                "build_check": bool(build_check), "can_edit": bool(can_change_files), "can_run": bool(can_run),
                "plan_first": bool(plan_first), "plan_minutes": plan_minutes}
        t = api("POST", "/api/tasks", body)
        out = (f"Added task {t['id']}: it carries on from task {continue_task} in {t['folder']}, on top of its changes, "
               "with its conversation.")
        if start:
            api("POST", "/api/tasks-go")
            return out + " The queue is working through its tasks."
        return out + " It waits there until the queue is started (codeai_tasks_go, or Go on the page)."
    body = {"story_minutes": story_minutes, "prompt": prompt, "folder": str(Path(folder).expanduser()) if folder else "", "worktree": bool(worktree),
            "worktree_name": name, "plan_first": bool(plan_first), "build_check": bool(build_check),
            "plan_minutes": plan_minutes, "research_model": research_model,
            "one_conversation": bool(one_conversation), "research_thinking": research_thinking,
            "model": model, "thinking": thinking, "limit_minutes": limit_minutes,
            "can_edit": bool(can_change_files), "can_run": bool(can_run)}
    t = api("POST", "/api/tasks", body)
    out = f"Added task {t['id']} to the Task queue."
    if t.get("worktree"):
        out += f" Its worktree: ~/Desktop/{Path(t['folder']).name}-{t['worktree_name']}."
    if start:
        data = api("POST", "/api/tasks-go")
        out += " The queue is working through its tasks." if data.get("running") else ""
    else:
        out += " It waits there until the queue is started (codeai_tasks_go, or Go on the page)."
    return out


def tasks_list() -> str:
    data = api("GET", "/api/tasks")
    if not data["tasks"]:
        return "The Task queue is empty."
    head = "Working through the tasks." if data["running"] else "Not running (codeai_tasks_go starts it)."
    return head + "\n" + "\n".join(_task_line(n, t) for n, t in enumerate(data["tasks"], 1))


def tasks_go(force: bool = False) -> str:
    data = api("POST", "/api/tasks-go" + ("?force=true" if force else ""))
    room = data.get("room")
    if room and not room["fits"]:
        sizes = " + ".join(f"{name} {gb} GB" for name, gb in room["sizes"].items())
        return (f"Not started: {room['judge']} (the loop check's judge) can't be loaded beside {room['worker']}. They "
                f"need {room['need_gb']} GB ({sizes} + {room['headroom_gb']} GB headroom), and {room['have_gb']} GB can "
                f"be had ({room['free_gb']} GB free now, plus what's loaded). Tell the user; codeai_tasks_go with force "
                "true starts it anyway (its loop checks then go by the line count alone, and only later in each task).")
    left = sum(1 for t in data["tasks"] if t["state"] == "queued")
    return f"The Task queue is working: {left} task{'s' if left != 1 else ''} to do after the current one." \
        if data["running"] else "Nothing started."


def tasks_stop() -> str:
    api("POST", "/api/tasks-stop")
    return "Stopped: the task being worked on stops where it is, and the next one doesn't start."


def task_stories(task: str) -> str:
    """A finished task's stories from its last run (to pick it up from)."""
    data = api("GET", f"/api/tasks/{task}/stories")
    lines = [f"Size: {data.get('size') or '?'}; first story not done: {data['start_at']}"
             + ("" if data.get("worktree_there") else " (its worktree is gone: only story 1 can be the start)")]
    for n, x in enumerate(data["stories"], 1):
        lines.append(f"\n## Story {n}: {x['title']}  [{x.get('state') or 'waiting'}]\n{x['detail']}")
    return "\n".join(lines)


def task_pickup(task: str, start_at: int = 0, stories: list | None = None, model: str = "", thinking: str = "",
                story_minutes: float = 0) -> str:
    """Back in the queue from its research: no new research, from story start_at on, in the same worktree."""
    if stories is None:
        stories = api("GET", f"/api/tasks/{task}/stories")["stories"]
    if not start_at:
        start_at = api("GET", f"/api/tasks/{task}/stories")["start_at"]
    body = {"stories": [{"title": x.get("title", ""), "detail": x.get("detail", "")} for x in stories],
            "start_at": start_at, "model": model, "thinking": thinking, "story_minutes": story_minutes or None}
    t = api("POST", f"/api/tasks/{task}/pickup", body)
    return (f"Task {t['id']} is back in the queue, picking up at story {t['resume']['start_at']} of "
            f"{len(t['resume']['stories'])} (no new research). It waits for Go.")


def task_remove(task: str) -> str:
    api("DELETE", f"/api/tasks/{task}")
    return f"Removed task {task}."


S = {"type": "string"}
TOOLS = [
    {"name": "codeai_ask", "function": ask,
     "description": "Send a question or coding task to a local model on the user's Mac (CodeAi: Gemma 4 31B by default, "
                    "about 15 tokens/s). It can read files in the user's Desktop, Documents and Downloads, and with "
                    "can_change_files it can also make and change files there (each backed up first). Returns a job id at once (or waits up to wait_seconds for the answer); then use "
                    "codeai_result. Good for bulk or routine work you'd like done locally; check what comes back.",
     "inputSchema": {"type": "object", "required": ["prompt"], "properties": {
         "prompt": {**S, "description": "The question or task, written as a clear, complete brief."},
         "model": {**S, "description": "A model id from codeai_models; empty = the default."},
         "thinking": {**S, "description": "on / off (Gemma, Qwen); empty = the model's default (on)."},
         "conversation": {**S, "description": "A conversation id to ask a follow-up in; empty = a new conversation."},
         "wait_seconds": {"type": "number", "description": "Wait this long (up to 600) for the answer; 0 = don't wait."},
         "can_change_files": {"type": "boolean", "description": "Let it make and change files (off unless the user "
                              "wants changes made). Review its changes afterwards."}}}},
    {"name": "codeai_result", "function": result,
     "description": "A CodeAi job's answer, or how far it's got. Waits up to wait_seconds (default 120, most 600) for it to finish.",
     "inputSchema": {"type": "object", "required": ["job"], "properties": {
         "job": S, "wait_seconds": {"type": "number"}}}},
    {"name": "codeai_queue", "function": queue,
     "description": "The questions waiting or being answered in CodeAi, in order.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "codeai_stop", "function": stop,
     "description": "Stop a CodeAi job (a waiting one is dropped; one being answered stops where it is).",
     "inputSchema": {"type": "object", "required": ["job"], "properties": {"job": S}}},
    {"name": "codeai_models", "function": models,
     "description": "The local models CodeAi has (ids, notes, thinking choices) and the folders they can read.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "codeai_bulk_start", "function": bulk_start,
     "description": "Start a bulk run in CodeAi: one prompt done over a list of items by a local model, each item asked "
                    "on its own with a fresh memory, one at a time (the user's own questions slip in between items). "
                    "Everything about the job is in the bulk file, a JSON object: prompt (one string or a list of "
                    "lines, {field} for an item's parts, {folder} for the folder), items (a list of objects, each "
                    "with every field it needs, e.g. {\"character\": \"Becky\", \"old\": ..., \"new\": ...}), "
                    "and optionally name, model, thinking, can_change_files (default true), required (fields "
                    "every item needs), search (text "
                    "CodeAi finds in the folder first, e.g. \"{old}\"), checks (CodeAi's own tests of each change: "
                    "changed; lines {most, in_place}; had/has {text, share}: a changed line held / now has the text; lacks {pattern}: no changed line matches it; "
                    "kept {pattern, about}: what the regex matches stays the same), review (a second prompt that "
                    "looks at the change and says PASS or FAIL), retries, max_steps. A failed check or review undoes "
                    "the item and retries it. Examples: the examples/ folder in CodeAi. Every change is backed up; "
                    "the user can undo an item or the whole run on the Bulk tab.",
     "inputSchema": {"type": "object", "required": ["file"], "properties": {
         "file": {"description": "The bulk file: the JSON object, or the path of a .json file on this Mac."},
         "folder": {**S, "description": "The one folder it may look in (inside the allowed folders)."},
         "model": {**S, "description": "Empty = the file's, or the default."},
         "thinking": {**S, "description": "on / short / off ...; empty = the file's."},
         "can_change_files": {"type": "boolean", "description": "Empty = the file's (on if it doesn't say)."},
         "name": S,
         "output": {**S, "description": "A folder to copy every changed file into, in the same subfolders (optional; "
                    "not inside the working folder)."}}}},
    {"name": "codeai_bulk_status", "function": bulk_status,
     "description": "A bulk run's progress and its problem items (or with no run: the recent runs). "
                    "wait_seconds (up to 600) waits for it to finish first. show: problems (default), all or none.",
     "inputSchema": {"type": "object", "properties": {"run": S, "wait_seconds": {"type": "number"},
                                                      "show": {**S, "enum": ["problems", "all", "none"]}}}},
    {"name": "codeai_bulk_stop", "function": bulk_stop,
     "description": "Stop a bulk run (the item being worked on stops; the rest wait for Carry on).",
     "inputSchema": {"type": "object", "required": ["run"], "properties": {"run": S}}},
    {"name": "codeai_saved", "function": saved_list,
     "description": "The bulk files and pipelines saved in CodeAi's Saved list (ids to use with codeai_pipeline_start).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "codeai_pipeline_start", "function": pipeline_start,
     "description": "Run a saved pipeline: its saved bulk files one after another, each step working on the files the "
                    "step before changed (step 1 on a copy of the input folder; the originals are never touched). "
                    "Each step's changed files go in <output>/<n>-<step>; the last one is the result.",
     "inputSchema": {"type": "object", "required": ["pipeline", "input", "output"], "properties": {
         "pipeline": {**S, "description": "A saved pipeline's id (codeai_saved)."},
         "input": {**S, "description": "The folder step 1 works on."},
         "output": {**S, "description": "Where each step's folder of changed files goes (not inside input)."},
         "model": {**S, "description": "Empty = each bulk file's own."}, "thinking": S}}},
    {"name": "codeai_pipeline_status", "function": pipeline_status,
     "description": "A pipeline run's progress, step by step (or with no run: recent pipeline runs). wait_seconds (up "
                    "to 600) waits for it to finish first.",
     "inputSchema": {"type": "object", "properties": {"run": S, "wait_seconds": {"type": "number"}}}},
    {"name": "codeai_task_add", "function": task_add,
     "description": "Add a task to CodeAi's Task queue: a job for a local model on the user's Mac, done after the "
                    "tasks before it, each in its own conversation. Use it to hand off tedious, well-defined work "
                    "(small edits, renames, data or dialogue changes, writing tests) while you do the hard parts. "
                    "Write the prompt in the Task queue's form, one line each: Task: a short title; Goal: what "
                    "should be different, in plain words; Ignore: what it mustn't change (leave the line out if "
                    "nothing); Validation: how it's checked (e.g. \"the game builds, and yarnTest passes\": Code AI "
                    "builds and runs the tests named there at the end; \"me\": the user checks it). A "
                    "task still going after limit_minutes stops, makes a numbered plan and does it step by step. "
                    "With a git repo as folder and worktree true, it works in a worktree on the Desktop "
                    "(~/Desktop/<folder name>-<name>) on its own branch, and nothing is committed: the user reviews "
                    "it. Tasks with the same name share one worktree, each carrying on from the one before (for "
                    "steps that build on each other); give unrelated tasks different names (or none) so each is its "
                    "own branch to review.",
     "inputSchema": {"type": "object", "required": ["prompt"], "properties": {
         "prompt": {**S, "description": "The task, in the form: Task:, Goal:, Ignore:, Validation: (see above)."},
         "continue_task": {**S, "description": "A finished task's id (codeai_tasks) to carry on from: this task is the "
                           "next turn of its conversation, in its folder (its worktree) as it is, on top of its "
                           "changes, and the model is shown its earlier questions, answers and the changes so far. "
                           "Write only the new requirements. folder, worktree and name are then ignored; model, "
                           "thinking and limit_minutes default to the earlier task's."},
         "folder": {**S, "description": "Its work folder (it sees and changes only this one), e.g. "
                    "~/code/my-game. Empty = it can read all the allowed folders, and can't run commands."},
         "worktree": {"type": "boolean", "description": "Work in a git worktree of folder's repo (default false)."},
         "name": {**S, "description": "The worktree's short name, e.g. fix-login (with worktree). The same name "
                  "shares one worktree; empty = made from the prompt's first words."},
         "model": {**S, "description": "A model id from codeai_models; empty = the default."},
         "thinking": {**S, "description": "long / medium / short / off; empty = medium (a thinking budget of about "
                      "4,000 tokens, so it doesn't go round in circles). long only for hard reasoning."},
         "limit_minutes": {"type": "number", "description": "Minutes before it stops to plan (default 20, 1-240). "
                           "Not for a split task: story_minutes is."},
         "story_minutes": {"type": "number", "description": "With research_model: minutes each story gets, and the "
                           "fix turn at the end (default 20, 1-240)."},
         "research_model": {**S, "description": "Split research and work: this model (e.g. qwen4-35b-oq8e) "
                            "reads the project and writes up to 5 stories; `model` (e.g. gemma-26b) then does them in "
                            "order, and one that fails stops the run. Empty = no split."},
         "research_thinking": {**S, "description": "With research_model: its own thinking level (e.g. deep, 8,000 "
                               "tokens, for qwen4-35b-oq8e); empty = `thinking`."},
         "one_conversation": {"type": "boolean", "description": "With research_model: the working model keeps one "
                              "conversation through all the stories (default false: each story its own)."},
         "plan_minutes": {"type": "number", "description": "Minutes it may look around before writing its plan, "
                          "when it plans (plan_first, or over limit_minutes); then one last turn to write it down "
                          "(default 8)."},
         "build_check": {"type": "boolean", "description": "Build and run the tests to check its work (default "
                         "true). False: it doesn't build or test; you or the user check it."},
         "plan_first": {"type": "boolean", "description": "Write a short plan first, then do each step fresh (default "
                        "false). Good for bigger tasks with several parts; not worth it for a one-line change."},
         "can_change_files": {"type": "boolean", "description": "Let it change files (default true)."},
         "can_run": {"type": "boolean", "description": "Let it run commands, tests and builds in a sandbox (default "
                     "true; needs a folder)."},
         "start": {"type": "boolean", "description": "Start working through the queue now (default false: it waits "
                   "for codeai_tasks_go or the user's Go)."}}}},
    {"name": "codeai_tasks", "function": tasks_list,
     "description": "The Task queue: every task in order, its state (queued, running, done, failed, stopped, or hold: it needs the "
                    "user, e.g. it stopped to ask, or changed what a test checks; its message says why), "
                    "where it works, its plan's progress, and its conversation id (codeai_history shows the answer).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "codeai_tasks_go", "function": tasks_go,
     "description": "Start the Task queue: it works through the queued tasks one after another. If the loop check's "
                    "judge can't be loaded beside a task's model, it doesn't start and says why: tell the user, and "
                    "start it with force only if they say so.",
     "inputSchema": {"type": "object", "properties": {
         "force": {"type": "boolean", "description": "Start even when the loop check's judge won't fit (default false)."}}}},
    {"name": "codeai_tasks_stop", "function": tasks_stop,
     "description": "Stop the Task queue: the task being worked on stops, and the next doesn't start.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "codeai_task_stories", "function": task_stories,
     "description": "A finished task's stories from its last research (title, Do/Files/Done when, how each went), "
                    "to pick it up from with codeai_task_pickup.",
     "inputSchema": {"type": "object", "required": ["task"], "properties": {"task": {**S, "description": "Its id."}}}},
    {"name": "codeai_task_pickup", "function": task_pickup,
     "description": "Put a finished, failed or stopped task back in the queue from its earlier research: no new "
                    "research, its stories done in order from start_at (the ones before count as done, their changes "
                    "already in its worktree). Give stories to change them (the whole list, [{title, detail}]); "
                    "leave it out to keep them. It waits for Go.",
     "inputSchema": {"type": "object", "required": ["task"], "properties": {
         "task": {**S, "description": "Its id."},
         "start_at": {"type": "integer", "description": "The story to start at (default: the first not done)."},
         "stories": {"type": "array", "items": {"type": "object", "properties": {"title": S, "detail": S}}},
         "model": {**S, "description": "The working model (default: the task's)."},
         "thinking": S, "story_minutes": {"type": "number", "description": "Minutes each story gets (default: the task's)."}}}},
    {"name": "codeai_task_remove", "function": task_remove,
     "description": "Remove a task from the Task queue (not one that's running).",
     "inputSchema": {"type": "object", "required": ["task"], "properties": {"task": {**S, "description": "Its id."}}}},
    {"name": "codeai_history", "function": history,
     "description": "Past CodeAi conversations (newest first), or one in full when given its id.",
     "inputSchema": {"type": "object", "properties": {"conversation": S}}},
]
BY_NAME = {t["name"]: t for t in TOOLS}


# ---------- MCP over stdio (JSON-RPC 2.0, one message per line) ----------

def reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def handle(msg: dict):
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if msg_id is None:
        return  # a notification (e.g. notifications/initialized): nothing to answer
    if method == "initialize":
        return reply(msg_id, {
            "protocolVersion": params.get("protocolVersion", PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "codeai", "version": "1.0"},
            "instructions": "CodeAi runs local AI models on the user's Mac. Use codeai_ask to hand it work, then "
                            "codeai_result to collect the answer. For a list of tedious jobs, add them to the Task "
                            "queue (codeai_task_add) and they're done one after another. It's slower than you and "
                            "can be wrong: review what comes back before using it.",
        })
    if method == "ping":
        return reply(msg_id, {})
    if method == "tools/list":
        return reply(msg_id, {"tools": [{k: v for k, v in t.items() if k != "function"} for t in TOOLS]})
    if method == "tools/call":
        tool = BY_NAME.get(params.get("name"))
        if tool is None:
            return reply(msg_id, error={"code": -32602, "message": f"No tool called {params.get('name')}."})
        try:
            text = tool["function"](**(params.get("arguments") or {}))
            return reply(msg_id, {"content": [{"type": "text", "text": text}]})
        except ApiError as err:
            return reply(msg_id, {"content": [{"type": "text", "text": str(err)}], "isError": True})
        except TypeError as err:
            return reply(msg_id, {"content": [{"type": "text", "text": f"Wrong arguments: {err}"}], "isError": True})
    reply(msg_id, error={"code": -32601, "message": f"Unknown method {method}."})


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "Not JSON."})
            continue
        try:
            handle(msg)
        except Exception as err:  # never die on one bad call
            reply(msg.get("id"), error={"code": -32603, "message": str(err)})


if __name__ == "__main__":
    main()
