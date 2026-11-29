// The AI Assistant page's viewer: the assistant big, to check her animations and her mouth before they're shown
// small on the desktop. Same character code as her desktop window (/hub/avatar/character.js). Drag to turn her.
// Talk test: says a sentence in her voice, and she moves (and her mouth opens) with it, as when she answers.

import * as THREE from "three";
import { Character, surroundings } from "/hub/avatar/character.js";

const $ = (id) => document.getElementById(id);
const box = $("viewer");
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(devicePixelRatio);
box.append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(30, 1, 0.01, 50);
scene.add(new THREE.HemisphereLight(0xffffff, 0x556070, 1.7));
scene.environment = surroundings(renderer);
scene.environmentIntensity = 0.6;
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-0.6, 1.2, 1.5);
scene.add(sun);
const floor = new THREE.Mesh(new THREE.CircleGeometry(0.6, 48),
  new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.25 }));
floor.rotation.x = -Math.PI / 2;
scene.add(floor);

let her = null, view = "body", slow = false, paused = false;
let turnY = 0, dragging = null;
let talking = null;  // the Talk test: {analyser, data, until}

function size() {
  const w = box.clientWidth, h = box.clientHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
new ResizeObserver(size).observe(box);

// the camera: her whole body, or a close-up of her face
const look = { at: new THREE.Vector3(0, 0.9, 0), distance: 4 };
function frame(target) {
  if (!her) return;
  if (target === "face") {
    const head = her.headPosition();
    look.at.set(0, head.y + her.height * 0.04, 0);
    look.distance = her.height * (her.bones.Head ? 0.42 : 1);  // without bones: a guess, from further back
  } else {
    look.at.set(0, her.height * 0.52, 0);
    look.distance = her.height * 2.7;
  }
}

// ---- drag to turn her (or, marking her mouth, click her lips) ----
let marking = false;

async function markMouth(clientX, clientY) {
  marking = false;
  pressed($("mark-mouth"), false);
  const hit = window.viewer.pick(clientX, clientY);
  if (!hit) {
    $("viewer-state").textContent = "That missed her. Mark her mouth, then click right between her lips.";
    return;
  }
  const spot = { center: hit.head, width: +(her.height * 0.0155).toFixed(4) };  // about 2.6 cm on a 1.7 m person
  her.setMouth(spot);
  try {
    const res = await fetch("/hub/api/avatar", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mouth: spot }) });
    if (!res.ok) throw new Error();
    $("viewer-state").textContent = "Her mouth is marked. Try Talk test.";
  } catch {
    $("viewer-state").textContent = "Marked here, but it didn't save (restart AI Hub, then mark it again).";
  }
}

$("mark-mouth").addEventListener("click", () => {
  marking = !marking;
  pressed($("mark-mouth"), marking);
  if (marking) {
    view = "face";
    frame("face");
    turnY = 0;
    $("viewer-state").textContent = "Click right between her lips.";
  }
});

box.addEventListener("pointerdown", (e) => {
  if (marking) return markMouth(e.clientX, e.clientY);
  dragging = { x: e.clientX, turn: turnY };
  box.setPointerCapture(e.pointerId);
  box.style.cursor = "grabbing";
});
box.addEventListener("pointermove", (e) => {
  if (dragging) turnY = dragging.turn + (e.clientX - dragging.x) * 0.01;
});
box.addEventListener("pointerup", () => {
  dragging = null;
  box.style.cursor = "";
});

// ---- the buttons ----
function pressed(button, on) { button.setAttribute("aria-pressed", String(on)); }

$("view-body").addEventListener("click", () => { view = "body"; frame(view); pressed($("view-body"), true); pressed($("view-face"), false); });
$("view-face").addEventListener("click", () => { view = "face"; frame(view); pressed($("view-face"), true); pressed($("view-body"), false); });
$("viewer-pause").addEventListener("click", () => {
  paused = !paused;
  her && (her.paused = paused);
  $("viewer-pause").textContent = paused ? "Play" : "Pause";
});
$("viewer-slow").addEventListener("click", () => { slow = !slow; pressed($("viewer-slow"), slow); });

// ---- everything she can do, in one list: her moves (/hub/avatar/moves.js, and any added), and her model's own ----
const ALWAYS = [
  { id: "stand", name: "Standing", about: "What she does when nothing else is going on: arms down, breathing." },
  { id: "talk", name: "Talking", about: "Her voice moves her head, and opens her mouth (a sentence in her voice)." },
];
const FROM_MODEL = { walking_woman: "Her walk on the desktop.", walking: "Another walk.", running: "When she has far to go." };
let picked = "stand";
let moveInfo = new Map();  // the hub's word on each move: {built_in, off} (turned off: her folder's moves.json)
let removing = "";         // Remove pressed once: press again to be sure

async function loadMoveInfo() {
  try {
    const data = await fetch("/hub/api/avatar/moves", { cache: "no-store" }).then((r) => r.json());
    moveInfo = new Map(data.moves.map((m) => [m.name, m]));
  } catch { /* the hub is restarting */ }
}

function showMoveTools() {
  const m = moveInfo.get(picked);
  $("move-tools").hidden = !m;
  if (!m) return;
  $("move-off").textContent = m.off ? "Turn back on" : "Turn off";
  $("move-remove").hidden = m.built_in;
  $("move-remove").textContent = removing === picked ? "Sure? Remove it" : "Remove";
}

$("move-off").addEventListener("click", async () => {
  const m = moveInfo.get(picked);
  if (!m) return;
  const res = await fetch(`/hub/api/avatar/moves/${m.name}/off`, { method: "POST",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ off: !m.off }) });
  const data = await res.json();
  $("viewer-state").textContent = data.message || data.detail;
  await loadMoveInfo();
  showAnims();
  showMoveTools();
});

$("move-remove").addEventListener("click", async () => {  // two taps: no pop-up
  if (removing !== picked) { removing = picked; return showMoveTools(); }
  removing = "";
  const res = await fetch(`/hub/api/avatar/moves/${picked}`, { method: "DELETE" });
  const data = await res.json();
  $("viewer-state").textContent = data.message || data.detail;
  if (res.ok) {
    her.doActivity(null, { fast: true });
    gone.add(picked);
    picked = "stand";
  }
  await loadMoveInfo();
  showAnims();
  showMoveTools();
});
const gone = new Set();  // removed while this page is open (her character still holds them)

function choose(item) {
  picked = item.id;
  her.play(null);
  her.doActivity(null, { fast: true });
  turnY = 0;
  if (item.clip) her.play(item.clip);
  else if (item.id === "talk") $("talk-test").click();
  else if (item.move) {  // seen from where it shows best: from behind, from the side, or a little turned
    her.doActivity(item.id);
    turnY = item.move.face === "away" ? Math.PI : item.move.needs ? -Math.PI / 2 : 0.5;
    onTheDesktop(item);
  }
  if (item.id === "stand" || item.id === "talk") turnY = 0;
  $("anim-title").textContent = item.name;
  $("viewer-state").textContent = item.about;
  for (const b of $("anims").querySelectorAll(".anim")) pressed(b, b.dataset.id === item.id);
  if (removing !== item.id) removing = "";
  showMoveTools();
}

// a move picked here: she does it on the desktop too, if she's there (the AI Hub app open); else just here
async function onTheDesktop(item) {
  try {
    const res = await fetch("/hub/api/avatar/play", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: item.id }) });
    const said = (await res.json()).detail;
    if (picked !== item.id) return;
    $("viewer-state").textContent = item.about + (res.ok ? " (On the desktop too.)" : said ? ` (Not on the desktop: ${said})` : "");
  } catch { /* the hub is restarting: just here */ }
}

function showAnims() {
  const group = (title, items) => {
    const box = document.createElement("div");
    const h = document.createElement("h3");
    h.textContent = title;
    const list = document.createElement("div");
    list.className = "anim-list";
    for (const item of items) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "anim";
      b.dataset.id = item.id;
      const name = document.createElement("strong");
      name.textContent = item.name;
      const about = document.createElement("span");
      about.textContent = item.about;
      b.append(name, about);
      b.setAttribute("aria-pressed", String(item.id === picked));
      b.addEventListener("click", () => choose(item));
      list.append(b);
    }
    box.append(h, list);
    return box;
  };
  const clips = [...her.clips.keys()].map((clip) => ({ id: `clip:${clip}`, clip, name: clip.replace(/_/g, " "),
    about: FROM_MODEL[clip.toLowerCase()] || "From her 3D model's file." }));
  const moves = her.activities.list().filter((move) => !gone.has(move.name)).map((move) => ({ id: move.name,
    name: move.title + (moveInfo.get(move.name)?.off ? " (off)" : ""), about: move.about, move }));
  $("anims").replaceChildren(group("Her moves", [...ALWAYS, ...moves]),
    group(`From her 3D model (${clips.length})`, clips));
}

// Talk test: a sentence in her voice, played here; its loudness drives her as her voice does on the desktop
let audio = null;
$("talk-test").addEventListener("click", async () => {
  const b = $("talk-test");
  b.disabled = true;
  try {
    const name = document.title.split("·")[1]?.trim() || "your assistant";
    const voice = $("voice")?.value || "";
    const res = await fetch("api/say", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: `Hi, I'm ${name}. This is how my mouth moves when I talk. Pretty good, right?`, voice }) });
    if (!res.ok) throw new Error();
    audio ||= new AudioContext();
    await audio.resume();
    const buffer = await audio.decodeAudioData(await res.arrayBuffer());
    const source = audio.createBufferSource();
    const analyser = audio.createAnalyser();
    analyser.fftSize = 1024;
    source.buffer = buffer;
    source.connect(analyser).connect(audio.destination);
    source.start();
    talking = { analyser, data: new Float32Array(analyser.fftSize), until: performance.now() + buffer.duration * 1000 + 100 };
    $("viewer-state").textContent = "Talking…";
    setTimeout(() => { b.disabled = false; }, buffer.duration * 1000);
  } catch {
    $("viewer-state").textContent = "Couldn't make her voice. Is Talk running?";
    b.disabled = false;
  }
});

function voiceNow() {
  if (!talking) return 0;
  if (performance.now() > talking.until) {
    talking = null;
    $("viewer-state").textContent = "Done talking.";
    return 0;
  }
  talking.analyser.getFloatTimeDomainData(talking.data);
  let sum = 0;
  for (const x of talking.data) sum += x * x;
  return Math.min(1, Math.sqrt(sum / talking.data.length) * 5.5);  // about what Talk's live feed gives
}

// ---- every frame ----
let last = performance.now(), clock = 0;  // clock: her time, seconds (slowed by Slow, stopped by Pause)
const eye = new THREE.Vector3();

function draw(now) {
  const dt = paused ? 0 : Math.max(0, Math.min(0.1, (now - last) / 1000)) * (slow ? 0.35 : 1);
  last = now;
  clock += dt;
  if (her) {
    const voice = voiceNow();
    her.update(dt, clock, { speaking: !!talking, voice, attention: true });
    // as on the desktop: a move may turn her to you partway through; here a move that ends plays again
    const move = her.doing && her.activities.list().find((m) => m.name === her.doing);
    if (move?.faceYouAt != null && her.since > move.faceYouAt) turnY += (0 - turnY) * Math.min(1, dt * 8);
    if (move && move.seconds[0] === move.seconds[1] && her.since > move.seconds[1] + 1) {
      her.doActivity(null, { fast: true });
      her.doActivity(move.name);
      turnY = move.face === "away" ? Math.PI : move.needs ? -Math.PI / 2 : 0.5;
    }
    her.root.rotation.y = turnY;
    her.root.position.y = her.lift;  // sitting: lower
  }
  eye.set(0, look.at.y + look.distance * 0.06, look.distance);
  camera.position.lerp(eye, 0.15);
  camera.lookAt(look.at);
  renderer.render(scene, camera);
}

function tick(now) {
  requestAnimationFrame(tick);
  if (box.clientWidth) draw(now);  // not while the Animations tab is hidden
  else last = now;
}

// for checking her where the page isn't drawing (a hidden tab): run frames now
window.viewer = {
  step(seconds = 0.5) {
    for (let t = 0; t <= seconds * 1000; t += 25) draw(last + 25);
    last = performance.now();
    return !!her;
  },
  get her() { return her; },
  turn(y) { turnY = y; },
  frame(target) { view = target; frame(target); },
  look,  // where the camera looks ({at, distance}): change it for a closer look
  /** The point on her under a spot in the page (client px): {world, head (in her head bone's own space)}, or null. */
  pick(clientX, clientY) {
    const r = renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, camera);
    her.model.updateMatrixWorld(true);
    const hit = ray.intersectObject(her.model, true)[0];
    if (!hit) return null;
    const head = her.bones.Head.worldToLocal(hit.point.clone());
    return { world: hit.point.toArray().map((v) => +v.toFixed(4)), head: head.toArray().map((v) => +v.toFixed(4)),
             uv: hit.uv ? [+hit.uv.x.toFixed(4), +hit.uv.y.toFixed(4)] : null };
  },
  setVoice(level) { talking = level ? { analyser: { getFloatTimeDomainData: (d) => d.fill(level / 5.5) }, data: new Float32Array(4), until: Infinity } : null; },
};

(async () => {
  size();
  requestAnimationFrame(tick);
  try {
    const info = await fetch("/hub/api/avatar").then((r) => r.json());
    if (!info.model) {
      $("viewer-state").textContent = "There's no 3D model yet: see On the desktop below.";
      return;
    }
    her = await Character.load(info);
    scene.add(her.root);
    floor.scale.setScalar(her.height / 1.7);
    frame(view);
    camera.position.set(0, look.at.y, look.distance);
    await loadMoveInfo();
    showAnims();
    $("viewer-state").textContent = her.mouth ? "Ready." : "Ready. Her mouth isn't marked yet: Mark her mouth, then click her lips.";
  } catch (err) {
    console.error(err);
    $("viewer-state").textContent = "Couldn't load her.";
  }
})();
