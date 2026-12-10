# AGENTS.md

A short guide for AI coding helpers (and people) working on 3D AI, `apps/3d` in AiHub.

## What it is

A small website for turning 2D pictures into 3D models (GLB) for the game:
give it a picture (or a whole folder of them), it makes textured 3D models with
**TRELLIS.2**, keeps them in a library with several versions each, and shows
them in a 3D viewer. One of the tools in AiHub, beside Image AI (`apps/image`), Movie AI (`apps/movie`)
and Code AI (`apps/code`); same look, same rules. Built 2026-11-23.

Use: **items and props** (pictures from Image AI's "Becky Item Style" theme).
Characters are made with Meshy instead (the user's choice: TRELLIS's faces and
colours aren't good enough for them).

## Run it

Open its tile in AiHub (`python3 start.py` at the repo root, then
`http://localhost:8000`); the hub starts it on port 8310 and shows it at `/3d/`.
On its own:

```bash
python3 start.py            # makes .venv, installs requirements, starts on port 8300
python3 start.py --port 9000
```

Needs trellis-mac set up first, beside the AiHub folder (its own `.venv`, the Metal
texture tools and `local-model/`, which holds the models): see trellis-mac's
`CLAUDE.md`. The setting `trellis_dir` points there (`../../../trellis-mac` from `apps/3d`).

## How it's built

- **Server:** FastAPI + uvicorn in `server/`. Page: plain HTML, CSS and ES modules in
  `web/` (no framework, no build step). 3D viewer: Google's `<model-viewer>` web
  component, one file in `web/vendor/` (Apache-2.0, licence beside it).
- **TRELLIS runs in its own Python** (its packages clash with ours):
  `server/trellis.py` starts `server/trellis_worker.py` with `trellis-mac/.venv/bin/python`
  and keeps it running, so the model (~18 GB, ~1 min to load) loads once. Jobs go in as
  JSON lines on stdin; answers come back on stdout lines starting `@@MESHAI ` (anything
  else is TRELLIS talking → `logs/trellis.log`). Let go after `idle_minutes`.
  The worker copies trellis-mac's `generate.py` Metal bake path (pre-simplify to
  200k faces → `o_voxel.postprocess.to_glb` → GLB with 1024 px PBR textures, Y-up).
- **Known limit, furry animals:** a picture with fur strokes (the cow, 2026-12-05) gives a fuzzy shape, and TRELLIS's
  texture model paints that shape black or dark brown on almost every seed, whatever the picture's colours (the
  cow's shape textured from the flashlight's picture was dark too). Tried, no help: fp32, other attention and
  convolution code, texture guidance 3 and 7.5, the 1024 pipeline (worse, 7 min), smoothing the coarse shape.
  Blurring the picture only "worked" by making a flat card. Use a smooth picture without fur strokes, or Meshy.
- **Queue** (`server/jobs.py`): one job = one version; one at a time; waiting jobs can be
  removed, the working one stopped (that stops the worker; the next job reloads it).
- **Library** (`server/library.py`): `library/<slug>/model.json` + `pictures/` + `<version>.glb`.
  Same name → more versions of the same model. Served under `/files/<slug>/…`.
- **Make from Image AI** (`web/js/pick.js`): "Choose from Image AI's Library" shows Image AI's
  characters and items through the hub (`/image/api/characters…`, started with
  `/hub/api/apps/image/start` if it isn't running); a tapped picture is fetched and used as if dropped in.
  Works only under the hub.
- **Flatten parts** (`web/js/flatten.js`, `server/parts.py`, `server/parts_worker.py`): on a model's page,
  taps on thin parts (a chain, a wire side) pick them; Flatten swaps each for a textured rectangle
  (glTF `alphaMode: MASK`, double-sided) drawn from the part itself, saved as a new version
  (`from`: its source, `flat`: how many). The worker runs in trellis-mac's Python (trimesh, scipy,
  OpenCV; no AI model), kept running like TRELLIS's and let go after 5 idle minutes. A tap sends the
  model's own point (`positionAndNormalFromPoint`, with the auto-spin undone first) and the camera's
  line of sight; the worker grows the part from it: as thin as the tap's spot (thickness from a
  filled cube grid), on one plane (RANSAC near the tap), only the area around the tap (tubes running
  off it are left), plus crumbs inside. After flattening, small pieces of what stays that touch
  nothing (under `LOOSE` of the model's size, cut loose when their part went) are removed. Each tap writes a preview GLB (`.pick-<version>.glb` in the
  model's folder) with the picked faces as a bright mesh. Settings at the top of `parts_worker.py`.
  A flattened version keeps `from` and `seeds` (the taps: point + line of sight). "Change flat parts"
  reopens it on `from` with those seeds picked; Save flattens `from` again with the new seeds and
  puts the result in that version's place (`replace`), so a part can be brought back. Older ones
  without `seeds`, or whose `from` was deleted, are flattened further as they are. While picking,
  the viewer's tap-to-recenter is off (taps pick), ＋/− zoom, a held finger aims the zoom (camera
  target to that spot), and the wheel zooms towards the spot under the mouse (its own handler, in
  front of the viewer's). The viewer may always come close (`min-camera-orbit`, `min-field-of-view`).
- **Bulk:** `/api/browse` shows folders inside the allowed ones (settings `folders`,
  set per machine in `settings.local.json`); `/api/bulk` makes a model per picture,
  named from the file name, skipping names already in the library.
- **Settings:** `server/settings.json` (shared) + `server/settings.local.json` (this machine).

## Rules

- **Phone first.** Every screen works at 375 px; big tap targets; 16 px inputs.
- **No browser pop-ups.** Ask inside the page (two-tap delete buttons).
- **Plain, simple words** in the page and its messages.
- **Keep it lean.** Only what's needed.
- **Nothing private or big in git:** no models, GLBs, pictures, `*.local.json`,
  personal paths. `.gitignore` covers them; check `git status` before committing.
  Commit only when the user says so.

## Ideas not built yet

- Make props matte (metallic 0 / roughness 1) for the cartoon look; an option per run.
- Fewer triangles for the game (decimate to a few thousand).
- Pick pictures straight from Image AI's library.
- TRELLIS's colours come out a bit dark (suspected colour-space mix-up in the bake).
