// The assistant, full screen, for the Octavia iPhone app (Ai-Hub-ios). Her character is the same as on the desktop
// and in the AI Assistant page's Animations tab (avatar/character.js); framed head and shoulders, facing you.
// The app does the listening and plays her voice itself, and tells this page what's happening:
//
//   window.face.set(state, level)   state: idle / listening / thinking / speaking; level: her voice's loudness, 0..1
//
// A line at the bottom glows with the state (green listening, amber thinking, violet speaking).

import * as THREE from "three";
import { Character } from "./avatar/character.js";

const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 3));
document.body.append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(26, 1, 0.01, 50);
scene.add(new THREE.HemisphereLight(0xffffff, 0x556070, 2.2));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-0.6, 1.2, 1.5);
scene.add(sun);

let her = null;
let state = "idle", level = 0;
const GLOW = { listening: "#3ecf8e", thinking: "#f5b942", speaking: "#7c6cff" };

function size() {
  renderer.setSize(innerWidth, innerHeight, false);
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
  if (her) frameHer();
}
addEventListener("resize", size);

// head and shoulders, a little room above her head; further back on a wide screen (landscape)
function frameHer() {
  const head = her.headPosition();
  const look = new THREE.Vector3(0, head.y + her.height * 0.012, 0);  // her face a little above the middle
  const tall = her.height * 0.38;  // how much of her fills the screen's height: from above her hair to mid-chest
  const fit = tall / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)));
  const distance = camera.aspect < 1 ? fit : fit * 1.15;
  camera.position.set(0, look.y + distance * 0.04, distance);
  camera.lookAt(look);
}

window.face = {
  set(next, loudness = 0) {
    state = next;
    level = Math.max(0, Math.min(1, loudness));
    const glow = document.getElementById("glow");
    glow.style.background = GLOW[state] || "transparent";
    glow.style.opacity = state === "speaking" ? String(0.5 + level * 0.5) : "1";
  },
  // for checking her where the page isn't drawing: run frames now
  step(seconds = 0.5) {
    const from = performance.now();
    for (let t = 0; t <= seconds * 1000; t += 25) draw(from + t);
    return !!her;
  },
};

let last = performance.now();
function draw(now) {
  const dt = Math.max(0, Math.min(0.1, (now - last) / 1000));
  last = now;
  if (her) {
    her.update(dt, now / 1000, { speaking: state === "speaking", voice: level, attention: true,
                                 listening: state === "listening" });
  }
  renderer.render(scene, camera);
}

function tick(now) {
  requestAnimationFrame(tick);
  draw(now);
}

(async () => {
  size();
  const info = await fetch("/hub/api/avatar").then((r) => r.json());
  if (!info.model) return;
  her = await Character.load(info);
  scene.add(her.root);
  frameHer();
  requestAnimationFrame(tick);
  window.webkit?.messageHandlers?.face?.postMessage({ ready: true, name: info.file });
})().catch((err) => console.error("She didn't load:", err));
