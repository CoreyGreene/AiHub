# AGENTS.md

A short guide for AI coding helpers (and people) working on Code AI.

## What it is

A small website for asking local AI models about code, built for one person, used from a Mac or a phone. It's one
of the tools in AiHub (`apps/code`), beside Image AI, 3D AI and Movie AI; they share a look and a shape: a page with tabs, a queue
on the server, and an API that Claude or Codex can use through an MCP connector.

## Run it

Open its tile in AiHub (`python3 start.py` at the repo root, then `http://localhost:8000`); the hub starts it on
port 8210 and shows it at `/code/`. On its own:

```bash
python3 start.py            # makes .venv, installs requirements, starts on port 8200
```

## How it's built

- **Server:** FastAPI + uvicorn in `server/`. The page is static files; all else is JSON under `/api/` (listed in
  [README.md](README.md)).
- **Page:** plain HTML, CSS and ES modules in `web/`. No framework, no npm, no build step. `app.css` starts with
  Image AI's own styles so they look the same: change shared looks in both.
- **Models:** `server/models.py` runs mlx_lm's server as its own program (`model_server.py`) on `model_port`, one
  model at a time; stopping it gives all its memory back. Answers stream from its OpenAI-style API.
- **Queue:** `server/jobs.py`, one worker, one question at a time. The page asks for progress (the answer so far)
  every 400 ms. The model is let go after `unload_after_minutes` with nothing asked.
- **Bulk:** `server/bulk.py`. A run queues its items one at a time as jobs with their own fresh messages, the
  run's folder as the tools' only folder (`tools.scoped`), and an `on_done` hook in place of History. Everything
  about a job (prompt, search, checks, review) comes from the bulk file: keep the code free of any one kind of job
  (no field names, file formats or task names in it). `CHECKS` are generic tests a file can combine; a failed one,
  or a review that says FAIL, undoes the item and retries it with the reason. Runs live in `bulk/` (git-ignored).
- **Saved and Pipelines:** `server/saved.py` keeps bulk files and pipelines (`saved/`, git-ignored).
  `server/pipelines.py` runs a pipeline as one bulk run per step, each with an output folder (so it works on a copy:
  originals untouched) and the step before's output as its folder; `bulk.on_finish` tells it when a step's run ends.
- **History:** `server/history.py`, one JSON file per conversation in `history/` (git-ignored).
- **Settings:** `server/settings.json` (shared) and `server/settings.local.json` (this machine: the model list).
  Started by AiHub, a model folder given by name is looked for in `AIHUB_MODELS_DIR` (the hub's `GeneralModels`).

## Rules

- **Never Git.** The local agent does nothing with Git: the user commits and backs up before any run. Enforced in
  `server/tools.py`, not only in what the model is told: nothing inside a `.git` folder can be listed, read, searched
  or changed; `.gitignore`, `.gitattributes` and `.gitmodules` are never changed; no script it writes or makes
  runnable may run git; and there is no tool for running commands. Keep it that way.
- **Work folder.** Ask can be pointed at one folder (the page's Work folder, `folder` in `/api/ask`): its tools see
  only that folder, like a bulk job's (`tools.scoped`), and the model is told to give paths relative to it.
- **Checking its own work:**
  - **Syntax, always** (`server/syntax.py`): after every edit the file is parsed by its kind (Python, JSON, shell,
    JavaScript; C/C++ with a compile_commands.json) and the model is told at once if it broke it. Nothing is run.
  - **Commands** (`run_command`, the page's Can run commands, on by default; only with a work folder): the model runs
    commands it chooses. **Checks** (`run_check`): commands the user sets per work folder (`checks` in
    settings.local.json), picked by name.
  - Both run in one macOS sandbox (`server/checks.py`, `sandbox-exec`, enforced by the system): writes only in the
    work folder; a command the model chose can't delete or move files except in build and cache folders (the user's
    own checks can: a test may save a file by renaming a new one over it); the user's own folders (Desktop,
    Documents, Downloads, Pictures, Movies, Music) can't be read outside the work folder; its `.git` can't be read or
    written; git never runs, by any path (a command mentioning git is refused before it starts); no internet; a
    time limit that ends everything it started. Keep these limits in the sandbox, not in the prompt.
  - **After the work** (`server/jobs.py`): Code AI builds and runs the tests the task's Validation line names, with up to
    `fix_turns` turns to fix what fails. What changed is read from Git by Code AI itself (`worktrees.changed`), so
    work done with a command counts too. `restore_file` lets the model put a file back as it was.
  - **Tests aren't bent to pass:** a fix turn can't change a test file (its tools refuse, and the sandbox refuses a
    command's write: `tools.lock_tests`). A check taken out, or one changed only in a number or a comparison, is
    listed for the user (`jobs._rule_changes`). The model's way out is `needs_you`. Any of these, or a final check
    still failing after its fix turns, puts the task on hold (`hold`: "Needs you"), not failed and not done. Keep
    this in the code: a sentence in the prompt didn't hold.
- **Mac first.** It runs models with MLX, on Apple silicon.
- **Phone first** for the page: every screen works at 375px wide; big tap targets, 16px inputs. Check desktop too.
- **No browser pop-ups** (`alert`, `confirm`, `prompt`). Ask and tell inside the page.
- **Plain, simple words** in the page and its messages.
- **Answers are escaped** before they're shown (`web/js/markdown.js`): a model's text never becomes page HTML.
- **Memory:** keep `prompt_cache_size` small. In the model tests, mlx_lm's default (10 past conversations) grew
  Gemma 4 31B to over 100 GB.
- **Keep it lean.** Add only what's needed.

## Nothing private in git

Conversations, logs and `*.local.json` stay on this machine (`.gitignore`). No personal paths, keys or machine names
in committed files or commit messages.
