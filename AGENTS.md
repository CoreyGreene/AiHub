# AGENTS.md

A short guide for AI coding helpers (and people) working on AiHub.

## What it is

One website for all the local AI tools, built for one person, used from a Mac or a phone. The front page has a
tile per tool; opening a tile starts that tool (if it isn't running) and shows its own pages, unchanged. A bar at
the top of every page shows all the memory AI Hub uses (the one place it's shown: a tool's own page doesn't); tapping it
lists each tool's programs and memory, with a Stop button. No login.

| Tool | Folder | What it does |
|---|---|---|
| Image AI | `apps/image` | Pictures from a prompt: themes, library, workflows (SDXL, FLUX.2 klein, Qwen-Image) |
| 3D AI | `apps/3d` | Pictures into textured 3D models with TRELLIS.2 (items and props) |
| Code AI | `apps/code` | Ask the local language models; bulk runs, pipelines; an MCP connector for Claude |
| Movie AI | `apps/movie` | Short videos with sound (LTX-2.5 on the Mac; Wan), from a prompt or a start picture |
| Talk | `apps/talk` | The ears and the voice: hears (Whisper: the 🎤 buttons), listens for Octavia's name on the Mac while she's open, and says her answers out loud |
| Lights AI | `apps/lights` | The HALO Home lights over Bluetooth: on, off, brightness, warm/cool, per light, group or all; Octavia uses it |

Each tool came from its own repo, history and all (`git subtree`), and keeps its own `AGENTS.md` and `README.md`.

**Octavia**, the assistant, is her own app and repo (the Octavia repo): the mind and the body. AI Hub has
the ears, the voice and the models. She thinks with Code AI's model, speaks and hears through Talk, and uses the
tools through the hub; the hub never starts her.

## Run it

```bash
python3 start.py            # makes .venv, installs the hub's requirements, starts on port 8000
```

Then open `http://localhost:8000` (or the Mac's address from a phone). The tools start when their tile is opened.
Ctrl+C stops the hub and every tool that's running.

## How it's built

- **Hub:** FastAPI + uvicorn in `hub/`; its pages are plain HTML, CSS and JS in `hub/web/` (no framework, no build).
- **Each tool runs as its own program**, with its own `start.py` and `.venv`: their Python packages clash (PyTorch,
  MLX, TRELLIS), so they can't share one. `hub/apps.py` starts a tool with
  `python3 start.py --host 127.0.0.1 --port <its port>` in its own process group (Stop ends everything it started:
  model servers, the TRELLIS worker), and reads its memory (the whole process tree's footprint, the number Activity
  Monitor shows).
- **Pass-through:** `hub/app.py` sends `/<tool id>/…` to the tool's port and passes the answer back, streaming.
  Tool pages use relative links only, so they work under `/<tool id>/` unchanged. HTML pages get
  `<script src="/hub/bar.js">` added before `</body>`: the bar (`hub/web/bar.js`, self-contained, `aihub-` names).
  Opening a stopped tool's page starts it and shows `waiting.html`; its API calls answer 503 until it runs (so a
  page left open doesn't restart a tool you stopped).
- **A tool that isn't set up** (no `.venv`) shows "Not set up yet". The hub never makes a tool's `.venv` itself:
  some need several GB of downloads (PyTorch), done by hand once.
- **Models:** `models_dir` in `hub/settings.json` (this machine's in `hub/settings.local.json`) holds one folder per
  kind; each tool's `models` names its folder. The hub gives a tool `AIHUB_MODELS_DIR` (that folder) when it starts
  it: Image AI and Movie AI use it as `models_dir`; Code AI looks for models given by folder name there; 3D AI's
  models are named in `trellis-mac/local-model/pipeline.json` (TRELLIS's own file, outside this repo). The nudity
  checkers are in one shared folder, `safety_models` in `hub/settings.json` (`SafetyModels`); the hub gives every tool
  `AIHUB_SAFETY_DIR`, and Image AI and Movie AI load their checkers from it.
- **Making room:** Octavia keeps Code AI's Gemma loaded while she's open; Code AI runs it beside its working model when
  both fit with `headroom_gb` (16) free. Before Image, Movie, 3D or Sound AI load a model, they call
  `POST /hub/api/make-room` (`aihub_room.py` in each); only if it won't fit does Code AI let go of models it isn't
  using (Gemma last).
- **Connector:** `connector/aihub_mcp.py` is an MCP server (stdio, standard library only) that gives Claude
  Image AI and 3D AI tools: groups, themes, make, workflows, Staging, save pictures, approve (each can
  name an Image AI group: one per game or project); 3D make, bulk, status,
  models. It calls the hub's pass-through (`/image/…`, `/3d/…`) and starts a stopped tool through the hub.
  Code AI keeps its own connector (`apps/code/connector`). Register it in Claude's MCP settings with the
  hub's `.venv/bin/python` and the script's full path.
- **Mic buttons:** `bar.js` adds a 🎤 under every `<textarea>` (also ones added later) when the page is a secure
  context (https or localhost). The recording goes to `/hub/api/listen`, which starts Talk if needed and passes it
  on; the words are added to the box.
- **Autostart:** `autostart` in `hub/settings.local.json` lists tools started with the hub
  (`POST /hub/api/apps/{id}/autostart`). Tools are told the hub's address (`AIHUB_URL`).
- **Mac app:** `mac/` (Swift, AppKit + WKWebView, built by `mac/build.sh`, no Xcode project). Opening it starts the
  hub (`start.py`, which becomes the hub process, so a SIGINT stops its tools first) and shows the same pages in a
  window; Quit stops it, also a hub that was already running (started in Terminal, say). It owns the mic and Bluetooth
  permissions for everything the hub starts. Opened with `-AIHubHidden YES` (Octavia does, when she kicks it awake)
  it starts without its window.
- **Octavia** (her own app, the Octavia repo; see its AGENTS.md): while she's open she checks in with
  Talk every few seconds (`POST /talk/api/assistant/here`: where to reach her, her name, phrases and voice). Talk
  listens for her name only then, and checks she answers before it chimes; what you say goes to her as words
  (`POST <her>/api/turn`) and Talk says her sentences (`apps/talk/server/her.py`). Talk's own `/api/turn` and
  `/api/assistant` keep their shape (the iPhone app, the Talk page). Her pages pass through at `/octavia/...` while
  she's open (her port: `octavia` in `hub/settings.json`; `/hub/octavia-phone.html` forwards there), and her tile
  (`pages`) says whether she's open.
- **Settings:** `hub/settings.json` (shared: tiles, ports, models folders) + `hub/settings.local.json` (this machine).

## Rules

- **Phone first.** Every screen works at 375 px; big tap targets; 16 px inputs.
- **No browser pop-ups.** Ask inside the page (two-tap Stop).
- **Plain, simple words** in the pages and their messages.
- **Keep it lean.** Only what's needed.
- **Nothing private or big in git:** no models, pictures, GLBs, themes, logs, `*.local.json` or personal paths
  (each tool's `.gitignore` covers its own). Check `git status` before committing; commit only when the user says so.
