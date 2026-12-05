# Finder AI

Index a folder, then ask which files a task is about. One of the AiHub tools (`apps/finder`, port 8810); the plan
and its steps are in [PLAN.md](PLAN.md).

## Run it

Open its tile in AiHub, or on its own:

```bash
python3 start.py            # makes .venv, installs requirements, starts on port 8810
```

## So far (step 1)

- **Projects:** a name, a folder to index and an output folder. Picking the folder fills in the name and the output:
  `output_root` (`~/Documents/Finder`) / the folder's name (`-2`, `-3` ... if another folder of that name has it), made on
  save. Kept in `server/projects.local.json` (never
  committed). Saving one writes `<output>/finder.json` saying what the folder is the index of.
- **Skip:** each project can skip folders or files of its own (paths inside its folder, one per line; `*` patterns
  work), on top of the settings' `skip` and `skip_ext`. Kept with the project and in `finder.json`. Skipped files'
  notes are removed on the next build.
- **The picker** shows the folders in `folders` (`server/settings.local.json`; Desktop and Documents if none), skips
  the names in `skip`, and can make a new output folder.
- **Rules:** the output folder must be empty (or already this project's), and neither folder may be inside the other.

## Notes (step 2)

- **Build** walks the folder (skipping hidden folders, `skip`, names starting with `skip_starting`, the endings in
  `skip_ext`, files over `max_file_kb` and files that aren't text) and asks Code AI, through the hub
  (`/code/api/chat`, model `note_model`), for a note on each. The hub starts Code AI if it's stopped.
- Each note is `<output>/notes/<the file's path>.md`: a hash line, then 2–4 sentences and a "Key words:" line.
  A file longer than `piece_chars` gets a note per piece, under `## Lines a–b`.
- A note whose hash matches the file is kept, so building again only redoes what changed.
- **Gone files** (deleted, moved, or now skipped) lose their notes and index rows at the start of each build, and
  emptied note folders go too. If the folder to index looks empty, nothing is removed (a missing drive shouldn't
  wipe the index).
- One build at a time, in a background thread; the page shows progress, what was left out and any problems.

## Search vectors (step 3)

- After the notes, Build makes a **vector** for every new or changed note with the embedding model (`embed_model`
  in `models_dir`: `model.onnx` + `tokenizer.json`, run with onnxruntime on the CPU; no PyTorch) and keeps them in
  `<output>/index.sqlite` (table `notes`: path, lines, hash, note text, vector). A long file's note gives a row per piece.
- Changing `embed_model` remakes every vector on the next build; the notes stay.
- Questions get `query_prefix` in front (bge models are trained that way).

## Search (step 4)

- **Two searches, merged:** by meaning (the question's vector against every note's) and by words (SQLite FTS5 over
  the notes and the words in each path, so `PlanetSpin.cpp` is found by "planet spin"). Merged by rank (reciprocal
  rank fusion), one row per file, its best piece. `meaning` is the cosine score; `words` says it was a keyword hit.
- **Scores can't say "no match"** (an unrelated question can out-score a weak real one), so **check** has Code AI's
  model (`note_model`) read the top 5 notes and say which fit; none fit = "No good match".

## Kinds of project

- A project saved with `"kind": "conversations"` (through the API; Octavia's memory is one) gets notes on what was
  said, with its names, plans and decisions (`CONVERSATION_PROMPT` in `server/notes.py`), not on what a file is for.
  Saving it again without `kind` keeps the kind it has. Changing a project's kind doesn't redo notes already made.

## Open, and the connector (step 6)

- Each result has **Open** (`open_command` in settings, with `{path}` and `{line}`; this Mac's
  `settings.local.json` uses VS Code at the piece's first line; empty = the Mac's own app), **Show in Finder** and
  **Copy path**. Only files inside the project's indexed folder can be opened.
- AiHub's connector (`connector/aihub_mcp.py`) has `finder_projects` and `finder_search` (question, and project or
  a folder inside one, limit, check): full paths, best first, each with its note, so Claude and other models can
  start from the right files.

## API

| | |
|---|---|
| `GET /api/browse?path=` | the picker: top folders, or the folders in one |
| `POST /api/folder` | `{parent, name}`: make a folder |
| `GET /api/projects` | every project, and whether its folders are still there |
| `POST /api/projects` | `{name, source, output, old_name?}`: add or change one |
| `DELETE /api/projects/{name}` | forget one (its output folder is left alone) |
| `POST /api/projects/{name}/build` | start building its notes |
| `GET /api/build` | the build: state, done/total, made, unchanged, current file, left out, problems |
| `POST /api/build/stop` | stop after the file it's on |
| `POST /api/projects/{name}/open` | `{path, line?, reveal?}`: open one of its files on this Mac, or show it in Finder |
| `GET /api/projects/{name}/search?q=&limit=10&check=false` | files best first; `check=true`: Gemma marks which fit |
