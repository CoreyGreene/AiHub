"""AiHub's MCP connector: lets Claude (or any MCP client) use Image AI, 3D AI and Finder AI on this computer.

A small program the client starts itself and talks to over stdin/stdout (MCP's "stdio" kind). All it does is
call AiHub's own API (http://localhost:8000, or AIHUB_URL): the same queues the pages use, so the user sees
Claude's work on the pages too. A tool that isn't running is started first (through the hub), then used.

Hand-rolled on purpose (no packages to install): MCP over stdio is JSON-RPC 2.0, one message per line.
Code AI has its own connector (apps/code/connector).

    Tools: aihub_status,
           image_groups, image_themes, image_make, image_job, image_workflow_run, image_workflow_status,
           image_staging, image_save_pictures, image_approve,
           mesh_make, mesh_bulk, mesh_status, mesh_models,
           finder_projects, finder_search
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HUB = os.environ.get("AIHUB_URL", "http://localhost:8000").rstrip("/")
PROTOCOL = "2025-06-18"
MAX_WAIT = 600  # longest one call waits, in seconds


class ApiError(Exception):
    pass


# ---------- talking to the hub ----------

def _send(method: str, url: str, body=None, raw: bytes | None = None, timeout: float = 60):
    headers = {}
    if raw is not None:
        data = raw
    elif body is not None:
        data, headers = json.dumps(body).encode(), {"Content-Type": "application/json"}
    else:
        data = None
    request = urllib.request.Request(url, data, headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content = response.read()
        return json.loads(content) if "json" in response.headers.get("content-type", "") else content


def _start(tool: str) -> None:
    """Ask the hub to start a tool, then wait (up to 2 minutes) until it answers."""
    _send("POST", f"{HUB}/hub/api/apps/{tool}/start")
    for _ in range(120):
        time.sleep(1)
        state = next(a["state"] for a in _send("GET", f"{HUB}/hub/api/status")["apps"] if a["id"] == tool)
        if state == "running":
            return
        if state != "starting":
            raise ApiError(f"{tool} didn't start ({state}). The AI Hub page ({HUB}) shows why.")
    raise ApiError(f"{tool} took too long to start.")


def api(tool: str, method: str, path: str, body=None, raw: bytes | None = None):
    """Call a tool's own API through the hub (/<tool>/...), starting the tool if it isn't running."""
    url = f"{HUB}/{tool}/{path.lstrip('/')}"
    for attempt in (1, 2):
        try:
            return _send(method, url, body, raw)
        except urllib.error.HTTPError as err:
            if err.code == 503 and attempt == 1:
                _start(tool)
                continue
            try:
                detail = json.load(err).get("detail")
            except ValueError:
                detail = None
            raise ApiError(f"{tool}: {detail or f'answered {err.code}'}")
        except (urllib.error.URLError, OSError):
            raise ApiError(f"AI Hub isn't running at {HUB}. Ask the user to start it: python3 start.py in the Ai-Hub folder.")


def _q(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


# ---------- the hub ----------

def status() -> str:
    data = _send("GET", f"{HUB}/hub/api/status")
    lines = [f"{a['name']} ({a['id']}): {a['state']}" + (f", {a['memory'] / 1e9:.1f} GB" if a["memory"] else "")
             for a in data["apps"]]
    mac = data["mac"]
    return "\n".join(lines + [f"Mac memory: {mac['used'] / 1e9:.0f} of {mac['total'] / 1e9:.0f} GB used"])


# ---------- Image AI ----------
# Image AI keeps each game's or project's pictures, Staging and workflows in its own group (themes are
# shared). The tools work on the group picked on its page, or on the one named by `group`.

def _in(group: str) -> str:
    return f"?{urllib.parse.urlencode({'group': group})}" if group else ""


def image_groups() -> str:
    data = api("image", "GET", "api/groups")
    return "\n".join(f"{g['name']} (folder {g['folder']})" + (" [picked]" if g["folder"] == data["picked"] else "")
                     for g in data["groups"])


def image_themes() -> str:
    return "\n".join(f"{t['id']}: {t['name']} ({t.get('hint', '')})" for t in api("image", "GET", "api/themes"))


def _wait_job(job: str, seconds: float) -> dict:
    deadline = time.time() + min(seconds, MAX_WAIT)
    while True:
        j = api("image", "GET", f"api/jobs/{_q(job)}")
        if j.get("status") not in ("waiting", "working") or time.time() >= deadline:
            return j
        time.sleep(2)


def _job_text(job: str, j: dict) -> str:
    pics = ", ".join(p["picture"] for p in j.get("pictures", []))
    text = f"Job {job}: {j.get('status')}, {len(j.get('pictures', []))} of {j.get('count', '?')} pictures"
    if j.get("blocked"):
        text += f", {j['blocked']} blocked by the safety check"
    if j.get("staging"):
        text += f", in Staging as '{j['staging']}'"
    return text + (f". Picture ids: {pics}" if pics else "")


def image_make(theme: str, prompt: str, count: int = 1, wait_seconds: float = 0, group: str = "") -> str:
    job = api("image", "POST", f"api/generate{_in(group)}", {"theme": theme, "prompt": prompt, "count": count})["job"]
    return _job_text(job, _wait_job(job, wait_seconds)) if wait_seconds else f"Queued as job {job}."


def image_job(job: str, wait_seconds: float = 60) -> str:
    return _job_text(job, _wait_job(job, wait_seconds))


def image_workflow_run(name: str, items: list, start: bool = True, group: str = "") -> str:
    """Save a workflow (new, or replacing one with the same name) and start it."""
    found = next((w for w in api("image", "GET", f"api/workflows{_in(group)}") if w["name"] == name), None)
    flow = found["id"] if found else api("image", "POST", f"api/workflows{_in(group)}", {"name": name})["id"]
    api("image", "PUT", f"api/workflows/{_q(flow)}{_in(group)}", {"name": name, "items": items})
    if start:
        api("image", "POST", f"api/workflows/{_q(flow)}/start{_in(group)}")
    return f"Workflow '{name}' (id {flow}) saved with {len(items)} items" + (" and started." if start else ".") + \
        " Each item's pictures go to Staging under its name; follow it with image_workflow_status."


def image_workflow_status(workflow: str, wait_seconds: float = 0, group: str = "") -> str:
    deadline = time.time() + min(wait_seconds, MAX_WAIT)
    while True:
        flow = api("image", "GET", f"api/workflows/{_q(workflow)}{_in(group)}")
        run = flow.get("run", [])
        if not flow.get("running") or time.time() >= deadline:
            break
        time.sleep(5)
    counts = {}
    for item in run:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    problems = [f"{i['staging']}: {i['status']}" + (f", {i['blocked']} blocked" if i.get("blocked") else "")
                for i in run if i["status"] not in ("done", "waiting", "working") or i.get("blocked")]
    text = f"{flow['name']}: {'running' if flow.get('running') else 'finished'}; " + \
        ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    return text + ("\nProblems:\n" + "\n".join(problems) if problems else "")


def image_staging(staging: str = "", group: str = "") -> str:
    """Without staging: every Staging set. With one (its folder name): its pictures (ids)."""
    if not staging:
        return "\n".join(f"{g['name']} (folder {g['folder']}): {g['count']} pictures"
                         for g in api("image", "GET", f"api/staging{_in(group)}"))
    g = api("image", "GET", f"api/staging/{_q(staging)}{_in(group)}")
    return f"{g['name']}:\n" + "\n".join(f"{p['id']}  ({p['made']})" for p in g["pictures"])


def image_save_pictures(ids: list, folder: str) -> str:
    """Save pictures (by id) as PNG files in a folder, e.g. to look at them or hand them to 3D AI."""
    out = Path(folder).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    for pic in ids:
        path = out / f"{pic}.png"
        path.write_bytes(api("image", "GET", f"api/pictures/{_q(pic)}"))
        saved.append(str(path))
    return "\n".join(saved)


def image_approve(ids: list, name: str, group: str = "") -> str:
    """Move chosen pictures into the Library under a name (a character or an item): Staging pictures through
    Staging's approve, freshly made ones (not in Staging) through the Library's own save. Says what moved."""
    done = api("image", "POST", f"api/staging/approve{_in(group)}", {"ids": ids, "character": name})
    moved = done.get("moved", 0)
    if moved < len(ids):
        # Staging's approve passes by a picture not in Staging (a freshly made one): save each through the
        # Library's own save (one Staging just moved is already there: saving it again changes nothing)
        lost = []
        for pic in ids:
            try:
                api("image", "POST", f"api/pictures/{_q(pic)}/save{_in(group)}", {"character": name})
            except ApiError:
                lost.append(pic)
        moved = len(ids) - len(lost)
        if lost:
            return (f"Moved {moved} of {len(ids)} picture(s) to the Library as '{name}'. "
                    f"Not found: {', '.join(lost)}.")
    return f"Moved {moved} picture(s) to the Library as '{name}'."


# ---------- 3D AI ----------

def mesh_make(picture: str, name: str, versions: int = 1) -> str:
    """Make 3D models (versions) from one picture file on this computer."""
    path = Path(picture).expanduser()
    if not path.is_file():
        raise ApiError(f"There's no file at {path}.")
    q = urllib.parse.urlencode({"name": name, "versions": versions, "filename": path.name})
    data = api("3d", "POST", f"api/make?{q}", raw=path.read_bytes())
    return f"Queued {len(data['jobs'])} version(s) of '{name}' (model {data['slug']})."


def mesh_bulk(folder: str, versions: int = 1, skip_existing: bool = True) -> str:
    """A model for every picture in a folder (named from the file names). The folder has to be inside one
    of 3D AI's allowed folders (its Bulk tab lists them)."""
    data = api("3d", "POST", "api/bulk", {"folder": str(Path(folder).expanduser()), "versions": versions,
                                          "skip_existing": skip_existing})
    return f"Bulk run {data['batch']}: {data['models']} models, {data['jobs']} jobs queued, {data['skipped']} skipped."


def mesh_status(wait_seconds: float = 0) -> str:
    deadline = time.time() + min(wait_seconds, MAX_WAIT)
    while True:
        s = api("3d", "GET", "api/status")
        if not (s.get("working") or s.get("waiting")) or time.time() >= deadline:
            break
        time.sleep(10)
    jobs = api("3d", "GET", "api/jobs")
    counts = {}
    for j in jobs:
        counts[j["status"]] = counts.get(j["status"], 0) + 1
    failed = [f"{j['name']}: {j.get('message', '')}" for j in jobs if j["status"] == "failed"][-10:]
    text = (f"TRELLIS problem: {s['problem']}\n" if s.get("problem") else "") + \
        f"Waiting {s.get('waiting', 0)}; working: {s.get('working') or 'nothing'}; all jobs: " + \
        ", ".join(f"{n} {st}" for st, n in sorted(counts.items()))
    return text + ("\nFailed:\n" + "\n".join(failed) if failed else "")


def mesh_models(search: str = "") -> str:
    models = [m for m in api("3d", "GET", "api/models") if search.lower() in m["name"].lower()]
    return "\n".join(f"{m['name']} ({m['slug']}): {sum(v['status'] == 'done' for v in m['versions'])} version(s) done"
                     for m in models) or "No models."


# ---------- Finder AI ----------

def finder_projects() -> str:
    projects = api("finder", "GET", "api/projects")["projects"]
    return "\n".join(f"{p['name']}: indexes {p['source']}"
                     + (f", built {p['built']}" if p.get("built") else ", not built yet")
                     for p in projects) or "No Finder projects yet: the user makes them on Finder AI's page."


def _finder_project(project: str, folder: str) -> dict:
    """The project by name; else the one whose indexed folder holds `folder` (the deepest); else the only one."""
    projects = [p for p in api("finder", "GET", "api/projects")["projects"] if p.get("built")]
    if project:
        found = next((p for p in projects if p["name"].lower() == project.lower()), None)
        if not found:
            raise ApiError(f"No built Finder project called {project}. finder_projects lists them.")
        return found
    if folder:
        where = Path(folder).expanduser().resolve()
        holding = [p for p in projects if where == Path(p["source"]) or Path(p["source"]) in where.parents
                   or where in Path(p["source"]).parents]
        if holding:
            return max(holding, key=lambda p: len(p["source"]))
    if len(projects) == 1:
        return projects[0]
    raise ApiError("Say which project (or give a folder inside one). finder_projects lists them."
                   if projects else "No built Finder projects yet: the user builds them on Finder AI's page.")


def finder_search(question: str, project: str = "", folder: str = "", limit: int = 10, check: bool = False) -> str:
    p = _finder_project(project, folder)
    q = urllib.parse.urlencode({"q": question, "limit": int(limit or 10), "check": str(bool(check)).lower()})
    found = api("finder", "GET", f"api/projects/{_q(p['name'])}/search?{q}")
    lines = [f"Finder: {p['name']} ({p['source']}), best first"
             + ("; Gemma checked the top 5" if found["checked"] else "; best guesses (scores can't say 'no match')")]
    if found["checked"] and not any(r.get("fits") for r in found["results"]):
        lines.append("No good match: none of the top files fit.")
    for r in found["results"]:
        mark = " [fits]" if r.get("fits") else " [doesn't fit]" if r.get("fits") is False else ""
        where = f"{p['source']}/{r['path']}" + (f" (lines {r['lines']})" if r["lines"] else "")
        summary = r["note"].split("Key words:")[0].strip().replace("\n", " ")
        lines.append(f"- {where}{mark} meaning {r['meaning']:.2f}{' + words' if r['words'] else ''}\n  {summary}")
    return "\n".join(lines)


# ---------- what Claude sees ----------

S, N, B, A = {"type": "string"}, {"type": "number"}, {"type": "boolean"}, {"type": "array"}
G = {"type": "string", "description": "Image AI group (one per game or project) by name; default: the one "
     "picked on its page. image_groups lists them."}


def tool(name, function, description, properties=None, required=()):
    return {"name": name, "function": function, "description": description,
            "inputSchema": {"type": "object", "properties": properties or {}, "required": list(required)}}


TOOLS = [
    tool("aihub_status", status, "Which AI Hub tools are running and how much memory each uses."),
    tool("image_groups", image_groups, "Image AI's groups, one per game or project (e.g. Becky), and which is "
         "picked. Each keeps its own pictures, Staging and workflows; themes are shared by all."),
    tool("image_themes", image_themes, "Image AI's themes (id, name, what each is for), shared by every group."),
    tool("image_make", image_make, "Make pictures with Image AI: a theme id and the prompt (just the subject; the "
         "theme adds its style). Queued; pass wait_seconds to wait for them.",
         {"theme": S, "prompt": S, "count": N, "wait_seconds": N, "group": G}, ("theme", "prompt")),
    tool("image_job", image_job, "How a picture job is going (and its picture ids when done).",
         {"job": S, "wait_seconds": N}, ("job",)),
    tool("image_workflow_run", image_workflow_run, "Save a workflow (a list of items) and start it: each item is "
         "{theme, prompt, count, name}; its pictures go to Staging under its name. Re-using a name replaces "
         "that workflow. For bulk runs (dozens of characters or items).",
         {"name": S, "items": {"type": "array", "items": {"type": "object"}}, "start": B, "group": G},
         ("name", "items")),
    tool("image_workflow_status", image_workflow_status, "How a workflow run is going (by workflow id), with any "
         "problems. wait_seconds waits until it finishes (up to 10 minutes per call).",
         {"workflow": S, "wait_seconds": N, "group": G}, ("workflow",)),
    tool("image_staging", image_staging, "Staging sets, or one set's picture ids (staging = its folder name).",
         {"staging": S, "group": G}),
    tool("image_save_pictures", image_save_pictures, "Save pictures (by id) as PNG files in a folder on this "
         "computer, to look at them or to give them to 3D AI.", {"ids": A, "folder": S}, ("ids", "folder")),
    tool("image_approve", image_approve, "Move chosen pictures (ids: from Staging or freshly made) to the Library under a name; says how many moved.",
         {"ids": A, "name": S, "group": G}, ("ids", "name")),
    tool("mesh_make", mesh_make, "Make 3D models (GLB, TRELLIS.2) from one picture file. Several versions of the "
         "same name go into one model in the 3D Library. About 50 s each once TRELLIS is loaded.",
         {"picture": S, "name": S, "versions": N}, ("picture", "name")),
    tool("mesh_bulk", mesh_bulk, "A 3D model for every picture in a folder, named from the file names "
         "(skip_existing skips names already in the 3D Library).",
         {"folder": S, "versions": N, "skip_existing": B}, ("folder",)),
    tool("mesh_status", mesh_status, "3D AI's queue: what's waiting and working, totals, and recent failures. "
         "wait_seconds waits until the queue is empty (up to 10 minutes per call).", {"wait_seconds": N}),
    tool("mesh_models", mesh_models, "Models in the 3D Library (optionally only names containing a search word).",
         {"search": S}),
    tool("finder_projects", finder_projects, "Finder AI's projects: which folders (codebases) are indexed, and when "
         "each was last built."),
    tool("finder_search", finder_search, "Ask Finder AI which files a task or question is about, before reading "
         "around a codebase. It searches short notes written about every file, by meaning and by words, so plain "
         "words work ('planet rotation', 'how the radio talks to goblins'). Gives full paths, best first, with each "
         "file's note. project: its name; or folder: a folder inside the indexed one (e.g. the repo you're in); "
         "neither works when there's one project. check: have the local model confirm which really fit (slower; "
         "use it when you need to know there's no match). Notes can be out of date by a day's changes.",
         {"question": S, "project": S, "folder": S, "limit": N, "check": B}, ("question",)),
]
BY_NAME = {t["name"]: t for t in TOOLS}


# ---------- MCP over stdio (JSON-RPC 2.0, one message per line) ----------

def reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def handle(msg: dict):
    method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if msg_id is None:
        return  # a notification: nothing to answer
    if method == "initialize":
        return reply(msg_id, {
            "protocolVersion": params.get("protocolVersion", PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "aihub", "version": "1.0"},
            "instructions": "AI Hub runs the user's own AI tools on their Mac: Image AI (pictures from themes, "
                            "Staging, Library), 3D AI (pictures into GLB models) and Finder AI (which files of an "
                            "indexed codebase a task is about: try finder_search before searching a big repo by "
                            "hand). Its queues are shared with the pages the user watches. Check pictures before "
                            "approving them.",
        })
    if method == "ping":
        return reply(msg_id, {})
    if method == "tools/list":
        return reply(msg_id, {"tools": [{k: v for k, v in t.items() if k != "function"} for t in TOOLS]})
    if method == "tools/call":
        found = BY_NAME.get(params.get("name"))
        if found is None:
            return reply(msg_id, error={"code": -32602, "message": f"No tool called {params.get('name')}."})
        try:
            text = found["function"](**(params.get("arguments") or {}))
            return reply(msg_id, {"content": [{"type": "text", "text": text}]})
        except ApiError as err:
            return reply(msg_id, {"content": [{"type": "text", "text": str(err)}], "isError": True})
        except TypeError as err:
            return reply(msg_id, {"content": [{"type": "text", "text": f"Wrong arguments: {err}"}], "isError": True})
    reply(msg_id, error={"code": -32601, "message": f"Unknown method {method}."})


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply(None, error={"code": -32700, "message": "Not JSON."})
            continue
        try:
            handle(msg)
        except Exception as err:  # never die on one bad call
            reply(msg.get("id"), error={"code": -32603, "message": str(err)})


if __name__ == "__main__":
    main()
