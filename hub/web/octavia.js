// The assistant on the desktop. Her 3D character (hub/web/avatar/character.js, the same as the AI Assistant page's
// viewer, only smaller) stands on the bottom edge of a see-through window that spans the screen. On her own she
// stands, breathes and now and then walks somewhere (how often: Still / Calm / Lively). When you talk to her (Talk's
// Always listening), she stops, turns to face you, and while she answers she moves with her voice and her mouth
// opens with it (/talk/api/live: {state, level}).
//
// Told where to go (Talk's go_to, or the AI Assistant page's buttons: /hub/api/avatar/events), she walks there,
// even mid-conversation: left, right or middle, where she stays a while; or the other monitor: as she sets off, the
// Mac app opens this page on that screen too (?arrive=left|right: she waits off that edge); as she runs off this
// screen's edge, that page shows her coming onto its own at the same time (mirror), and once she's off this one,
// that page is hers (takeOver) and this one closes. If that page wasn't ready in time: her window moves there,
// and she walks in from its edge.
//
// On her own, now and then, instead of a walk she does something (avatar/activities.js): sits on the floor, reads,
// stretches, turns to look away; and on the screen with the Dock, polishes a Dock icon or looks in the Trash (the
// Mac app says where they are: setDock). Talking to her stops it at once: she stands and turns to you.
//
// Double-click her and she reaches up and grabs the pointer: she hangs from it, swinging, as you move it; click to
// let go and she falls to the floor. Her window covers the screen; the Mac app lets clicks through but on her.

import * as THREE from "three";
import { Character, surroundings } from "./avatar/character.js";

const GROUND = 6;            // px from the bottom of the window to her feet
const WALK_SPEED = 1.05;     // metres a second at her walking pace
const RUN_SPEED = 3.2;       // ... and running: when she has far to go (more than RUN_FROM of her heights)
const RUN_FROM = 3;
const CORNER_GAP = 0.16;     // sitting in a corner: her middle this far (of her height) from the screen's edge
const ATTENTION =new Set(["listening", "thinking", "speaking"]);
const NEXT_WALK = { still: null, calm: [25, 70], lively: [5, 15] };  // seconds until she walks again
const STAY = 15 * 60 * 1000;  // sent to the left, right or middle: she stays there this long before wandering again

let lively = "calm";
let version = "";  // her model as loaded: when the AI Assistant page picks another, the page reloads
let her = null;    // the Character, once loaded
// where she is on screen. command: why she's walking, if she was told ("left", "leave", "enter", ...)
let me = { x: 0, target: null, facing: 0, nextWalk: Infinity, scale: 1, heightPx: 230, command: null, stayUntil: 0 };
let screens = { count: 1, other: null };  // from the Mac app: how many, and which side the other one is on
let dock = { here: false, icons: [], trash: 0 };  // from the Mac app: the Dock's icons on her screen {name, x, w, y},
                                                 // if it's here, and how many things are in the Trash
let movesGone = new Set();  // removed while this page was open (her character still holds them)
let movesOff = new Set();  // moves turned off (her folder's moves.json): never done on her own
let moves = new Map();  // things she does on her own (avatar/moves.js), by name: how long, how likely, where
const sparkles = [];  // after she polishes an icon
const margin = () => me.scale * 0.6;
const arriving = new URLSearchParams(location.search).get("arrive");  // this page waits for her to cross to it
const app = () => window.webkit?.messageHandlers?.octavia;
let width = innerWidth, height = innerHeight;

// ---- the scene: an orthographic camera in screen pixels, x from the left, y up from the bottom ----
const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true, premultipliedAlpha: true });
renderer.setPixelRatio(devicePixelRatio);
renderer.setClearColor(0x000000, 0);
document.body.append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(0, width, height, 0, -2000, 2000);
camera.position.z = 1000;
scene.add(new THREE.HemisphereLight(0xffffff, 0x556070, 1.7));
scene.environment = surroundings(renderer);
scene.environmentIntensity = 0.6;
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-0.4, 1, 1);
scene.add(sun);

function resize() {
  width = innerWidth;
  height = innerHeight;
  renderer.setSize(width, height);
  Object.assign(camera, { left: 0, right: width, top: height, bottom: 0 });
  camera.updateProjectionMatrix();
  if (her && !me.command) me.x = Math.min(Math.max(me.x, margin()), width - margin());
}
addEventListener("resize", resize);
resize();

// a soft shadow on the ground under her
function shadow() {
  const c = document.createElement("canvas");
  c.width = 128;
  c.height = 32;
  const g = c.getContext("2d");
  g.setTransform(1, 0, 0, 0.25, 0, 0);  // a circle, squashed into an oval
  const grad = g.createRadialGradient(64, 64, 2, 64, 64, 62);
  grad.addColorStop(0, "rgba(0,0,0,0.45)");
  grad.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1),
    new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false }));
  mesh.renderOrder = -1;
  return mesh;
}
const ground = shadow();

// polishing an icon, her hand on its top: an invisible stand-in for the icon, just in front of that hand. What of her
// is behind it isn't drawn, so the real icon (under this see-through window) shows there: her fingers go out of sight
// over its top, as if resting on it, while the cloth hand (nearer you) stays in front
const lid = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ colorWrite: false }));
lid.renderOrder = -2;  // before her
lid.visible = false;
scene.add(lid);
const ICON_ART = 0.78;  // the icon's picture, of the space the Dock gives it (icon.w)

function placeLid() {
  const icon = me.icon, hand = her.activities.bones.RightHand;
  lid.visible = her.doing === "shine" && !!icon && !!hand && (me.faceDir < 0 || me.mirrored);  // that hand is behind
  if (!lid.visible) return;
  const size = (icon.w || 48) * ICON_ART, top = (icon.y || 34) + size / 2;
  her.root.updateMatrixWorld(true);
  const z = hand.getWorldPosition(new THREE.Vector3()).z + 0.04 * me.scale;  // a little in front of her hand
  lid.position.set(icon.x, top - size / 2, z);
  lid.scale.set(size, size, 1);
}

function setSize(heightPx) {
  me.heightPx = heightPx;
  me.scale = heightPx / her.height;  // pixels per metre
  her.root.scale.setScalar(me.scale);
  ground.scale.set(me.scale * 0.9, me.scale * 0.22, 1);
}

async function load() {
  const info = await fetch("/hub/api/avatar").then((r) => r.json());
  version = info.version;
  lively = info.lively;
  if (!info.model) return console.warn("No 3D model for the assistant (avatar in hub/settings.json).");
  her = await Character.load(info);
  moves = new Map(her.activities.list().map((move) => [move.name, move]));
  movesOff = new Set(info.moves_off || []);
  scene.add(ground, her.root);
  setSize(info.height_px);
  const saved = Number(localStorage.getItem("octavia-x"));
  me.x = saved > 0 ? saved : width * 0.82;
  me.nextWalk = soon();
  if (arriving) {  // off the edge she'll come in at, till her other page says where she is
    me.command = "arriving";
    me.x = arriving === "left" ? -margin() * 3 : width + margin() * 3;
    me.facing = arriving === "left" ? Math.PI / 2 : -Math.PI / 2;
  }
  resize();
  requestAnimationFrame(tick);
  if (arriving) app()?.postMessage({ ready: true });
}

function soon() {
  const range = NEXT_WALK[lively];
  return range ? performance.now() + 1000 * (range[0] + Math.random() * (range[1] - range[0])) : Infinity;
}

// ---- Talk, as it happens ----
let talk = { state: "off", level: 0 }, calmSince = -Infinity;
function listen() {
  const live = new EventSource("/talk/api/live");
  live.onmessage = (e) => {
    const next = JSON.parse(e.data);
    if (ATTENTION.has(talk.state) && !ATTENTION.has(next.state)) calmSince = performance.now();
    talk = next;
  };
  live.onerror = () => {  // Talk isn't running (or stopped): try again in a while
    if (live.readyState !== EventSource.CLOSED) return;
    talk = { state: "off", level: 0 };
    setTimeout(listen, 5000);
  };
}
listen();

// ---- doing something on her own ----
function pickSomething(now) {
  const options = [["walk", 4]];
  for (const move of moves.values()) {
    if (movesOff.has(move.name)) continue;
    if (atDock(move) && !(dock.here && dock.icons.length)) continue;  // the Dock is on the other monitor
    if (move.needs === "trash" && !(dock.trash > 0)) continue;       // nothing in it to complain about
    options.push([move.name, move.chance]);  // against a plain walk (4)
  }
  let r = Math.random() * options.reduce((sum, [, w]) => sum + w, 0);
  const [name] = options.find(([, w]) => (r -= w) < 0) || options[0];
  if (name === "walk") {
    const span = width - 2 * margin();
    let x = margin() + Math.random() * span;
    if (Math.abs(x - me.x) < 150) x = me.x + (x > me.x ? 150 : -150) * (Math.random() < 0.5 ? -1 : 1);
    me.target = Math.min(width - margin(), Math.max(margin(), x));
    return;
  }
  if (moves.get(name).needs === "corner") return toTheCorner(name);
  if (atDock(moves.get(name))) return toTheDock(name);
  start(name, now);
}

const atDock = (move) => move.needs === "dock" || move.needs === "trash";

// walk to a corner of the screen (the nearer one, mostly), to sit with her back to its edge, facing in
function toTheCorner(name) {
  const left = Math.random() < (me.x < width / 2 ? 0.8 : 0.2);
  const gap = me.heightPx * CORNER_GAP;  // from the edge to where she stands, so her back meets it as she sits
  me.pending = { name, icon: null, faceDir: left ? 1 : -1 };
  me.target = left ? gap : width - gap;
  me.command = "to_activity";
}

// walk to beside a Dock icon (the Trash, or any other), on the side she comes from; there, face it and start
function toTheDock(name, target = "") {
  {
    const trash = dock.icons.find((i) => /trash|bin/i.test(i.name)) || dock.icons[dock.icons.length - 1];
    const others = dock.icons.filter((i) => i !== trash);
    const forTrash = moves.get(name).needs === "trash";
    const want = target.toLowerCase().trim();  // an icon asked for by name ("Safari"), if it's there
    const named = want && others.find((i) => i.name.toLowerCase() === want)
      || want && others.find((i) => i.name.toLowerCase().includes(want) || want.includes(i.name.toLowerCase()));
    const icon = forTrash ? trash : named || others[Math.floor(Math.random() * others.length)] || trash;
    // how far from it she stands: a move that reaches for the icon (shine) fits itself to the height of its middle,
    // and she stands where her hand is then on its middle
    const middle = (icon.y || 34) - GROUND;
    const fit = her.activities.fit(name, middle / me.scale);
    const reach = fit ? fit.ahead * me.scale : me.heightPx * (forTrash ? 0.28 : 0.32);
    // on the side she comes from (to its left, she polishes it facing right: the move mirrored), if there's room
    let side = me.x < icon.x ? -1 : 1;
    if (icon.x + side * reach < margin() || icon.x + side * reach > width - margin()) side = -side;
    me.pending = { name, icon, faceDir: -side, from: side * reach };
    me.target = icon.x + side * reach;
    me.command = "to_activity";
    app()?.postMessage({ dock: true });  // the Dock may have moved since the Mac app last said: it says again (setDock)
  }
}

// fresh Dock positions while she's on her way to an icon: she heads for where it is now
function dockMoved() {
  const was = me.command === "to_activity" && me.pending?.icon;
  if (!was || !dock.icons?.length) return;
  const same = dock.icons.filter((i) => i.name === was.name)
    .sort((a, b) => Math.abs(a.x - was.x) - Math.abs(b.x - was.x))[0];  // two of one name: the nearer
  if (!same) return;
  me.pending.icon = same;
  me.target = same.x + me.pending.from;
}

function start(name, now) {
  const move = moves.get(name), [lo, hi] = move.seconds;
  her.doActivity(name);
  me.doingSince = now;
  me.doingUntil = now + 1000 * (lo + Math.random() * (hi - lo));
  me.faceAway = move.face === "away";
  me.faceYouAt = move.faceYouAt;
  // polishing an icon from its left, facing right: the move as a mirror image (the same as from its right, reversed:
  // the cloth hand nearer you, the other on top), till she's standing again
  if (name === "shine" && me.faceDir > 0) me.mirrored = true;
}

function finish(now, { fast = false } = {}) {
  const was = her.doing;
  reportPlayed(!fast);
  her.doActivity(null, { fast });
  if (was === "shine" && me.icon && !fast) sparkle(me.icon);
  me.doingUntil = 0;
  me.asked = false;
  me.emptied = false;
  me.faceAway = false;
  me.faceDir = 0;
  me.icon = null;
  me.nextWalk = soon();
}

// a few twinkling stars on the icon she polished
let star = null;
function sparkle(icon, count = 4) {
  if (!star) {
    const c = document.createElement("canvas");
    c.width = c.height = 64;
    const g = c.getContext("2d");
    g.fillStyle = "#fff";
    g.shadowColor = "#fff7c2";
    g.shadowBlur = 10;
    g.beginPath();
    for (let i = 0; i < 8; i++) {  // a four-pointed star
      const r = i % 2 ? 7 : 28, a = (i * Math.PI) / 4;
      g.lineTo(32 + Math.sin(a) * r, 32 - Math.cos(a) * r);
    }
    g.fill();
    star = new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false });
  }
  for (let i = 0; i < count; i++) {
    const s = new THREE.Sprite(star.clone());
    s.position.set(icon.x + (Math.random() - 0.5) * icon.w * 0.8, (icon.y || 34) + (Math.random() - 0.5) * icon.w * 0.6, 400);
    s.userData = { born: performance.now() + i * 180, size: 14 + Math.random() * 10 };
    s.scale.setScalar(0.01);
    scene.add(s);
    sparkles.push(s);
  }
}

function twinkle(now) {
  for (const s of [...sparkles]) {
    const age = (now - s.userData.born) / 1000;
    if (age < 0) continue;
    if (age > 1.4) {
      scene.remove(s);
      sparkles.splice(sparkles.indexOf(s), 1);
      continue;
    }
    s.scale.setScalar(s.userData.size * Math.sin((age / 1.4) * Math.PI));
    s.material.rotation = age * 2;
  }
}

// ---- told where to go ----
function go(place) {
  if (!her || held.state || me.command === "arriving" || me.command === "crossing") return;
  if (me.command === "to_activity") { me.command = null; me.pending = null; reportPlayed(false); }  // was on her way to do one
  stayHere();
  const now = performance.now();
  if (place === "other_monitor") {
    if (!screens.other) return;  // only one screen
    me.command = "leave";
    me.leaving = screens.other;
    me.target = screens.other === "left" ? -margin() * 1.5 : width + margin() * 1.5;  // right off the edge
    if (app()) { app().postMessage({ prepare: me.leaving }); me.partner = "opening"; }  // her page on the other screen
    return;
  }
  me.command = place;
  me.target = { left: margin() * 1.4, right: width - margin() * 1.4, middle: width / 2 }[place];
  me.stayUntil = now + STAY;
}

function arrived(now) {
  const command = me.command;
  me.command = null;
  if (command === "to_activity" && me.pending) {  // beside the Dock icon: face it, and get on with it
    me.faceDir = me.pending.faceDir;
    me.icon = me.pending.icon;
    start(me.pending.name, now);
    me.pending = null;
    return;
  }
  if (command === "leave") {
    if (app()) {
      // the app hands her over to her page on the other screen (if it's ready), else moves her window and calls enter()
      me.command = "crossing";
      me.crossedAt = now;
      app().postMessage({ move: me.leaving, handoff: me.partner === true });
      me.partner = null;
    } else window.octavia.enter(me.leaving);  // not in the app (a browser): come back in where she left
    return;
  }
  if (command === "enter") me.nextWalk = soon();
}

// ---- told to do a move (Talk's move tool): learned first if it's new, then done now, facing you, even while she's
// talking (a move you asked for isn't stopped by your talking to her) ----
// a move asked for has ended: tell the hub (Talk waits for it before saying it's done)
// she was on her way to the other monitor, and is sent elsewhere: her page waiting there isn't wanted
function stayHere() {
  if (me.partner) app()?.postMessage({ stay: true });
  me.partner = null;
}

function reportPlayed(done) {
  const id = me.playId;
  me.playId = "";
  if (id) fetch("/hub/api/avatar/played", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, done }) }).catch(() => {});
}

function doMove(name, move, target = "", playId = "") {
  if (!her || me.command === "arriving" || me.command === "crossing") return;
  if (held.state) { me.playId = playId; return reportPlayed(false); }  // she's being carried: not now
  if (me.command === "leave") { me.command = null; stayHere(); }
  if (her.doing || me.command === "to_activity") finish(performance.now(), { fast: true });  // ends one asked before
  me.playId = playId;
  if (move && !her.activities.add(move)) { console.warn("A move that couldn't be read:", move); return reportPlayed(false); }
  if (move) movesGone.delete(name);  // learned again
  moves = new Map(her.activities.list().filter((m) => !movesGone.has(m.name)).map((m) => [m.name, m]));
  if (!moves.has(name)) { console.warn("No move called", name); return reportPlayed(false); }
  const now = performance.now();
  if (me.command === "to_activity") { me.command = null; me.pending = null; }
  me.target = null;
  me.asked = true;
  if (moves.get(name).needs === "corner") return toTheCorner(name);
  if (atDock(moves.get(name))) {  // a Dock one: walk over to the icon first (only if the Dock is on her screen)
    if (!(dock.here && dock.icons.length)) { console.warn("The Dock isn't on her screen"); return reportPlayed(false); }
    return toTheDock(name, target);
  }
  start(name, now);
}

function listenForCommands() {
  const events = new EventSource("/hub/api/avatar/events");
  events.onmessage = (e) => {
    const said = JSON.parse(e.data);
    if (arriving && me.command === "arriving") return;  // not hers yet: her page on the other screen answers
    if (said.go) go(said.go);
    if (said.play) doMove(said.play, said.move, said.target || "", said.id || "");
    if (said.off) {  // turned off: she stops it if she's doing it on her own
      movesOff = new Set(said.off);
      if (her?.doing && movesOff.has(her.doing) && !me.asked) finish(performance.now(), { fast: true });
    }
    if (said.removed) {  // removed: forgotten, and stopped if she's doing it
      if (her?.doing === said.removed) finish(performance.now(), { fast: true });
      moves.delete(said.removed);
      movesGone.add(said.removed);
    }
  };
  events.onerror = () => {
    if (events.readyState === EventSource.CLOSED) setTimeout(listenForCommands, 5000);
  };
}
listenForCommands();

// ---- picking her up: double-click her, she looks up at the pointer, reaches and grabs it, and hangs from it, swinging,
// wherever you move it. Click to let go: she falls (going on as your hand was: tossed, she flies) and lands in a
// crouch. The Mac app lets clicks through her window everywhere
// but on her: it says where the pointer is (pointer), and this page says when that's on her (over: her pixels) ----
const NOTICE = 0.9;     // seconds: looking up and reaching, before she's lifted
const LIFT = 0.35;      // seconds: from standing to hanging from the pointer
const LAND = 0.35;      // seconds crouched after landing, before she stands up
const SWING_DAMP = 0.55, SWING_PUSH = 1.0;  // swinging from the pointer: how soon it settles, how hard moving pushes
let pointer = null;     // {x, y}: px from the window's left and bottom
let over = false;       // what the Mac app was last told
let onHerNow = false;   // the pointer was on her in the last frame drawn
const held = { state: null, since: 0, angle: 0, spin: 0, px: null, vx: 0, y: 0, vy: 0 };
const gl = renderer.getContext(), pixel = new Uint8Array(4);

addEventListener("mousemove", (e) => { pointer = { x: e.clientX, y: height - e.clientY }; });
addEventListener("dblclick", (e) => {
  if (her && !held.state && onHerNow) pickUp(performance.now());  // (her pixels can only be read as she's drawn)
});
addEventListener("mousedown", () => { if (held.state === "carried") letGo(); });

// is she drawn there (her own pixels, not her shadow)? Read back from the frame just drawn (only then: it's cleared after)
function onHer(at) {
  if (!at || at.x < 0 || at.y < 0 || at.x >= width || at.y >= height) return false;
  const r = devicePixelRatio;
  gl.readPixels(Math.floor(at.x * r), Math.floor(at.y * r), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return pixel[3] > 150;
}

// after each frame: tell the Mac app whether her window should take clicks (only on her, or while she holds on)
function hitTest() {
  const near = pointer && Math.abs(pointer.x - me.x) < me.heightPx && pointer.y < GROUND + me.heightPx * 1.3;
  onHerNow = !!near && onHer(pointer);
  const want = !!held.state || onHerNow;
  if (want !== over) {
    over = want;
    app()?.postMessage({ over });
  }
}

function pickUp(now) {
  if (me.command === "arriving" || me.command === "crossing") return;
  if (me.command === "leave") stayHere();
  if (her.doing || me.command === "to_activity") finish(now, { fast: true });
  me.command = null;
  me.pending = null;
  me.target = null;
  Object.assign(held, { state: "noticing", since: now, angle: 0, spin: 0, px: null, vx: 0, py: null, vy: 0 });
  her.doActivity("grab");
}

function letGo() {
  const at = her.root.position, most = 6 * me.scale;  // (a wild fling: no more than 6 m/s)
  Object.assign(held, { state: "falling", since: performance.now(), y: at.y - GROUND,
                        fx: Math.max(-most, Math.min(most, held.vx * 0.8)), vy: Math.max(-most, Math.min(most, held.vy * 0.8)) });
  me.x = at.x;
  her.doActivity("fall", { fast: true });
}

// her hand (the middle of her fist) in the scene, as she's posed now
function handAt() {
  const b = her.activities.bones.RightHandMiddle1 || her.activities.bones.RightHand;
  her.root.updateMatrixWorld(true);
  return b.getWorldPosition(new THREE.Vector3());
}

function heldFrame(now, dt) {
  const t = (now - held.since) / 1000, speaking = talk.state === "speaking";
  if (held.state === "noticing" && t > NOTICE) Object.assign(held, { state: "lifting", since: now }), her.doActivity("hang");
  if (held.state === "lifting" && t > LIFT) held.state = "carried";
  me.facing += (0 - me.facing) * Math.min(1, dt * 8);  // to face you
  her.update(dt, now / 1000, { speaking, voice: talk.level });
  const stand = new THREE.Vector3(me.x, GROUND + her.lift * me.scale, 0);
  her.root.rotation.set(0, me.facing, 0);
  her.root.position.copy(stand);

  if (held.state === "lifting" || held.state === "carried") {
    // swinging: a pendulum from her hand, pushed by how the pointer speeds up and slows down across
    const p = pointer || { x: me.x, y: GROUND + me.heightPx };
    if (held.px === null) held.px = p.x;
    const vx = held.vx + ((p.x - held.px) / Math.max(dt, 1e-3) - held.vx) * Math.min(1, dt * 12);
    const ax = Math.max(-4000, Math.min(4000, (vx - held.vx) / Math.max(dt, 1e-3)));  // (a sudden stop: not a kick to the sky)
    held.vx = vx;
    held.px = p.x;
    if (held.py === null) held.py = p.y;
    held.vy = held.vy + ((p.y - held.py) / Math.max(dt, 1e-3) - held.vy) * Math.min(1, dt * 12);
    held.py = p.y;
    const L = me.heightPx * 0.85, g = 9.8 * me.scale, tt = now / 1000;
    const breeze = 0.1 * Math.sin(tt * 1.7) + 0.06 * Math.sin(tt * 0.6 + 1);  // never quite still
    held.spin += (-(g / L) * Math.sin(held.angle) - SWING_DAMP * held.spin - SWING_PUSH * ax / L + breeze) * dt;
    held.angle = Math.max(-1.45, Math.min(1.45, held.angle + held.spin * dt));
    // turning a little on her arm, as on a rope, and her legs trailing the swing (knees bending with it)
    her.root.rotation.set(0, me.facing + 0.35 * Math.sin(tt * 0.45) + 0.15 * held.spin, held.angle);
    const lag = Math.max(-1, Math.min(1, held.spin / 3)), A = her.activities;
    for (const [bone, tilt, bend] of [["LeftUpLeg", -16, 8], ["RightUpLeg", -16, 8], ["LeftLeg", -10, -22], ["RightLeg", -10, -22],
                                      ["Spine1", 4, 0], ["Head", -6, 0]]) {
      const b = A.bones[bone];
      if (b) b.quaternion.multiply(A.turnOf(bone, [bend * Math.abs(lag), 0, tilt * lag]));
    }
    // where she hangs: her hand on the pointer (moved from where she stood, as she's lifted)
    her.root.position.add(new THREE.Vector3(p.x, p.y, 0).sub(handAt()));
    her.root.position.y = Math.max(her.root.position.y, GROUND);  // the pointer low down: she's on tiptoe, not underground
    if (held.state === "lifting") {
      const u = smoothstep(t / LIFT);
      her.root.position.lerpVectors(stand, her.root.position.clone(), u);
      her.root.rotation.z *= u;
    }
  }
  if (held.state === "falling") {
    held.vy -= 9.8 * me.scale * dt;
    held.y = Math.max(0, held.y + held.vy * dt);
    me.x += held.fx * dt;
    if (me.x < margin() || me.x > width - margin()) {  // the screen's edge: bounced back off it
      me.x = Math.min(Math.max(me.x, margin()), width - margin());
      held.fx *= -0.4;
    }
    held.angle *= Math.max(0, 1 - dt * 4);  // righting herself as she falls
    her.root.rotation.z = held.angle;
    her.root.position.set(me.x, GROUND + held.y + her.lift * me.scale, 0);
    if (held.y <= 0) {  // landed: in a crouch, as deep as she fell far (and her shadow under her again)
      const hard = Math.min(1, -held.vy / (6 * me.scale));
      Object.assign(held, { state: "landing", since: now, angle: 0 });
      her.doActivity("land", { fast: true });
      her.activity.rate = 16;                // down at once
      her.activity.target = 0.35 + 0.65 * hard;
      her.root.rotation.z = 0;
    }
  }
  if (held.state === "landing") {
    her.root.position.set(me.x, GROUND + her.lift * me.scale, 0);
    const since = (now - held.since) / 1000;
    if (since > LAND && her.doing === "land") her.doActivity(null);  // and up again
    if (since > LAND + 0.6) {  // on her own again
      held.state = null;
      me.nextWalk = soon();
      localStorage.setItem("octavia-x", String(Math.round(me.x)));
    }
  }
  const up = Math.max(0, her.root.position.y - GROUND);  // her shadow, fainter the higher she is
  ground.position.set(her.root.position.x, GROUND + 1, -500);
  ground.material.opacity = Math.max(0, 1 - up / (me.heightPx * 1.5));
  twinkle(now);
  placeLid();
  renderer.render(scene, camera);
  hitTest();
}

const smoothstep = (u) => (u = Math.max(0, Math.min(1, u)), u * u * (3 - 2 * u));

// ---- every frame ----
let last = performance.now(), drawn = 0;

function tick(now) {
  requestAnimationFrame(tick);
  if (now - drawn < 1000 / 40) return;  // 40 frames a second is plenty, and lighter
  frame(now);
}

function frame(now) {
  const dt = Math.max(0, Math.min(0.1, (now - last) / 1000));
  last = drawn = now;
  if (held.state) return heldFrame(now, dt);
  const attention = ATTENTION.has(talk.state) || now - calmSince < 4000;

  // you spoke to her: whatever she was doing on her own, she stops at once (stands, turns to you)
  if (attention && !me.asked && (her.doing || me.command === "to_activity")) {
    if (me.command === "to_activity") { me.command = null; me.pending = null; me.target = null; }
    finish(now, { fast: true });
  }
  if (her.doing && now > me.doingUntil) finish(now);
  // buffing an icon: a glint now and then where she has been rubbing
  if (her.doing === "shine" && me.icon && now - me.doingSince > 1500 && now > (me.glintAt || 0)) {
    me.glintAt = now + 1600 + Math.random() * 1200;
    sparkle(me.icon, 1);
  }
  if (her.doing && me.faceYouAt != null && now - me.doingSince > me.faceYouAt * 1000) me.faceDir = 0;  // turn to you: "why?!"
  // emptying the Trash: once she's rummaged, the Mac app empties it (Finder), and it sparkles
  const emptyAt = her.doing && moves.get(her.doing)?.emptiesTrashAt;
  if (emptyAt != null && !me.emptied && now - me.doingSince > emptyAt * 1000) {
    me.emptied = true;
    const app = window.webkit?.messageHandlers?.octavia;
    if (app) app.postMessage({ emptyTrash: true });
    else console.info("Not in the Mac app: the Trash isn't emptied.");
    if (me.icon) sparkle(me.icon);
    dock.trash = 0;
  }

  // where to go: where she was told, else (not talking, not staying put, not busy) something now and then
  if (me.command === "crossing" && now - me.crossedAt > 5000) window.octavia.enter(me.leaving);  // the app didn't move her
  if (me.command && me.command !== "to_activity" && her.doing) finish(now, { fast: true });  // told to go somewhere
  if (attention && !me.command) me.target = null;
  else if (!me.command && !her.doing && me.target === null && now > me.nextWalk && now > me.stayUntil) pickSomething(now);
  const far = me.target !== null && Math.abs(me.target - me.x) > RUN_FROM * me.heightPx;
  if (me.target !== null && me.runTo !== me.target) { me.run = far; me.runTo = me.target; }  // decided per trip
  const step = (me.run ? RUN_SPEED : WALK_SPEED) * me.scale * dt;
  let walking = false;
  if (me.target !== null) {
    const gap = me.target - me.x;
    if (Math.abs(gap) <= step) {
      me.x = me.target;
      me.target = null;
      me.nextWalk = soon();
      localStorage.setItem("octavia-x", String(Math.round(me.x)));
      arrived(now);
    } else {
      walking = Math.abs(me.facing - Math.sign(gap) * Math.PI / 2) < 0.6;  // turn first, then go
      if (walking) me.x += Math.sign(gap) * step * her.walkWeight;
    }
  }

  // turn: towards where she's going, else towards what she's doing (an icon, away from you), else to you
  const want = me.target !== null ? Math.sign(me.target - me.x) * Math.PI / 2
    : me.faceDir ? me.faceDir * Math.PI / 2 : me.faceAway ? Math.PI : 0;
  if (me.command !== "arriving") me.facing += (want - me.facing) * Math.min(1, dt * (attention ? 12 : 6));  // to you: at once

  // on her way off this screen, to her page on the other one: where she is, past this edge, as she nears it
  if (me.command === "leave" && me.partner === true) {
    const past = me.leaving === "right" ? me.x - width : -me.x;  // how far beyond the edge (negative: not there yet)
    if (past > -margin() * 2) app()?.postMessage({ mirror: { past, facing: me.facing, walking, run: !!me.run } });
  }
  // waiting for her on this screen: she's where her other page says, coming in from the edge
  if (me.command === "arriving" && me.mirror) {
    const m = me.mirror;
    me.x = arriving === "left" ? m.past : width - m.past;
    me.facing = m.facing;
    me.run = m.run;
    walking = m.walking;
  }

  const speaking = talk.state === "speaking";
  her.update(dt, now / 1000, { walk: walking ? 1 : 0, run: me.run, speaking, voice: talk.level, attention,
                               listening: talk.state === "listening" });

  // place her
  her.root.position.set(me.x, GROUND + her.lift * me.scale + (speaking ? her.voice * 0.012 * me.scale : 0), 0);
  twinkle(now);
  her.root.rotation.y = me.facing;
  if (me.mirrored && !her.activity && !her.leaving) me.mirrored = false;  // standing again
  her.root.scale.x = (me.mirrored ? -1 : 1) * me.scale;
  placeLid();
  ground.position.set(me.x, GROUND + 1, -500);
  ground.material.opacity = 1;
  renderer.render(scene, camera);
  hitTest();
}

// ---- changes from the AI Assistant page (or the Mac app's menu): checked every few seconds ----
// her page's own files: edited (tuning her moves), the page reloads to pick them up
const WATCHED = ["octavia.js", "avatar/character.js", "avatar/activities.js", "avatar/moves.js", "avatar/mouth.js"];
let stamps = null;
async function edited() {
  const now = (await Promise.all(WATCHED.map((f) => fetch(f, { method: "HEAD", cache: "no-store" })
    .then((r) => r.headers.get("etag") || r.headers.get("last-modified"))))).join();
  const was = stamps;
  stamps = now;
  return was !== null && was !== now;
}

async function follow() {
  try {
    const info = await fetch("/hub/api/avatar", { cache: "no-store" }).then((r) => r.json());
    if (info.version !== version || await edited()) return location.reload();  // another 3D model, or her files edited
    if (info.lively !== lively) window.octavia.setLively(info.lively);
    if (her && info.height_px !== me.heightPx) setSize(info.height_px);
    const mouth = JSON.stringify(info.mouth || null);
    if (her && mouth !== JSON.stringify(her.mouth?.spot || null)) her.setMouth(info.mouth);  // marked again
  } catch { /* the hub is restarting: next time */ }
}
setInterval(follow, 3000);

// ---- the Mac app's menu, and checking her ----
window.octavia = {
  // for checking her in a page that isn't drawing (a hidden tab): run `seconds` of frames now
  step(seconds = 1, from = performance.now()) {
    if (!her) return null;
    for (let t = 0; t <= seconds * 1000; t += 25) frame(from + t);
    return { x: Math.round(me.x), facing: +me.facing.toFixed(2), walking: +her.walkWeight.toFixed(2), target: me.target,
             doing: her.doing, faceDir: me.faceDir || 0, command: me.command, talk: talk.state };
  },
  // the Mac app: how many screens, and which side of this one the other is on ("left", "right" or null)
  setScreens(info) {
    screens = info;
    fetch("/hub/api/avatar/screens", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ count: info.count }) }).catch(() => {});
  },
  get her() { return her; },
  get me() { return me; },
  // the Mac app: the Dock's icons on her screen ({here, icons: [{name, x, w, y}]}: x across from the left, y up
  // from the bottom, in points), or {here: false} when the Dock is on another screen
  setDock(info) {
    dock = info || { here: false, icons: [], trash: 0 };
    dockMoved();
    fetch("/hub/api/avatar/dock", { method: "POST", headers: { "Content-Type": "application/json" },  // for Talk
      body: JSON.stringify({ here: !!dock.here, trash: dock.trash ?? -1,
                             icons: (dock.icons || []).map((i) => i.name).filter((n) => n && !/^icon$/i.test(n)) }) })
      .catch(() => {});
  },
  // for checking: do one of the things she does on her own, now (a Dock one walks to it first)
  doSomething(name) {
    const now = performance.now();
    if (her.doing) finish(now, { fast: true });
    if (!moves.has(name)) return "no such move";
    if (moves.get(name).needs === "corner") {
      toTheCorner(name);
      return "walking to a corner";
    }
    if (atDock(moves.get(name))) {
      if (!(dock.here && dock.icons.length)) return "no Dock here";
      toTheDock(name);
      return `walking to ${me.pending.icon.name}`;
    }
    start(name, now);
    return name;
  },
  // the Mac app: her page on the other screen is ready, and where she is as she crosses to it
  partnerReady() {
    if (me.partner === "opening" && me.command === "leave") me.partner = true;
  },
  mirror(m) {
    if (me.command !== "arriving") return;
    if (!me.mirror && her) her.walkWeight = 1;  // in her stride already as she shows
    me.mirror = m;
  },
  // she's off her old screen and on this one: this page is hers; she goes on in, at the pace she came
  takeOver() {
    if (me.command !== "arriving") return;
    const from = arriving;
    if (!me.mirror) me.x = from === "left" ? -margin() * 1.5 : width + margin() * 1.5;
    me.mirror = null;
    me.target = from === "left" ? width * 0.25 : width * 0.75;
    me.runTo = me.target;  // keeps running if she was (decided per trip: this is the same one)
    me.facing = from === "left" ? Math.PI / 2 : -Math.PI / 2;
    me.command = "enter";
    if (her) her.walkWeight = 1;
  },
  // the Mac app moved her window to the other screen: she walks in from that side
  enter(side) {
    resize();
    me.x = side === "left" ? -margin() * 1.5 : width + margin() * 1.5;
    me.facing = side === "left" ? Math.PI / 2 : -Math.PI / 2;
    me.target = side === "left" ? width * 0.25 : width * 0.75;
    me.command = "enter";
    if (her) her.walkWeight = 1;  // already walking as she comes in
  },
  // the Mac app: where the pointer is (points from her window's left and bottom), when it moves
  pointer(x, y) { pointer = { x, y }; },
  go,
  doMove,
  setLively(value) {
    if (!(value in NEXT_WALK)) return;
    lively = value;
    me.nextWalk = soon();
  },
};

// in the Mac app: say hello, and it tells us about the screens (setScreens)
window.webkit?.messageHandlers?.octavia?.postMessage({ hello: true });

load().catch((err) => console.error("The assistant didn't load:", err));
