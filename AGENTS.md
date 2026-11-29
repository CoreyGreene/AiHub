# AGENTS.md

A short guide for AI coding helpers (and people) working on AiHub.

## What it is

One website for all the local AI tools, built for one person, used from a Mac or a phone. The front page has a
tile per tool; opening a tile starts that tool (if it isn't running) and shows its own pages, unchanged. A bar at
the top of every page shows which tools are running, how much memory each uses, and a Stop button. No login.

| Tool | Folder | What it does |
|---|---|---|
| Image AI | `apps/image` | Pictures from a prompt: themes, library, workflows (SDXL, FLUX.2 klein, Qwen-Image) |
| 3D AI | `apps/3d` | Pictures into textured 3D models with TRELLIS.2 (items and props) |
| Code AI | `apps/code` | Ask the local language models; bulk runs, pipelines; an MCP connector for Claude |
| Movie AI | `apps/movie` | Short videos with sound (LTX-2.5 on the Mac; Wan), from a prompt or a start picture |
| Talk | `apps/talk` | Talk with your local AI: it hears (Whisper), thinks (Code AI's model), does things and answers out loud; Always listening for a wake word on the Mac. Also the 🎤 buttons' hearing |
| Lights AI | `apps/lights` | The HALO Home lights over Bluetooth: on, off, brightness, warm/cool, per light, group or all; Talk uses it |

Each tool came from its own repo, history and all (`git subtree`), and keeps its own `AGENTS.md` and `README.md`.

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
- **Making room:** Talk keeps Code AI's Gemma loaded while it runs; Code AI runs it beside its working model when
  both fit with `headroom_gb` (16) free. Before Image, Movie, 3D or Sound AI load a model, they call
  `POST /hub/api/make-room` (`aihub_room.py` in each); only if it won't fit does Code AI let go of models it isn't
  using (Gemma last).
- **Connector:** `connector/aihub_mcp.py` is an MCP server (stdio, standard library only) that gives Claude
  Image AI and 3D AI tools: themes, make, workflows, Staging, save pictures, approve; 3D make, bulk, status,
  models. It calls the hub's pass-through (`/image/…`, `/3d/…`) and starts a stopped tool through the hub.
  Code AI keeps its own connector (`apps/code/connector`). Register it in Claude's MCP settings with the
  hub's `.venv/bin/python` and the script's full path.
- **Mic buttons:** `bar.js` adds a 🎤 under every `<textarea>` (also ones added later) when the page is a secure
  context (https or localhost). The recording goes to `/hub/api/listen`, which starts Talk if needed and passes it
  on; the words are added to the box.
- **Autostart:** `autostart` in `hub/settings.local.json` lists tools started with the hub (Talk adds itself while
  Always listening is on: `POST /hub/api/apps/{id}/autostart`). Tools are told the hub's address (`AIHUB_URL`).
- **Mac app:** `mac/` (Swift, AppKit + WKWebView, built by `mac/build.sh`, no Xcode project). Opening it starts the
  hub (`start.py`, which becomes the hub process, so a SIGINT stops its tools first) and shows the same pages in a
  window; Quit stops it, also a hub that was already running (started in Terminal, say). It owns the mic and Bluetooth
  permissions for everything the hub starts.
- **AI Assistant tile** (`pages` in `hub/settings.json`: tiles for pages, not tools): `apps/talk/web/assistant.html`.
  Her name (`name` in Talk's settings; `{name}` in its persona and wake/goodbye phrases), personality (picked from
  `personalities` in Talk's settings, or her own), voice and
  thinking model are Talk's (`/talk/api/assistant`); her 3D model, size and liveliness are the hub's
  (`/hub/api/avatar`, which her desktop window and the Mac app's menu follow).
- **Her character** (`hub/web/avatar/`): `character.js` loads her and builds each frame's pose (an animation,
  standing, talking motion); `mouth.js` moves her mouth: her lips and jaw part with her
  voice (shapes worked out from where her mouth was marked: the viewer's Mark her mouth; `mouths` per model in
  `avatar`), with her teeth and tongue drawn on a card just behind them. Shared by her desktop window and the viewer on the
  AI Assistant page's Animations tab (`assistant.html#animations`, `apps/talk/web/assistant-viewer.js`: every animation, made
  in code or from her model, in one list): get it right big there, and the desktop shows the same.
- **Things she does on her own** (`hub/web/avatar/moves.js`: each move is plain data, keys of poses that say where
  her limbs point; `activities.js` plays them, standing included, and puts her feet or seat on the floor): sit, read
  (a book appears in her hands), stretch, look away, sit in a corner of the screen (`needs: "corner"`); on the Dock's
  screen, buff a Dock icon's top with a cloth (sparkles) and rummage in the Trash, pulling out soda cans and dropping
  or tossing them (only when it has something in it: then she turns to you, arms up). Things in her hands are a
  move's `held` (a can or a cloth, from/to, dropped or thrown): dropped ones fall, bounce, lie a while and fade. Her desktop page picks one now and
  then instead of a walk; talking to her stops it at once. The Mac app says where the Dock's icons are
  (Accessibility; an estimate without it) and how full the Trash is (asking Finder). A move written the same way
  as a JSON file in her models folder's `moves` folder is added to the list (`/hub/api/avatar` sends them).
  Talk's `move` tool has Code AI's model write a new one on request (from `hub/web/avatar/moves-guide.md`); the hub
  checks it (`avatar.check_move`), keeps it there and has her window play it. Moves turned off (never done on her
  own) are listed in her models folder's `moves.json`; Talk's `moves_list` tool and the Animations tab's buttons
  turn them off or on, or remove a learned one.
- **Her model** was refined from the one in her folder's `original` folder (the scripts and their order are in
  `original/refine`): one welded, smoother mesh, clean pictures, the original skeleton and animations.
- **Sending her places:** Talk's `go_to` action (or the AI Assistant page's Send her buttons) calls
  `POST /hub/api/avatar/go` {left, right, middle, other_monitor}; the hub passes it straight to her window
  (`/hub/api/avatar/events`). For the other monitor: as she sets off, the Mac app opens her page on that screen too
  (`octavia.html?arrive=left|right`, waiting off its edge); as she crosses, her page tells it where she is
  (`mirror`), so she leaves one screen and comes onto the other at once; once she's off, that page is hers
  (`takeOver`, its screen remembered) and the old one closes. If it wasn't ready in time, her window moves there and
  she walks in from its edge. Her page and the app talk through a `octavia` message handler: the page says hello
  (the app answers with the screens), prepare, mirror and move.
- **Octavia on the desktop:** the Mac app's see-through window shows `hub/web/octavia.html` (three.js, vendored in
  `hub/web/vendor/three`): her GLB (`avatar` in `hub/settings.json`, Mixamo bone names; `hub/avatar.py` serves a
  lighter copy) walking about, and reacting to Talk's `/talk/api/live` (state and her voice's loudness).
- **Settings:** `hub/settings.json` (shared: tiles, ports, models folders) + `hub/settings.local.json` (this machine).

## Rules

- **Phone first.** Every screen works at 375 px; big tap targets; 16 px inputs.
- **No browser pop-ups.** Ask inside the page (two-tap Stop).
- **Plain, simple words** in the pages and their messages.
- **Keep it lean.** Only what's needed.
- **Nothing private or big in git:** no models, pictures, GLBs, themes, logs, `*.local.json` or personal paths
  (each tool's `.gitignore` covers its own). Check `git status` before committing; commit only when the user says so.
