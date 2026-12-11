"""The web server: serves the page in web/ and a small JSON API under /api.

The same API is for the page and, later, for Claude (an MCP connector that calls it): ask, follow the answer, see the
queue, stop, and read past conversations.
"""

import json
import subprocess
from contextlib import asynccontextmanager
import threading
import time
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import asking, bulk, checks, history, jobs, memory, models, pipelines, saved, settings, tasks, tools, training, worktrees

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# Changes on every server start: the page asks for app.css and main.js with it attached, so a restart always gets
# fresh files, never old cached ones.
STARTED = str(int(time.time()))

@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=_hold_at_start, daemon=True).start()   # (keep_loaded: settings.json)
    tasks.resume_later()   # (Go +'s start time, set before a restart)
    yield


app = FastAPI(title="CodeAi", lifespan=lifespan)


@app.middleware("http")
async def no_stale_page(request, call_next):
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/", response_class=HTMLResponse)
async def page() -> str:
    return (WEB_DIR / "index.html").read_text(encoding="utf-8").replace("{{v}}", STARTED)


@app.get("/api/status")
async def status() -> dict:
    """The line at the top: memory, the model in memory, and the queue."""
    return {"memory": memory.status(), "model": models.loaded(), "queue": jobs.queue()}


@app.get("/api/models")
async def model_list() -> dict:
    found = [{"id": m["id"], "name": m["name"], "note": m.get("note", ""), "thinking": settings.thinking(m)}
             for m in settings.models()]
    return {"models": found, "default": found[0]["id"] if found else None,
            "folders": tools.folders(), "story_minutes": settings.story_minutes()}


class AskRequest(BaseModel):
    prompt: str
    model: str = ""
    conversation: str = ""  # empty = a new conversation
    source: str = "you"     # who's asking: "you" (the page) or "claude"
    thinking: str = ""      # the model's thinking level (GET /api/models lists each model's); "" = its default
    can_edit: bool = False  # may it change files for this question (backed up first; Undo puts them back)
    folder: str = ""        # its work folder: the tools see only this one (inside the allowed ones); "" = all of them
    can_run: bool = True    # may it run commands (with a work folder only, in a sandbox: checks.py)
    editor_path: str = ""   # the text file currently open in the Ask page
    limit_minutes: float = 20  # still going after this long: it stops, plans, and does the steps (jobs.py)
    research_model: str = ""  # Split research and work (Advanced): this model writes the stories, `model` does them
    one_conversation: bool = False  # ...the working model in one conversation through all of them
    research_thinking: str = ""  # ...the research model's own thinking level ("" = Thinking's)
    story_minutes: float = 0  # Time per story (Advanced, split): each story's minutes; 0 = the setting's
    plan_minutes: float = 0   # Planning time (Advanced): minutes to write the plan; 0 = the time limit
    build_check: bool = True  # Build and test to check its work (Advanced): off, it doesn't build or run tests
    plan_first: bool = False  # Plan first (Advanced): a short plan, then each step fresh (jobs.py)
    worktree_name: str = ""  # its name (~/Desktop/<folder>-<name>); "" = made from the prompt
    worktree: bool = False  # work in a new worktree of the folder's repo, made now on the Desktop (worktrees.py)


@app.post("/api/ask")
async def ask(req: AskRequest) -> dict:
    """Ask a question, in a new conversation or to carry one on. Answers {job, conversation, worktree} at once;
    follow the answer with GET /api/jobs/{job}."""
    try:
        return asking.start(req.prompt, req.model, req.thinking, req.can_edit, req.folder, req.can_run,
                            req.limit_minutes, req.worktree, req.conversation, req.source, req.editor_path,
                            req.worktree_name, req.plan_first, req.build_check, req.plan_minutes,
                            req.research_model, req.one_conversation, req.research_thinking,
                            story_minutes=req.story_minutes)
    except asking.AskError as err:
        raise HTTPException(err.status, str(err)) from err


# ---------- the Task queue tab (tasks.py) ----------

def _tasks(fn, *args):
    try:
        return fn(*args)
    except (tasks.TaskError, ValueError, TypeError) as err:
        raise HTTPException(400, str(err)) from err


@app.get("/api/tasks")
async def task_list() -> dict:
    """Every task in order, whether it's working through them, and a running task's status and plan."""
    return tasks.listing()


@app.post("/api/tasks")
async def task_add(body: dict) -> dict:
    """Add a task: {prompt, model, thinking, limit_minutes, folder, worktree, can_edit, can_run}."""
    return _tasks(tasks.add, body)


@app.put("/api/tasks/{task_id}")
async def task_edit(task_id: str, body: dict) -> dict:
    return _tasks(tasks.edit, task_id, body)


@app.delete("/api/tasks/{task_id}")
async def task_remove(task_id: str) -> dict:
    _tasks(tasks.remove, task_id)
    return {"ok": True}


@app.post("/api/tasks/{task_id}/move")
async def task_move(task_id: str, body: dict) -> dict:
    _tasks(tasks.move, task_id, -1 if body.get("step", 1) < 0 else 1)
    return tasks.listing()


@app.post("/api/tasks/{task_id}/skip")
async def task_skip(task_id: str, body: dict) -> dict:
    """{skip: true}: Go passes it by (unticked); false: it runs in its turn again."""
    _tasks(tasks.set_skip, task_id, body.get("skip", True))
    return tasks.listing()


@app.post("/api/tasks/{task_id}/again")
async def task_again(task_id: str) -> dict:
    return _tasks(tasks.again, task_id)


@app.get("/api/tasks/{task_id}/stories")
async def task_stories(task_id: str) -> dict:
    """Its last run's stories, to pick it up from."""
    return _tasks(tasks.stories_of, task_id)


@app.post("/api/tasks/{task_id}/pickup")
async def task_pickup(task_id: str, request: Request) -> dict:
    """Back in the list from its earlier research: {stories, start_at, model?, thinking?, story_minutes?}."""
    return _tasks(tasks.pickup, task_id, await request.json())


@app.post("/api/tasks-go")
async def task_go(force: bool = False) -> dict:
    """Work through the tasks still to do, one after another. If the loop check's judge won't fit beside a task's
    model, nothing starts and "room" says why (force: start anyway)."""
    return _tasks(tasks.go, force)


@app.post("/api/tasks-go-later")
async def task_go_later(body: dict) -> dict:
    """Go +: {hours}: start the queue that many hours from now."""
    return _tasks(tasks.go_later, body.get("hours", 0))


@app.delete("/api/tasks-go-later")
async def task_go_later_cancel() -> dict:
    return tasks.cancel_later()


@app.post("/api/tasks-stop")
async def task_stop() -> dict:
    """Stop the task being worked on, and don't start the next."""
    return tasks.stop()


@app.get("/api/research-prompt")
async def get_research_prompt() -> dict:
    """Split research and work: the prompt the research model gets ({question}, {most}, {testing} filled in), and
    the default."""
    return {"prompt": jobs.research_prompt(), "default": jobs.STORIES_PROMPT,
            "custom": jobs.research_prompt() != jobs.STORIES_PROMPT}


@app.put("/api/research-prompt")
async def put_research_prompt(body: dict) -> dict:
    """Save the research prompt (an empty one: back to the default)."""
    text = str(body.get("prompt") or "")
    if len(text) > 20000:
        raise HTTPException(400, "That's too long for a prompt (20,000 characters at most).")
    jobs.save_research_prompt(text)
    return await get_research_prompt()


@app.get("/api/worktree")
async def worktree_plan(folder: str, name: str = "", prompt: str = "") -> dict:
    """The worktree a question would get from this work folder (the Ask tab's switch): {path, branch, from}."""
    found = tools.inside_allowed(folder)
    if found is None:
        raise HTTPException(400, "That folder isn't inside your allowed folders.")
    try:
        return worktrees.plan(str(found), name, prompt)
    except worktrees.WorktreeError as err:
        raise HTTPException(400, str(err)) from err


@app.get("/api/jobs/{job_id}")
async def job(job_id: str) -> dict:
    found = jobs.status(job_id)
    if found is None:
        raise HTTPException(404, "No such question (finished ones are forgotten after a while: see History).")
    return found


@app.get("/api/queue")
async def queue() -> list:
    return jobs.listing()


@app.delete("/api/queue/{job_id}")
async def stop(job_id: str) -> dict:
    if not jobs.remove(job_id):
        raise HTTPException(404, "That question isn't waiting or being answered.")
    return {"stopped": True}


@app.get("/api/history")
async def history_list() -> list:
    return history.listing()


@app.get("/api/history/{conv_id}")
async def history_one(conv_id: str) -> dict:
    conv = history.get(conv_id)
    if conv is None:
        raise HTTPException(404, "That conversation is gone.")
    return {**conv, "job": jobs.for_conversation(conv_id)}


@app.delete("/api/history")
async def history_delete_all() -> dict:
    """Delete every conversation, except one still being answered (stop it first). Their file backups stay, so a
    change can still be put back by hand from backups/."""
    deleted = kept = 0
    for c in history.listing():
        if jobs.for_conversation(c["id"]):
            kept += 1
        elif history.delete(c["id"]):
            deleted += 1
    return {"deleted": deleted, "kept": kept}


@app.delete("/api/history/{conv_id}")
async def history_delete(conv_id: str) -> dict:
    if jobs.for_conversation(conv_id):
        raise HTTPException(409, "It's still answering in this conversation. Stop it first.")
    if not history.delete(conv_id):
        raise HTTPException(404, "That conversation is gone.")
    return {"deleted": True}


@app.post("/api/history/{conv_id}/keep")
async def history_keep(conv_id: str, body: dict | None = None) -> dict:
    """Keep: moved out of History into the training folder, ready to train on (training.py). {note}: the user's word."""
    if jobs.for_conversation(conv_id):
        raise HTTPException(409, "It's still answering in this conversation. Stop it first.")
    try:
        return training.keep(conv_id, str((body or {}).get("note") or ""))
    except training.KeepError as err:
        raise HTTPException(400, str(err)) from err


@app.post("/api/history/{conv_id}/undo/{index}")
async def undo(conv_id: str, index: int) -> dict:
    """Put back the files one answer changed (message number `index` in the conversation)."""
    conv = history.get(conv_id)
    if conv is None or not 0 <= index < len(conv["messages"]):
        raise HTTPException(404, "That answer is gone.")
    message = conv["messages"][index]
    if not message.get("changes"):
        raise HTTPException(400, "That answer didn't change any files.")
    if message.get("undone"):
        raise HTTPException(409, "Its changes were already undone.")
    notes = tools.undo(message["changes"])
    history.update_message(conv_id, index, undone=True, undo_notes=notes)
    return {"undone": True, "notes": notes}


# ---------- Bulk: one task over a list of items, each with a fresh memory ----------

class BulkRequest(BaseModel):
    file: dict               # the bulk file: {prompt, items, ...} (bulk.py says what it can hold)
    folder: str = ""         # these win over the file's own, when given
    model: str = ""
    thinking: str = ""
    can_change_files: bool | None = None
    output: str = ""         # a folder to copy every changed file into (optional)
    name: str = ""
    source: str = "you"


def _bulk(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except bulk.BulkError as err:
        raise HTTPException(400, str(err))


@app.get("/api/bulk")
async def bulk_list() -> list:
    return bulk.listing()


@app.post("/api/bulk")
async def bulk_start(req: BulkRequest) -> dict:
    """Start a run from a bulk file. The request's folder, model, thinking and can_change_files win over the file's."""
    return _bulk(bulk.start, req.file, req.folder, req.model, req.thinking, req.can_change_files, req.name,
                 "claude" if req.source == "claude" else "you", req.output)


class OutputRequest(BaseModel):
    path: str


@app.post("/api/bulk/{run_id}/output")
async def bulk_output(run_id: str, req: OutputRequest) -> dict:
    """Copy a run's changed files into a folder (and keep doing so as it goes)."""
    return _bulk(bulk.set_output, run_id, req.path)


@app.get("/api/checks")
async def list_checks(folder: str = "") -> dict:
    """The checks set for a work folder (settings.local.json "checks"), for the Ask page to show."""
    return {"checks": [{"name": c["name"], "about": c.get("about", ""), "command": c["command"],
                        "any": bool(c.get("pattern"))} for c in checks.for_folder(folder)],
            "tests": checks.names(folder) if folder else []}   # (the names its "any test" check can run: the picker)


@app.get("/api/browse")
async def browse(path: str = "", ext: str = "", include_files: bool = False, folder: str = "") -> dict:
    """The page's folder picker: folders (and ext files, e.g. .json) inside the allowed folders."""
    try:
        root = tools.inside_allowed(folder) if folder else None
        if folder and root is None:
            raise tools.ToolError("That work folder isn't inside your allowed folders.")
        with tools.scoped([str(root)] if root else None):
            return tools.browse(path, ext, include_files)
    except tools.ToolError as err:
        raise HTTPException(400, str(err))


class EditorSave(BaseModel):
    path: str
    revision: str
    text: str = Field(max_length=tools.MAX_WRITE)


@app.get("/api/editor")
def editor(path: str, revision: str = "") -> dict:
    try:
        file = tools.editor_file(path)
    except (tools.ToolError, OSError) as err:
        raise HTTPException(400, str(err)) from err
    if file["revision"] == revision:
        del file["text"]
    return {**file, "busy": any(jobs.queue().values())}


@app.put("/api/editor")
def editor_save(req: EditorSave) -> dict:
    try:
        return jobs.save_editor(req.path, req.text, req.revision)
    except tools.EditorConflict as err:
        raise HTTPException(409, str(err)) from err
    except (tools.ToolError, OSError) as err:
        raise HTTPException(400, str(err)) from err


@app.get("/api/bulk/file")
async def bulk_file(path: str) -> dict:
    """A bulk file's text, from inside the allowed folders (the page's Open a bulk file)."""
    file = Path(path).expanduser().resolve()
    if file.suffix.lower() != ".json" or not file.is_file() or tools.inside_allowed(str(file.parent)) is None:
        raise HTTPException(400, "Pick a .json file inside your allowed folders.")
    if file.stat().st_size > 5_000_000:
        raise HTTPException(400, "That file is over 5 MB: too big for a bulk file.")
    return {"name": file.stem, "path": str(file), "text": file.read_text(encoding="utf-8", errors="replace")}


# ---------- the Saved list: bulk files and pipelines kept to run again ----------

class SaveRequest(BaseModel):
    name: str
    text: str


def _saved(fn, *args):
    try:
        return fn(*args)
    except (saved.SavedError, bulk.BulkError, pipelines.PipelineError) as err:
        raise HTTPException(400, str(err))


def _kind(kind: str) -> str:
    if kind not in ("bulk", "pipeline"):
        raise HTTPException(404, "There's nothing like that saved.")
    return kind


@app.get("/api/saved/{kind}")
async def saved_list(kind: str) -> list:
    return saved.listing(_kind(kind))


@app.get("/api/saved/{kind}/{name}")
async def saved_get(kind: str, name: str) -> dict:
    return _saved(saved.get, _kind(kind), name)


@app.post("/api/saved/{kind}")
async def saved_save(kind: str, req: SaveRequest) -> dict:
    """Save a bulk file (it must be one that could run) or a pipeline (its steps must be saved bulk files)."""
    check = bulk.check_file if _kind(kind) == "bulk" else pipelines.check
    return _saved(saved.save, kind, req.name, req.text, check)


@app.delete("/api/saved/{kind}/{name}")
async def saved_delete(kind: str, name: str) -> dict:
    if not _saved(saved.delete, _kind(kind), name):
        raise HTTPException(404, "That's already gone.")
    return {"deleted": True}


# ---------- Pipelines: saved bulk files chained, each step on the one before's output ----------

class PipelineRequest(BaseModel):
    pipeline: str            # a saved pipeline's id (GET /api/saved/pipeline)
    input: str               # the folder step 1 works on (a copy: the originals aren't touched)
    output: str              # each step's changed files go in <output>/<n>-<step>
    model: str = ""          # empty = each bulk file's own
    thinking: str = ""
    source: str = "you"


@app.get("/api/pipelines")
async def pipeline_list() -> list:
    return pipelines.listing()


@app.post("/api/pipelines")
async def pipeline_start(req: PipelineRequest) -> dict:
    return _saved(pipelines.start, req.pipeline, req.input, req.output, req.model, req.thinking,
                  "claude" if req.source == "claude" else "you")


@app.get("/api/pipelines/{run_id}")
async def pipeline_one(run_id: str) -> dict:
    run = pipelines.get(run_id)
    if run is None:
        raise HTTPException(404, "That pipeline run is gone.")
    return run


@app.post("/api/pipelines/{run_id}/stop")
async def pipeline_stop(run_id: str) -> dict:
    return _saved(pipelines.stop, run_id)


@app.post("/api/pipelines/{run_id}/carry-on")
async def pipeline_carry_on(run_id: str) -> dict:
    return _saved(pipelines.carry_on, run_id)


@app.delete("/api/pipelines/{run_id}")
async def pipeline_delete(run_id: str) -> dict:
    if not _saved(pipelines.delete, run_id):
        raise HTTPException(404, "That's already gone.")
    return {"deleted": True}


@app.get("/api/bulk/{run_id}")
async def bulk_one(run_id: str) -> dict:
    run = bulk.get(run_id)
    if run is None:
        raise HTTPException(404, "That run is gone.")
    return run


@app.post("/api/bulk/{run_id}/stop")
async def bulk_stop(run_id: str) -> dict:
    return _bulk(bulk.stop, run_id)


@app.post("/api/bulk/{run_id}/carry-on")
async def bulk_carry_on(run_id: str, redo: bool = False) -> dict:
    return _bulk(bulk.carry_on, run_id, redo)


@app.post("/api/bulk/{run_id}/undo")
async def bulk_undo_all(run_id: str) -> dict:
    return _bulk(bulk.undo_all, run_id)


@app.post("/api/bulk/{run_id}/undo/{n}")
async def bulk_undo(run_id: str, n: int) -> dict:
    return {"notes": _bulk(bulk.undo_item, run_id, n)}


@app.delete("/api/bulk/{run_id}")
async def bulk_delete(run_id: str) -> dict:
    if not _bulk(bulk.delete, run_id):
        raise HTTPException(404, "That run is gone.")
    return {"deleted": True}


class ChatRequest(BaseModel):
    messages: list[dict]
    model: str = ""         # "" = the model already loaded, else the first in the list
    thinking: str = "off"   # a thinking level (off = answer straight away, for talking)
    tools: list[dict] = []  # OpenAI-style tool definitions; the caller runs the tools itself


@app.post("/api/chat")
async def chat(req: ChatRequest):
    """A plain streaming chat with the model Code AI runs, for Talk: no files, no History, no queue. The answer
    comes as lines of JSON as it's written: {"answer": text}, {"tool": call}, then {"finish": reason}. While a
    question is being answered on the Ask or Bulk tabs and the model asked for isn't loaded, the one answering it is
    used here."""
    loaded = models.loaded()
    busy = any(j["status"] in jobs.ACTIVE for j in jobs.listing())
    if req.model and models.is_ready(req.model):
        model_id = req.model  # Talk's model, kept loaded beside the queue's
    elif loaded["id"] and (busy or not req.model):
        model_id = loaded["id"]
    else:
        model_id = req.model or (settings.models() or [{}])[0].get("id")
    m = settings.model(model_id or "")
    if m is None:
        raise HTTPException(400, "That model isn't on this computer.")

    def lines():
        try:
            models.ensure(model_id)
            stop = threading.Event()
            for kind, piece in models.stream(model_id, req.messages, settings.template(m, req.thinking), stop, req.tools or None):
                if kind in ("answer", "tool", "finish"):
                    yield json.dumps({kind: piece}) + "\n"
        except models.ModelError as err:
            yield json.dumps({"error": str(err)}) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")


class WarmRequest(BaseModel):
    model: str
    load: bool = True    # load it now; False: only renew the hold on it
    force: bool = False  # load it even over a bigger model
    fill: bool = False   # with load False: load it anyway, but only if it fits beside what's loaded (Talk's renewals)


def _warm(model_id: str) -> None:
    try:
        models.ensure(model_id)
    except models.ModelError:
        traceback.print_exc()


@app.post("/api/model/warm")
def warm(req: WarmRequest) -> dict:
    """For Talk: hold this model in memory (models.keep, renewed every minute while Talk runs) and load it now,
    beside the loaded one if both fit. state: ready / loading / none (not loaded, load False) / bigger (it would
    push out a bigger model: not unless force; "bigger" names it) / busy (it would push out the model answering a
    question: ask again)."""
    m = settings.model(req.model)
    if m is None:
        raise HTTPException(400, "That model isn't on this computer.")
    models.keep(req.model)
    answer = {"model": m["name"]}
    if req.model in models.loaded_ids():
        return {**answer, "state": "ready" if models.is_ready(req.model) else "loading"}
    if not req.load:
        if req.fill and models.fits(req.model):
            # (let go earlier to make room, and there's room again: back beside the working model, so Talk answers
            # at once instead of waiting behind a task; the user, 2026-11-28)
            threading.Thread(target=_warm, args=(req.model,), daemon=True).start()
            return {**answer, "state": "loading"}
        return {**answer, "state": "none"}
    if not models.fits(req.model):
        queued = jobs.listing()
        bigger = [i for i in [*models.loaded_ids(), *(j["model"] for j in queued)]
                  if i != req.model and models.size(i) > models.size(req.model)]
        if bigger and not req.force:
            other = settings.model(bigger[0]) or {}
            return {**answer, "state": "bigger", "bigger": other.get("name", bigger[0])}
        if queued:
            return {**answer, "state": "busy"}
    threading.Thread(target=_warm, args=(req.model,), daemon=True).start()
    return {**answer, "state": "loading"}


_room = {"at": 0.0}   # when the hub last asked for room (make-room)
ROOM_WAIT = 5 * 60    # s: keep_loaded's model isn't loaded again this soon after (the other tool is loading its own)


def _hold_at_start() -> None:
    """settings' keep_loaded (the user, 2026-12-02: Gemma 26B ready as soon as Code AI starts): load that model now and
    hold it, as Talk's warm-up holds its own (models.keep: not let go when the queue's idle; still let go when another
    tool or a bigger model needs its room). Checked every minute: the hold renewed (unless something else holds
    another model: Talk's own wins), and the model loaded again once it fits, while nothing's being answered and not
    within ROOM_WAIT of the hub asking for room."""
    model_id = str(settings.get().get("keep_loaded") or "")
    if not model_id or settings.model(model_id) is None:
        return
    while True:
        try:
            if models.kept() in (None, model_id):
                models.keep(model_id)
                if (model_id not in models.loaded_ids() and not jobs.queue()["working"]
                        and time.time() - _room["at"] > ROOM_WAIT and models.fits(model_id)):
                    _warm(model_id)
        except Exception:
            traceback.print_exc()
        time.sleep(60)


class RoomRequest(BaseModel):
    bytes: int  # how much memory another tool needs freed


@app.post("/api/model/make-room")
def make_room(req: RoomRequest) -> dict:
    """For the hub, when another tool is about to load a model that won't fit: let go of models no question is
    using, Talk's last. {"let_go": [names]}."""
    in_use = {j["model"] for j in jobs.listing() if j["status"] != "waiting"}
    _room["at"] = time.time()
    return {"let_go": models.let_go(req.bytes, in_use)}


@app.post("/api/model/unload")
async def unload() -> dict:
    """Let go of the model now (Settings), unless it's answering."""
    if jobs.queue()["working"]:
        raise HTTPException(409, "It's answering a question. Stop it first.")
    models.keep(None)
    models.unload()
    return {"unloaded": True}


app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
