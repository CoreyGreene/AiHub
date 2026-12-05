// Flatten parts: on a model's page, tap thin parts (a chain, a wire side) to pick them, then
// Flatten swaps each for a flat see-through picture of itself, saved as a new version.
// The server finds the whole part from one tap; the viewer shows the picked parts bright.

import { api, postJson, showError } from "./api.js";

const viewer = document.getElementById("viewer");
const openButton = document.getElementById("flatten-open");
const box = document.getElementById("flatten-box");
const state = document.getElementById("flatten-state");
const go = document.getElementById("flatten-go");
const cancel = document.getElementById("flatten-cancel");
const error = document.getElementById("flatten-error");

let on = null; // { slug, version, url, seeds, picked, faces, done(newVersion) } while picking
let working = false;
let down = null; // where a press started, to tell a tap from turning the model

const base = (slug, version) => `api/models/${encodeURIComponent(slug)}/versions/${version}`;

let lastSlug = ""; // the model the camera's kept view belongs to

// Show the button for this version (called whenever the shown version changes).
export function flattenFor(slug, version, url, done) {
  if (on && on.slug === slug && on.version === version) return; // the page redrew: keep picking
  stopFlatten();
  if (slug !== lastSlug) freeCamera(); // another model: its own start view
  lastSlug = slug;
  openButton.hidden = !url;
  openButton.onclick = () => start({ slug, version, url, seeds: [], picked: 0, faces: 0, done });
}

export function stopFlatten(leaving = false) {
  if (leaving) {
    freeCamera();
    lastSlug = "";
  }
  if (!on) return;
  const { slug, version, url } = on;
  on = null;
  box.hidden = true;
  openButton.hidden = false;
  viewer.classList.remove("picking");
  viewer.setAttribute("auto-rotate", "");
  if (viewer.getAttribute("src") !== url) keepCamera(url);
  api(base(slug, version) + "/pick", { method: "DELETE" }).catch(() => {});
}

function start(picking) {
  on = picking;
  box.hidden = false;
  openButton.hidden = true;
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
  viewer.classList.add("picking");
  drawState();
}

function drawState() {
  const n = on.seeds.length;
  state.textContent = working ? "Finding the part…"
    : n ? `${n} part${n === 1 ? "" : "s"} picked: ${on.picked.toLocaleString()} of ${on.faces.toLocaleString()} triangles become flat.`
    : "Nothing picked yet.";
  go.disabled = working || !n;
  cancel.disabled = working;
}

function freeCamera() {
  for (const name of ["camera-orbit", "camera-target"]) viewer.removeAttribute(name);
}

// A new model in the viewer without the camera jumping back to the start (kept while on this model).
function keepCamera(src) {
  const orbit = viewer.getCameraOrbit();
  const target = viewer.getCameraTarget();
  // set as the goal before the swap, so the new model opens where the old one was looked at
  viewer.setAttribute("camera-orbit", `${orbit.theta}rad ${orbit.phi}rad ${orbit.radius}m`);
  viewer.setAttribute("camera-target", `${target.x}m ${target.y}m ${target.z}m`);
  viewer.addEventListener("load", () => viewer.jumpCameraToGoal(), { once: true });
  viewer.setAttribute("src", src);
}

// Which way the camera looks: from the target out to the camera (the server only needs the line).
function viewLine() {
  const { theta, phi } = viewer.getCameraOrbit();
  return [Math.sin(phi) * Math.sin(theta), Math.cos(phi), Math.sin(phi) * Math.cos(theta)];
}

viewer.addEventListener("pointerdown", (e) => {
  down = on ? { x: e.clientX, y: e.clientY, t: Date.now() } : null;
});

viewer.addEventListener("pointerup", async (e) => {
  if (!on || !down || working) return;
  const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y);
  if (moved > 8 || Date.now() - down.t > 600) return; // that was turning the model
  const hit = hitNear(e.clientX, e.clientY);
  if (!hit) {
    state.textContent = "That missed the model: tap on (or right beside) the part.";
    return;
  }
  await tap([hit.position.x, hit.position.y, hit.position.z]);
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

async function tap(point) {
  working = true;
  showError(error, null);
  drawState();
  const picking = on;
  try {
    const data = await postJson(base(picking.slug, picking.version) + "/pick",
      { seeds: picking.seeds, tap: point, view: viewLine() });
    if (on !== picking) return; // cancelled meanwhile
    Object.assign(picking, { seeds: data.seeds, picked: data.picked, faces: data.faces });
    keepCamera(data.seeds.length ? data.preview : picking.url);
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
  state.textContent = "Flattening…";
  go.disabled = cancel.disabled = true;
  try {
    const data = await postJson(base(picking.slug, picking.version) + "/flatten", { seeds: picking.seeds });
    on = null;
    box.hidden = true;
    viewer.classList.remove("picking");
    viewer.setAttribute("auto-rotate", "");
    picking.done(data.version);
  } catch (err) {
    showError(error, err);
  } finally {
    working = false;
    if (on) drawState();
  }
});

cancel.addEventListener("click", stopFlatten);
