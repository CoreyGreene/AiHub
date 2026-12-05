// Flatten parts: on a model's page, tap thin parts (a chain, a wire side) to pick them, then
// Flatten swaps each for a flat see-through picture of itself, saved as a new version.
// The server finds the whole part from one tap; the viewer shows the picked parts bright.
//
// A flattened version remembers its source and the taps that picked its parts (seeds). Opening
// it again shows its source with those parts picked: tap one to bring it back, tap others to add
// them, and Save changes that version.

import { api, postJson, showError } from "./api.js";

const viewer = document.getElementById("viewer");
const openButton = document.getElementById("flatten-open");
const box = document.getElementById("flatten-box");
const help = document.getElementById("flatten-help");
const state = document.getElementById("flatten-state");
const go = document.getElementById("flatten-go");
const cancel = document.getElementById("flatten-cancel");
const error = document.getElementById("flatten-error");
const zoomIn = document.getElementById("flatten-zoom-in");
const zoomOut = document.getElementById("flatten-zoom-out");
const zoomReset = document.getElementById("flatten-zoom-reset");

// While picking: { slug, base (the version picked on), url (the shown version's file),
// editing (the flattened version being changed, or ""), seeds, picked, faces, done(version) }
let on = null;
let working = false;
let down = null; // where a press started, to tell a tap from turning the model (and a hold)
let holdTimer = null;
let startFov = 0;
let lastSlug = ""; // the model the camera's kept view belongs to

const route = (slug, version) => `api/models/${encodeURIComponent(slug)}/versions/${version}`;

const HELP_NEW = "Tap a thin part (a chain, a wire side) to pick it; tap it again to drop it. "
  + "Look at it from the front first. Each part becomes one flat picture of itself, in a new version.";
const HELP_EDIT = "Its flat parts are shown bright, as they were before. Tap one to bring it back; "
  + "tap other parts to make them flat too. Save changes this version.";

// Show the button for this version (called whenever the shown version changes). base: the
// version it was flattened from, when it can be picked again there.
export function flattenFor(slug, version, base, done) {
  if (on && on.slug === slug && on.url === version?.url) return; // the page redrew: keep picking
  stopFlatten();
  if (slug !== lastSlug) freeCamera(); // another model: its own start view
  lastSlug = slug;
  const ready = version?.status === "done";
  openButton.hidden = !ready;
  if (!ready) return;
  const editing = Boolean(base);
  openButton.textContent = editing ? "Change flat parts" : "Flatten parts";
  openButton.onclick = () => start({
    slug, url: version.url, done, picked: 0, faces: 0,
    base: editing ? base.id : version.id, editing: editing ? version.id : "",
    seeds: editing ? version.seeds : [],
  });
}

export function stopFlatten(leaving = false) {
  if (leaving) {
    freeCamera();
    lastSlug = "";
  }
  if (!on) return;
  const { slug, base, url } = on;
  close();
  if (viewer.getAttribute("src") !== url) keepCamera(url);
  api(route(slug, base) + "/pick", { method: "DELETE" }).catch(() => {});
}

function close() {
  on = null;
  box.hidden = true;
  openButton.hidden = false;
  viewer.classList.remove("picking");
  viewer.setAttribute("auto-rotate", "");
  for (const name of ["disable-tap", "field-of-view"]) viewer.removeAttribute(name);
}

function start(picking) {
  on = picking;
  box.hidden = false;
  openButton.hidden = true;
  help.textContent = picking.editing ? HELP_EDIT : HELP_NEW;
  go.textContent = picking.editing ? "Save" : "Flatten";
  showError(error, null);
  viewer.removeAttribute("auto-rotate");
  // the auto-spin turns the model itself; undo it (and turn the camera instead, so the view stays)
  // so taps give the model's own coordinates
  const spin = viewer.turntableRotation || 0;
  if (spin) {
    const orbit = viewer.getCameraOrbit();
    viewer.resetTurntableRotation(0);
    viewer.cameraOrbit = `${orbit.theta - spin}rad ${orbit.phi}rad ${orbit.radius}m`;
    viewer.jumpCameraToGoal();
  }
  // taps pick (the viewer would otherwise move its centre to each tap)
  viewer.setAttribute("disable-tap", "");
  startFov = viewer.getFieldOfView();
  viewer.classList.add("picking");
  drawState();
  if (picking.editing) tap(null); // show its source with its parts picked
}

function drawState() {
  const n = on.seeds.length;
  state.textContent = working ? "Finding the part…"
    : n ? `${n} part${n === 1 ? "" : "s"} picked: ${on.picked.toLocaleString()} of ${on.faces.toLocaleString()} triangles become flat.`
    : on.editing ? "Nothing picked: to bring every part back, delete this version instead."
    : "Nothing picked yet.";
  go.disabled = working || !n;
  cancel.disabled = working;
}

function freeCamera() {
  for (const name of ["camera-orbit", "camera-target", "field-of-view"]) viewer.removeAttribute(name);
}

// A new model in the viewer without the camera jumping back to the start (kept while on this model).
function keepCamera(src) {
  const orbit = viewer.getCameraOrbit();
  const target = viewer.getCameraTarget();
  const fov = viewer.getFieldOfView();
  // set as the goal before the swap, so the new model opens where the old one was looked at
  viewer.setAttribute("camera-orbit", `${orbit.theta}rad ${orbit.phi}rad ${orbit.radius}m`);
  viewer.setAttribute("camera-target", `${target.x}m ${target.y}m ${target.z}m`);
  if (on && fov < startFov - 0.1) viewer.setAttribute("field-of-view", `${fov}deg`); // zoomed in
  viewer.addEventListener("load", () => viewer.jumpCameraToGoal(), { once: true });
  viewer.setAttribute("src", src);
}

// Zoom (the wheel, a pinch, ＋) can come close enough to see small parts, on every model.
viewer.setAttribute("min-field-of-view", "4deg");
viewer.addEventListener("load", () => {
  const size = viewer.getDimensions();
  viewer.setAttribute("min-camera-orbit", `auto auto ${0.03 * Math.max(size.x, size.y, size.z)}m`);
});

// Which way the camera looks: from the target out to the camera (the server only needs the line).
function viewLine() {
  const { theta, phi } = viewer.getCameraOrbit();
  return [Math.sin(phi) * Math.sin(theta), Math.cos(phi), Math.sin(phi) * Math.cos(theta)];
}

// ---------- taps, and holding a finger down to aim the zoom ----------

viewer.addEventListener("pointerdown", (e) => {
  clearTimeout(holdTimer);
  if (!on || !e.isPrimary) return (down = null);
  down = { x: e.clientX, y: e.clientY, t: Date.now(), held: false };
  holdTimer = setTimeout(() => aimAt(down), 500);
});

viewer.addEventListener("pointermove", (e) => {
  if (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 8) clearTimeout(holdTimer);
});

viewer.addEventListener("pointerup", async (e) => {
  clearTimeout(holdTimer);
  if (!on || !down || working || down.held) return;
  const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y);
  if (moved > 8 || Date.now() - down.t > 500) return; // that was turning the model
  const hit = hitNear(e.clientX, e.clientY);
  if (!hit) {
    state.textContent = "That missed the model: tap on (or right beside) the part.";
    return;
  }
  await tap([hit.position.x, hit.position.y, hit.position.z]);
});

viewer.addEventListener("pointercancel", () => clearTimeout(holdTimer));

// A finger held still: the view turns to centre that spot, and zoom goes towards it.
function aimAt(press) {
  if (!on || !press) return;
  press.held = true;
  const hit = hitNear(press.x, press.y);
  if (!hit) return;
  const p = hit.position;
  viewer.cameraTarget = `${p.x}m ${p.y}m ${p.z}m`;
  state.textContent = "Aimed there: zoom with ＋ (or pinch, or scroll).";
}

// While picking, the wheel zooms towards the spot under the mouse, which stays where it is (the
// viewer's own wheel zoom goes towards the middle of the view, and small parts slide away).
viewer.addEventListener("wheel", (e) => {
  if (!on) return;
  e.preventDefault();
  e.stopPropagation(); // before it reaches the viewer's own handler
  const lines = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
  const step = Math.max(-200, Math.min(200, e.deltaY * lines));
  const { theta, phi, radius } = viewer.getCameraOrbit();
  const size = viewer.getDimensions();
  const least = 0.03 * Math.max(size.x, size.y, size.z);
  const most = 4 * Math.max(size.x, size.y, size.z);
  const f = Math.min(most, Math.max(least, radius * Math.exp(step * 0.002))) / radius;
  if (Math.abs(f - 1) < 1e-4) return;
  const t = viewer.getCameraTarget();
  const hit = viewer.positionAndNormalFromPoint(e.clientX, e.clientY);
  const p = hit ? hit.position : t;
  // move the camera and its target towards p by f: what's under the mouse stays there
  viewer.cameraTarget = `${p.x + (t.x - p.x) * f}m ${p.y + (t.y - p.y) * f}m ${p.z + (t.z - p.z) * f}m`;
  viewer.cameraOrbit = `${theta}rad ${phi}rad ${radius * f}m`;
  viewer.jumpCameraToGoal();
}, { capture: true, passive: false });

function zoom(steps) {
  if (!on) return;
  viewer.zoom(steps);
}

zoomIn.addEventListener("click", () => zoom(6));
zoomOut.addEventListener("click", () => zoom(-6));
zoomReset.addEventListener("click", () => {
  if (!on) return;
  viewer.removeAttribute("field-of-view");
  viewer.cameraTarget = "auto auto auto";
  const { theta, phi } = viewer.getCameraOrbit();
  viewer.cameraOrbit = `${theta}rad ${phi}rad auto`;
  viewer.fieldOfView = "auto";
});

// The model under the fingertip: of every spot within it, the one nearest the camera (a tap
// between two front wires would otherwise go through to the side behind). Wider if it all missed.
function hitNear(x, y) {
  const { theta, phi, radius } = viewer.getCameraOrbit();
  const t = viewer.getCameraTarget();
  const eye = [t.x + radius * Math.sin(phi) * Math.sin(theta), t.y + radius * Math.cos(phi),
    t.z + radius * Math.sin(phi) * Math.cos(theta)];
  for (const reach of [12, 28]) {
    let best = null, bestDist = Infinity;
    for (let r = 0; r <= reach; r += 4) {
      const steps = r ? Math.round(r * 1.5) : 1;
      for (let i = 0; i < steps; i++) {
        const a = (i / steps) * 2 * Math.PI;
        const hit = viewer.positionAndNormalFromPoint(x + r * Math.cos(a), y + r * Math.sin(a));
        if (!hit) continue;
        const p = hit.position;
        const d = Math.hypot(p.x - eye[0], p.y - eye[1], p.z - eye[2]);
        if (d < bestDist) [best, bestDist] = [hit, d];
      }
    }
    if (best) return best;
  }
  return null;
}

// A tap at point (or none: just show the picked parts) → the parts picked now, and the preview.
async function tap(point) {
  working = true;
  showError(error, null);
  drawState();
  const picking = on;
  try {
    const data = await postJson(route(picking.slug, picking.base) + "/pick",
      { seeds: picking.seeds, tap: point, view: viewLine() });
    if (on !== picking) return; // cancelled meanwhile
    Object.assign(picking, { seeds: data.seeds, picked: data.picked, faces: data.faces });
    // nothing picked on a new flatten: the version as it is; else the preview (picked parts bright)
    keepCamera(data.seeds.length || picking.editing ? data.preview : picking.url);
  } catch (err) {
    showError(error, err);
  } finally {
    working = false;
    if (on) drawState();
  }
}

go.addEventListener("click", async () => {
  if (!on || !on.seeds.length) return;
  const picking = on;
  working = true;
  state.textContent = picking.editing ? "Saving…" : "Flattening…";
  go.disabled = cancel.disabled = true;
  try {
    const data = await postJson(route(picking.slug, picking.base) + "/flatten",
      { seeds: picking.seeds, replace: picking.editing });
    close();
    picking.done(data.version);
  } catch (err) {
    showError(error, err);
  } finally {
    working = false;
    if (on) drawState();
  }
});

cancel.addEventListener("click", () => stopFlatten());
