# Finder AI: plan

A new AiHub tool (`apps/finder`). Pick a folder, pick an output folder, press **Build**. Finder reads every file,
has a local model write a short note about each one, and saves those notes in a form it can search by meaning.
Then you ask "something about planet rotation" and it lists the files most likely to be involved, best first.

Built on the `finder` branch, worktree `~/Desktop/Ai-Hub-finder`. Tested first on `~/Desktop/finder-test`
(4 small files), then on `3dspacegame`.

## Words

| You might say | The usual word | What it is |
|---|---|---|
| train on a folder | **index** a folder (build an index) | Read the files and make searchable notes. Nothing about the model changes: this is not training. |
| the results of the training | the **index** | The output folder: the notes, plus the numbers that make them searchable. |
| (the summary) | a **note** / summary | A short description of one file, written by Gemma. |
| image model | **embedding model** | A small model that turns text into a list of numbers (a *vector*); text with similar meaning gets similar numbers. |
| (looking up) | **search** / query | Turn the question into numbers the same way and find the closest notes. |
| retrain nightly | **re-index** (update) | Re-read only the files changed since last time. Real *training* (fine-tuning) is a later, separate stage. |

## How it fits AiHub

- **Its own tool**, like the others: `apps/finder` with its own `start.py`, `.venv`, `server/` (FastAPI) and `web/`
  (plain HTML/CSS/JS, phone first). A tile in `hub/settings.json`, port **8810**, models from `GeneralModels`.
- **Notes come from Code AI**, not a second copy of Gemma: Finder sends each file to Code AI's `/api/ask` through
  the hub (`/code/…`), so the Gemma that Talk and Code AI already share is reused and the hub's making-room rules
  still hold.
- **The embedding model is Finder's own**: small (well under 2 GB), loaded only while building or searching.
- **Generic:** nothing about the game in the code. What changes per project is settings (folders, file types, what
  to skip, extra hints such as "read the folder READMEs first").

## The output folder

```
<output>/
  finder.json        which folder it indexes, which models, what to skip, when it last ran
  index.sqlite       notes, their vectors, each file's hash (to spot changes)
  notes/             one readable .md note per file (mirrors the folder), so you can see what it "thinks"
```

The index never goes into the indexed folder, and never into git.

## Steps (each ends with a check before the next one starts)

1. **The tool and its page.** `apps/finder` skeleton, the tile, a page with: folder to index, output folder (the
   same folder browser Code AI uses), Build, a progress line.
   *Check:* the tile opens the page; it works at 375 px; picking both folders is remembered.
2. **Notes.** Walk the folder (skipping `build*`, `.git`, `node_modules`, binaries, big files), ask Code AI for a note
   on each, write `notes/*.md`. Long files get a note per section.
   *Check:* build on `finder-test`: 4 notes appear, and each one describes its file correctly.
3. **Embedding model + vectors.** Download the chosen model (below), turn each note into a vector, store it in
   `index.sqlite`.
   *Check:* the index has 4 rows; building again with nothing changed does no work.
4. **Search.** A search box; results with a score; meaning search and plain keyword search merged (so exact names
   like `BIG MAMA` are never missed); a "no good match" line when every score is low.
   *Check:* the test questions below.
5. **Updates.** Re-do only files added, changed or deleted since the last build (by hash).
   *Check:* edit `sourdough.txt`, build: only that note changes. Delete it, build: it's gone from results.
6. **Connector.** A `finder_search` tool in `connector/aihub_mcp.py`, so Claude (and other models) can ask it.
   *Check:* from Claude Code, ask for files about the test folder's topics.

### Test questions for `finder-test`

The test files share almost no words with these questions on purpose: matching them takes meaning, not keywords.

| Question | Should come first | Should come second |
|---|---|---|
| how fast does each planet spin? | world-turning.txt | sun-clock.txt |
| when does it get dark outside? | sun-clock.txt | world-turning.txt |
| how do I make a loaf? | sourdough.txt | (big gap) |
| I ran over a nail on my bicycle | bike-tire.txt | (big gap) |
| how does the spaceship engine work? | no good match | |

`world-turning` and `sun-clock` are the pair about the same kind of thing (a world's day), so they should rank
close to each other on day/spin questions, and far from the other two.

## Later stages (not part of this plan)

- Point it at `3dspacegame`; score it with recent commits (commit message in, files changed as the answer).
- Nightly update with `launchd`, keeping the new index only if it scores at least as well.
- A small fine-tuned model that picks the best few from the index's top 30 (trained on commit history).

## To decide before step 3

**Which embedding model** (a download):

| Model | Size | Notes |
|---|---|---|
| Qwen3-Embedding-0.6B | about 1.2 GB | Strong on code and text; the pick for the game later. **Recommended.** |
| nomic-embed-text-v1.5 | about 550 MB | Good general text; weaker on code |
| bge-small-en-v1.5 | about 130 MB | Tiny and fast; fine for the test, weaker on a real repo |
