"""Finder AI's server.

    GET    /api/browse?path=        the folder picker: top folders, or the folders inside one
    POST   /api/folder              {"parent", "name"}: make a new (output) folder
    GET    /api/default-output?source=  the output folder a new project gets: <output_root>/<folder's name>
    GET    /api/projects            every project: name, source, output, and whether both folders are still there
    POST   /api/projects            {"name", "source", "output", "old_name"?, "skip"?, "kind"?}: add or change one
                                    (kind: conversations, for an assistant's memory: notes on what was said)
    DELETE /api/projects/{name}     forget one (its output folder is left alone)
    POST   /api/projects/{name}/build  start building its notes (one build at a time)
    GET    /api/build               the build: state, done/total, made, unchanged, current file, left out, errors
    POST   /api/build/stop          stop it after the file it's on
    POST   /api/projects/{name}/open    {"path", "line"?, "reveal"?}: open one of its files on this Mac (or show it
                                    in the Mac's Finder)
    GET    /api/projects/{name}/search?q=&limit=10&check=false
                                    files best first: path, score, meaning, words (a keyword hit), lines, note;
                                    check=true: Code AI's model reads the top 5 and marks which fit
    /                               the page (web/)
"""

import threading
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import embed, notes, projects, search, settings

WEB = Path(__file__).resolve().parent.parent / "web"
def _load_model() -> None:
    """The embedding model loaded as Finder starts (the user, 2026-12-02), so the first search doesn't wait for it."""
    try:
        embed.embedder.vectors(["warm up"])
    except Exception:
        traceback.print_exc()


@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=_load_model, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan)


class FolderBody(BaseModel):
    parent: str
    name: str


class OpenBody(BaseModel):
    path: str
    line: int = 1
    reveal: bool = False


class ProjectBody(BaseModel):
    name: str
    source: str
    output: str
    old_name: str = ""
    skip: list[str] | str = []  # the project's own skips: paths inside its folder, one per entry or line
    kind: str | None = None     # how its notes are written: files (the default) or conversations; None keeps it


def _run(fn, *args):
    try:
        return fn(*args)
    except projects.ProjectError as err:
        raise HTTPException(400, str(err))


@app.get("/api/browse")
def browse(path: str = ""):
    return _run(projects.browse, path)


@app.post("/api/folder")
def make_folder(body: FolderBody):
    return {"path": _run(projects.make_folder, body.parent, body.name)}


@app.get("/api/default-output")
def default_output(source: str):
    return {"path": _run(projects.default_output, source)}


@app.get("/api/projects")
def list_projects():
    return {"projects": projects.all_projects()}


@app.post("/api/projects")
def save_project(body: ProjectBody):
    return _run(projects.save, body.name, body.source, body.output, body.old_name, body.skip, body.kind)


@app.delete("/api/projects/{name}")
def remove_project(name: str):
    _run(projects.remove, name)
    return {"ok": True}


@app.post("/api/projects/{name}/build")
def start_build(name: str):
    project = next((p for p in projects.all_projects() if p["name"] == name), None)
    if project is None:
        raise HTTPException(404, f"No project called {name}.")
    try:
        return notes.build.start(project)
    except notes.BuildError as err:
        raise HTTPException(409, str(err))


@app.get("/api/build")
def build_state():
    return notes.build.view()


@app.post("/api/build/stop")
def stop_build():
    notes.build.request_stop()
    return notes.build.view()


@app.post("/api/projects/{name}/open")
def open_in_editor(name: str, body: OpenBody):
    project = _run(projects.find, name)
    _run(projects.reveal if body.reveal else projects.open_file, project, body.path,
         *([] if body.reveal else [body.line]))
    return {"ok": True}


@app.get("/api/projects/{name}/search")
def search_project(name: str, q: str = "", limit: int = 10, check: bool = False):
    project = next((p for p in projects.all_projects() if p["name"] == name), None)
    if project is None:
        raise HTTPException(404, f"No project called {name}.")
    cfg = settings.load()
    try:
        found = search.search(Path(project["output"]), q, cfg, max(1, min(limit, 50)))
        return search.check(found, cfg) if check else found
    except search.SearchError as err:
        raise HTTPException(400, str(err))


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
