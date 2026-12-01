"""Starting a question: what the Ask tab (POST /api/ask) and the Task queue (tasks.py) both do.

Checks the question, its model and work folder, makes the worktree if asked, saves the question in its conversation
(a new one, or one carried on) and puts it in the queue (jobs.py). Answers {job, conversation, worktree}.
"""

import subprocess
import time

from . import history, jobs, settings, tools, worktrees


class AskError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def start(prompt: str, model: str = "", thinking: str = "", can_edit: bool = False, folder: str = "",
          can_run: bool = True, limit_minutes: float = 20, worktree: bool = False, conversation: str = "",
          source: str = "you", editor_path: str = "", worktree_name: str = "", plan_first: bool = False,
          build_check: bool = True, plan_minutes: float = 0, research_model: str = "",
          one_conversation: bool = False, research_thinking: str = "", resume: dict | None = None,
          story_minutes: float = 0) -> dict:
    prompt = (prompt or "").strip()
    if not prompt:
        raise AskError(400, "Type a question first.")
    model_id = model or (settings.models() or [{}])[0].get("id")
    if not model_id or settings.model(model_id) is None:
        raise AskError(400, "That model isn't on this computer.")
    if research_model and settings.model(research_model) is None:
        raise AskError(400, "That research model isn't on this computer.")
    if conversation:
        if history.get(conversation) is None:
            raise AskError(404, "That conversation is gone.")
        if jobs.for_conversation(conversation):
            raise AskError(409, "It's still answering the last question in this conversation.")
    source = "claude" if source == "claude" else "you"
    work = ""
    if folder:
        found = tools.inside_allowed(folder)
        if found is None:
            raise AskError(400, "That work folder isn't inside your allowed folders. Pick it again.")
        if ".git" in found.parts:
            raise AskError(400, "A .git folder can't be a work folder.")
        work = str(found)
    made = None
    if worktree:
        if not work:
            raise AskError(400, "Pick a work folder for the worktree to be made from.")
        try:
            made = worktrees.make(work, worktree_name, prompt)
        except (worktrees.WorktreeError, OSError, subprocess.SubprocessError) as err:
            raise AskError(400, f"Couldn't make the worktree: {err}") from err
        work = made["work"]
        if build_check:   # (also a worktree that was there already with no build folder: one made by hand, 2026-11-30,
            worktrees.prebuild(made["path"])   # cost its task a failed final check and a fix turn to run cmake)
    if editor_path:
        try:
            with tools.scoped([work] if work else None):
                editor_path = tools.editor_file(editor_path)["path"]
        except (tools.ToolError, OSError) as err:
            raise AskError(400, str(err)) from err
    limit = max(1.0, min(float(limit_minutes or 20), 240.0))
    if research_model or resume:   # (split: the time limit is each story's own, Time per story)
        limit = float(settings.story_minutes(story_minutes))
    plan = max(0.0, min(float(plan_minutes or 0), 240.0))
    conv_id = conversation or history.create(prompt, model_id)["id"]
    # every setting this question was asked with, in its record (History shows them)
    asked = {"model": model_id, "thinking": thinking or "", "limit_minutes": limit,
             "story_minutes": limit if research_model or resume else None, "can_edit": bool(can_edit),
             "can_run": bool(work and can_run), "folder": work, "build_check": bool(build_check),
             "plan_first": bool(plan_first), "plan_minutes": plan, "research_model": research_model or "",
             "research_thinking": research_thinking or "", "one_conversation": bool(one_conversation),
             "worktree": {"path": made["path"], "branch": made["branch"], "made_from": made["from"],
                          "existing": made["existing"]} if made else None,
             "editor_path": editor_path or "", "picked_up": {"start_at": resume.get("start_at"),
                                                             "from": resume.get("from", "")} if resume else None,
             "story_thinking": settings.get().get("story_thinking") if research_model or resume else None,
             "loop_judge": settings.get().get("loop_judge") or "",
             "loop_judge_thinking": settings.get().get("loop_judge_thinking") or ""}
    history.add(conv_id, {"role": "user", "content": prompt, "from": source, "can_edit": can_edit,
                          "folder": work, "can_run": bool(work and can_run), "time": time.time(),
                          "settings": asked})
    try:
        job_id = jobs.submit(conv_id, model_id, prompt, source, thinking, can_edit, work_folder=work,
                             can_run=can_run, editor_path=editor_path,
                             limit_minutes=limit, plan_first=plan_first,
                             build_check=build_check,
                             plan_minutes=plan,
                             research_model=research_model, one_conversation=one_conversation,
                             research_thinking=research_thinking, resume=resume)
    except jobs.QueueFull as err:
        raise AskError(429, str(err)) from err
    return {"job": job_id, "conversation": conv_id, "worktree": made}
