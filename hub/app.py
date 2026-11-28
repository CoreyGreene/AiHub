"""The hub website: the tile page at /, and each tool's own pages at /<tool id>/.

A tool's pages are passed through unchanged, except that every page gets the
hub's bar (what's running, how much memory) added at the top. Opening a tool
that isn't running starts it; the page waits, then shows the tool.
"""

import asyncio
import json
import html
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from . import apps, avatar, settings

WEB = Path(__file__).resolve().parent / "web"
BAR = b'<script src="/hub/bar.js" defer></script>'
# Headers that belong to one connection, not passed along.
HOP = {"host", "connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
       "proxy-authorization", "proxy-authenticate", "accept-encoding"}

client: httpx.AsyncClient


@asynccontextmanager
async def lifespan(_app):
    global client
    client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=5), follow_redirects=False)
    for app_id in settings.get().get("autostart", []):  # e.g. Talk, while Always listening is on
        if (tool := apps.find(app_id)) and apps.set_up(tool):
            apps.start(tool)
    yield
    await client.aclose()
    apps.stop_all()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def fresh_hub_files(request: Request, call_next):
    """The hub's own files (the bar, tiles) are checked for changes every time, so an update shows at once."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/hub/"):
        response.headers["cache-control"] = "no-cache"
    return response


@app.get("/")
def tiles():
    return FileResponse(WEB / "index.html")


@app.get("/hub/api/status")
def status():
    return {**apps.status(), "pages": settings.get().get("pages", [])}


def _app_or_404(app_id: str) -> dict:
    found = apps.find(app_id)
    if not found:
        raise HTTPException(404, "There's no tool by that name.")
    return found


@app.post("/hub/api/apps/{app_id}/start")
def start(app_id: str):
    tool = _app_or_404(app_id)
    if not apps.set_up(tool):
        raise HTTPException(409, f"{tool['name']} isn't set up yet.")
    apps.start(tool)
    return {"state": apps.state(tool)}


class AutostartRequest(BaseModel):
    on: bool


@app.post("/hub/api/apps/{app_id}/autostart")
def autostart(app_id: str, req: AutostartRequest):
    """Start this tool with the hub from now on (or not): Talk's Always listening uses it."""
    _app_or_404(app_id)
    ids = [i for i in settings.get().get("autostart", []) if i != app_id] + ([app_id] if req.on else [])
    settings.set_local("autostart", ids)
    return {"autostart": ids}


@app.post("/hub/api/apps/{app_id}/stop")
def stop(app_id: str):
    tool = _app_or_404(app_id)
    apps.stop(tool)
    return {"state": apps.state(tool)}


@app.get("/hub/api/avatar")
def avatar_info():
    """The assistant on the desktop: her 3D model (and the others to pick from), how tall, how lively."""
    return avatar.info()


class AvatarRequest(BaseModel):
    model: str | None = None  # a GLB file in her folder
    height_px: int | None = None
    lively: str | None = None  # still / calm / lively
    mouth: dict | None = None  # where her mouth is on this model (the viewer's Mark her mouth)


@app.post("/hub/api/avatar")
def avatar_change(req: AvatarRequest):
    """Change her (the AI Assistant page, the Mac app's menu). Her window picks it up within a few seconds."""
    try:
        return avatar.change(req.model, req.height_px, req.lively, req.mouth)
    except ValueError as err:
        raise HTTPException(400, str(err)) from err


@app.get("/hub/api/avatar/model")
async def avatar_model():
    path = await asyncio.to_thread(avatar.light_copy)  # the first time makes the lighter copy (a few seconds)
    if path is None:
        raise HTTPException(404, "Octavia's model isn't there (avatar in hub/settings.json).")
    return FileResponse(path, media_type="model/gltf-binary", headers={"cache-control": "no-cache"})


class GoRequest(BaseModel):
    place: str  # left / right / middle / other_monitor


@app.post("/hub/api/avatar/go")
async def avatar_go(req: GoRequest):
    """Send her somewhere on the desktop (Talk's go_to, the AI Assistant page's buttons): her window walks her there."""
    try:
        return {"message": avatar.go(req.place)}
    except ValueError as err:
        raise HTTPException(409, str(err)) from err


@app.get("/hub/api/avatar/moves")
def avatar_moves():
    """Her moves (built in, and added), and how a new one is written (for Talk, when it has a model write one)."""
    return {"moves": avatar.known_moves(), "guide": avatar.guide()}


@app.get("/hub/api/avatar/moves/{name}")
def avatar_move(name: str):
    """One added move, as saved (to change it)."""
    found = avatar.saved_move(name)
    if found is None:
        raise HTTPException(404, f"There's no added move called {name}.")
    return found


class MoveRequest(BaseModel):
    move: dict
    play: bool = True  # play it on the desktop now (Talk plays it itself, waiting until it's done)


@app.post("/hub/api/avatar/moves")
async def avatar_add_move(req: MoveRequest):
    """A new move (or a better one by the same name): checked, kept, and played on the desktop now. 400 says what's
    wrong with it, in plain words, so its writer can try again."""
    try:
        move = avatar.check_move(req.move)
    except ValueError as err:
        raise HTTPException(400, str(err)) from err
    try:
        move = avatar.save_move(move)
    except ValueError as err:
        raise HTTPException(409, str(err)) from err
    if not req.play:
        return {"move": move, "message": f"Learned it: {move['title']}."}
    try:
        avatar.play(move["name"], move)
        said = f"Learned it, and doing it now: {move['title']}."
    except ValueError as err:  # not on the desktop: kept for later
        said = f"Learned it: {move['title']}. {err}"
    return {"move": move, "message": said}


class OffRequest(BaseModel):
    off: bool


@app.post("/hub/api/avatar/moves/{name}/off")
async def avatar_move_off(name: str, req: OffRequest):
    """Turn one of her moves off (she never does it on her own) or back on: kept in her folder's moves.json."""
    try:
        return {"message": avatar.set_off(name, req.off), "moves": avatar.known_moves()}
    except ValueError as err:
        raise HTTPException(404, str(err)) from err


@app.delete("/hub/api/avatar/moves/{name}")
async def avatar_move_remove(name: str):
    """Delete an added move (her own ones can only be turned off)."""
    try:
        return {"message": avatar.remove_move(name), "moves": avatar.known_moves()}
    except ValueError as err:
        raise HTTPException(409, str(err)) from err


class PlayedRequest(BaseModel):
    id: str
    done: bool


@app.post("/hub/api/avatar/played")
async def avatar_played(req: PlayedRequest):
    """Her window: a move asked for has ended (done: finished, not stopped early)."""
    avatar.played(req.id, req.done)
    return {"ok": True}


class DockRequest(BaseModel):
    here: bool = False
    trash: int = -1
    icons: list[str] = []


@app.get("/hub/api/avatar/dock")
def avatar_dock_info():
    """The Dock on her screen, as her window last said: {here, trash (things in it, -1 unknown), icons (names)}."""
    return avatar.dock()


@app.post("/hub/api/avatar/dock")
async def avatar_dock(req: DockRequest):
    return avatar.dock(req.model_dump())


class PlayRequest(BaseModel):
    name: str
    target: str = ""    # a Dock icon, for a move at the Dock
    wait: bool = False  # answer only once she has finished it (walking there and all), up to 90 seconds


@app.post("/hub/api/avatar/play")
async def avatar_play(req: PlayRequest):
    """Have her do one of her moves on the desktop now."""
    try:
        if req.wait:
            return {"message": await avatar.play_and_wait(req.name, target=req.target)}
        return {"message": avatar.play(req.name, target=req.target)}
    except ValueError as err:
        raise HTTPException(409, str(err)) from err


class ScreensRequest(BaseModel):
    count: int


@app.post("/hub/api/avatar/screens")
async def avatar_screens(req: ScreensRequest):
    """Her window says how many screens the Mac has (so other_monitor knows if there's one to go to)."""
    avatar.screens(req.count)
    return {"count": req.count}


@app.get("/hub/api/avatar/events")
async def avatar_events():
    """Her desktop window listens here for where to go: server-sent events {go: place}."""
    queue = avatar.listen()

    async def events():
        try:
            yield ": hello\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), 15)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": still here\n\n"
        finally:
            avatar.stop_listening(queue)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


class RoomRequest(BaseModel):
    tool: str = ""  # who's asking (it never frees its own)
    bytes: int      # the size of the model it's about to load


@app.post("/hub/api/make-room")
async def make_room(req: RoomRequest):
    """A tool is about to load a model. If it won't fit with headroom_gb of memory still free, Code AI lets go of
    models it holds but isn't using (Talk's Gemma last). Otherwise nothing is let go. {"let_go": [names]}."""
    mac = apps.mac_memory()
    short = req.bytes + settings.get().get("headroom_gb", 16) * 2**30 - (mac["total"] - mac["used"])
    code = apps.find("code")
    if short <= 0 or not code or req.tool == "code" or apps.state(code) != "running":
        return {"let_go": []}
    try:
        answer = await client.post(f"http://127.0.0.1:{code['port']}/api/model/make-room", json={"bytes": short})
        return {"let_go": answer.json().get("let_go", [])}
    except (httpx.HTTPError, ValueError):
        return {"let_go": []}


@app.post("/hub/api/listen")
async def listen(request: Request):
    """The mic buttons: a recording in, its words out. Talk (apps/talk, which
    has Whisper) does the work; it's started here the first time it's needed."""
    talk = apps.find("talk")
    if not talk or not apps.set_up(talk):
        return JSONResponse({"detail": "Talk isn't set up yet."}, 409)
    data = await request.body()
    if apps.state(talk) != "running":
        apps.start(talk)  # also tries again after a failed start
        while apps.state(talk) == "starting":
            await asyncio.sleep(0.5)
        if apps.state(talk) != "running":
            return JSONResponse({"detail": "Talk didn't start. Its log is in logs/talk.log."}, 503)
    answer = await client.post(
        f"http://127.0.0.1:{talk["port"]}/api/transcribe", content=data,
        headers={"content-type": request.headers.get("content-type", "audio/webm")},
    )
    return JSONResponse(answer.json(), answer.status_code)


app.mount("/hub", StaticFiles(directory=WEB), name="hub")


@app.api_route("/{app_id}", methods=["GET", "HEAD"])
def tool_root(app_id: str):
    _app_or_404(app_id)
    return RedirectResponse(f"/{app_id}/")  # so the tool's relative links work


@app.api_route("/{app_id}/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def tool(app_id: str, path: str, request: Request):
    tool = _app_or_404(app_id)
    wants_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
    if apps.state(tool) != "running":
        if wants_page:
            apps.start(tool)
            return _waiting_page(tool)
        return JSONResponse({"detail": f"{tool['name']} isn't running. Open its tile to start it."}, 503)

    url = f"http://127.0.0.1:{tool['port']}/{path}"
    if request.url.query:
        url += "?" + request.url.query
    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in HOP]
    body = request.stream() if request.method in ("POST", "PUT", "PATCH") else None
    try:
        upstream = await client.send(
            client.build_request(request.method, url, headers=headers, content=body), stream=True)
    except httpx.ConnectError:
        if wants_page:
            apps.start(tool)
            return _waiting_page(tool)
        return JSONResponse({"detail": f"{tool['name']} stopped."}, 503)

    out_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP}
    if out_headers.get("location", "").startswith("/"):
        out_headers["location"] = f"/{app_id}" + out_headers["location"]

    if upstream.headers.get("content-type", "").startswith("text/html"):
        page = await upstream.aread()
        await upstream.aclose()
        page = _add_bar(page)
        out_headers["content-length"] = str(len(page))
        return Response(page, upstream.status_code, out_headers)
    return StreamingResponse(upstream.aiter_raw(), upstream.status_code, out_headers,
                             background=BackgroundTask(upstream.aclose))


def _add_bar(page: bytes) -> bytes:
    at = page.lower().rfind(b"</body>")
    return page[:at] + BAR + page[at:] if at >= 0 else page + BAR


def _waiting_page(tool: dict) -> HTMLResponse:
    """Shown while a tool starts: waits, then loads the tool's own page."""
    name = html.escape(tool["name"])
    page = (WEB / "waiting.html").read_text().replace("{name}", name).replace("{id}", html.escape(tool["id"]))
    return HTMLResponse(page, headers={"cache-control": "no-store"})
