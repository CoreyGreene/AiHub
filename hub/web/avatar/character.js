// The assistant's 3D character, shared by her desktop window (hub/web/octavia.js) and the viewer on the AI
// Assistant page (apps/talk/web/assistant-viewer.js), so what looks right in the big viewer is exactly what the
// desktop shows, smaller. Sizes here are in metres (her model's own units); each page scales `root` to fit.
//
// Every frame, update() builds her pose from her rest pose up:
//   1. the animation playing (walking, or one picked in the viewer), by its weight
//   2. standing, by however much no animation plays: her rest pose holds the arms out, so they're lowered here,
//      bone by bone, with a little breathing
//   3. talking: her head and upper body move with her voice
//   4. her mouth (mouth.js), opening with her voice

import * as THREE from "three";
import { GLTFLoader } from "../vendor/three/addons/loaders/GLTFLoader.js";
import { Mouth } from "./mouth.js";
import { Activities } from "./activities.js";

const BONES = ["Hips", "Spine", "Spine1", "Spine2", "Neck", "Head", "LeftArm", "LeftForeArm", "LeftHand",
               "RightArm", "RightForeArm", "RightHand", "LeftUpLeg", "LeftLeg", "LeftFoot", "RightUpLeg", "RightLeg",
               "RightFoot"];

// "mixamorig:LeftArm" is "mixamorigLeftArm" once loaded (no colons in names): find a bone by its plain name
export function findBone(model, name) {
  const want = ("mixamorig" + name).toLowerCase();
  let found = null;
  model.traverse((o) => {
    if (!found && o.isBone && o.name.replace(/[^a-z0-9]/gi, "").toLowerCase() === want) found = o;
  });
  return found;
}

// The turn (in the bone's own terms) that points `bone` from its child towards `dir` (in her own space)
export function aimDelta(model, bone, child, dir) {
  model.updateMatrixWorld(true);
  const from = new THREE.Vector3().setFromMatrixPosition(child.matrixWorld)
    .sub(new THREE.Vector3().setFromMatrixPosition(bone.matrixWorld)).normalize();
  const turn = new THREE.Quaternion().setFromUnitVectors(from, dir.clone().normalize());
  const world = bone.getWorldQuaternion(new THREE.Quaternion());
  const parent = bone.parent.getWorldQuaternion(new THREE.Quaternion());
  const local = parent.invert().multiply(turn.multiply(world));
  return bone.quaternion.clone().invert().multiply(local);
}

const euler = new THREE.Euler(), extra = new THREE.Quaternion(), I = new THREE.Quaternion();

export class Character {
  /** Load her: info is the hub's /hub/api/avatar (her model, and where her mouth is). */
  static async load(info) {
    const gltf = await new GLTFLoader().loadAsync(info.model);
    return new Character(gltf, info);
  }

  constructor(gltf, info = {}) {
    this.model = gltf.scene;
    this.model.traverse((o) => {
      if (o.isMesh) o.frustumCulled = false;  // skinned: her bounds move as she walks
    });
    const box = new THREE.Box3().setFromObject(this.model);
    this.height = box.getSize(new THREE.Vector3()).y;  // metres
    this.root = new THREE.Group();
    this.root.add(this.model);

    // standing: arms down by her sides, elbows a little bent (worked out once, from her rest pose)
    this.bones = {};
    for (const n of BONES) this.bones[n] = findBone(this.model, n);
    this.rest = {};
    for (const [n, b] of Object.entries(this.bones)) if (b) this.rest[n] = b.quaternion.clone();
    this.stand = {};
    for (const side of ["Left", "Right"]) {
      const arm = this.bones[side + "Arm"], fore = this.bones[side + "ForeArm"], hand = this.bones[side + "Hand"];
      if (!arm || !fore || !hand) continue;
      const out = side === "Left" ? 1 : -1;  // her left is +x, facing you
      this.stand[side + "Arm"] = aimDelta(this.model, arm, fore, new THREE.Vector3(0.18 * out, -1, 0.04));
      arm.quaternion.multiply(this.stand[side + "Arm"]);
      this.stand[side + "ForeArm"] = aimDelta(this.model, fore, hand, new THREE.Vector3(0.08 * out, -1, 0.3));
      arm.quaternion.copy(this.rest[side + "Arm"]);
    }
    this.model.updateMatrixWorld(true);

    // animations: the model's own, and any added later (addClips)
    this.mixer = new THREE.AnimationMixer(this.model);
    this.clips = new Map();
    this.actions = new Map();
    this.addClips(gltf.animations);
    this.walkName = [...this.clips.keys()].find((n) => n === "Walking_Woman") ||
                    [...this.clips.keys()].find((n) => /walk/i.test(n)) || null;
    this.runName = [...this.clips.keys()].find((n) => /run/i.test(n)) || null;
    this.running = false;  // moving at a run (far to go) rather than a walk
    this.playing = null;  // {name, weight, target}: an animation picked to play (the viewer)
    this.walkWeight = 0;
    this.voice = 0;
    this.mouth = Mouth.find(this, info.mouth);
    this.activities = new Activities(this);
    this.activity = null;  // {name, weight, target, started}: something she's doing (sitting, reading...)
    this.lift = 0;         // how far she's lowered (sitting), metres: each page moves her root by it
  }

  /** Start doing something (Activities.NAMES), or null to stop. fast: stop at once (you spoke to her). */
  doActivity(name, { fast = false } = {}) {
    if (this.activity && this.activity.name !== name) {
      this.activity.target = 0;
      this.activity.rate = fast ? 8 : 2.5;
      this.leaving = this.activity;
    }
    if (!name) return;
    this.activity = { name, weight: 0, target: 1, rate: 2.5, started: null };  // started: at the next update's t
  }

  /** What she's doing (its name), or null. */
  get doing() { return this.activity?.target ? this.activity.name : null; }

  /** Her mouth was marked again (the viewer): make it afresh there. */
  setMouth(spot) {
    for (const [name, q] of Object.entries(this.rest)) this.bones[name].quaternion.copy(q);  // made from her rest pose
    this.mixer.stopAllAction();
    this.mouth?.remove();
    this.mouth = Mouth.find(this, spot);
    for (const action of this.actions.values()) action.play();
  }

  addClips(clips) {
    for (const clip of clips) {
      this.clips.set(clip.name, clip);
      const action = this.mixer.clipAction(clip);
      action.play();
      action.setEffectiveWeight(0);
      this.actions.set(clip.name, action);
    }
  }

  /** Play an animation by name (looping), or null for none: it blends in and out over a moment. */
  play(name, { loop = true, speed = 1 } = {}) {
    if (this.playing && this.playing.name !== name) this.playing.target = 0;
    if (!name) return;
    const action = this.actions.get(name);
    if (!action) return;
    action.setLoop(loop ? THREE.LoopRepeat : THREE.LoopOnce, Infinity);
    action.clampWhenFinished = !loop;
    action.timeScale = speed;
    if (!this.playing || this.playing.name !== name) {
      action.reset();
      action.play();
      this.fading = this.playing;  // the one before fades out
      this.playing = { name, weight: 0, target: 1 };
    } else this.playing.target = 1;
  }

  set paused(value) {
    for (const action of this.actions.values()) action.paused = value;
  }

  /**
   * One frame. dt: seconds since the last; t: seconds (for breathing and such).
   * how: {walk: 0..1 (how much she's walking), run: bool (running, not walking), speaking: bool, voice: 0..1 (her voice's loudness now),
   *       attention: bool (she's looking at you), listening: bool}
   */
  update(dt, t, how = {}) {
    const fade = (from, to, rate) => from + (to - from) * Math.min(1, dt * rate);
    this.walkWeight = fade(this.walkWeight, how.walk || 0, 5);
    if (how.walk) this.running = !!how.run && !!this.runName;
    if (this.playing) this.playing.weight = fade(this.playing.weight, this.playing.target, 5);
    if (this.fading) {
      this.fading.weight = fade(this.fading.weight, 0, 5);
      if (this.fading.weight < 0.01) {
        this.actions.get(this.fading.name)?.setEffectiveWeight(0);
        this.fading = null;
      }
    }
    for (const [name, action] of this.actions) {
      let w = 0;
      if (name === (this.running ? this.runName : this.walkName)) w = this.walkWeight;
      if (this.playing?.name === name) w = Math.max(w, this.playing.weight);
      if (this.fading?.name === name) w = Math.max(w, this.fading.weight);
      action.setEffectiveWeight(w);
    }

    // 1. animations, on top of her rest pose
    for (const [name, q] of Object.entries(this.rest)) this.bones[name].quaternion.copy(q);
    this.mixer.update(dt);

    // 2. standing, by however much nothing plays; or what she's doing (sitting, reading...), as much as she is
    const animated = Math.min(1, this.walkWeight + (this.playing?.weight || 0) + (this.fading?.weight || 0));
    const still = 1 - animated;
    for (const a of [this.activity, this.leaving]) {
      if (!a) continue;
      a.started ??= t;
      a.weight = fade(a.weight, a.target, a.rate);
    }
    if (this.leaving && this.leaving.weight < 0.01) this.leaving = null;
    if (this.activity && !this.activity.target && this.activity.weight < 0.01) this.activity = null;
    const doing = Math.min(1, (this.activity?.weight || 0) + (this.leaving?.weight || 0));
    for (const [name, delta] of Object.entries(this.stand)) {
      this.bones[name].quaternion.multiply(I.clone().slerp(delta, still * (1 - doing)));
    }
    this.lift = 0;
    for (const a of [this.leaving, this.activity]) {
      if (a) this.lift += this.activities.apply(a.name, still * a.weight, t - a.started, t);
    }

    // 3. talking: head and upper body with her voice
    this.voice = fade(this.voice, how.voice || 0, 18);
    const speaking = how.speaking ? 1 : 0, v = this.voice;
    const nod = speaking * (v * 0.16 + Math.sin(t * 7.3) * v * 0.05);
    this.turn("Spine2", Math.sin(t * 1.6) * 0.015 * still + nod * 0.25, Math.sin(t * 0.7) * 0.02 * still, 0);
    this.turn("Head", -nod + (how.attention ? -0.04 : 0) * still,
              (speaking ? Math.sin(t * 2.1) * 0.06 * v : 0) + Math.sin(t * 0.43) * 0.05 * still,
              (how.listening ? 0.06 : 0) * still);

    // 4. her mouth
    this.mouth?.update(speaking ? v : 0, dt);
  }

  turn(name, x, y, z) {
    const b = this.bones[name];
    if (b) b.quaternion.multiply(extra.setFromEuler(euler.set(x, y, z)));
  }

  /** Where her head is, in her own space (metres): for a close-up of her face. */
  headPosition() {
    this.model.updateMatrixWorld(true);
    const p = new THREE.Vector3();
    this.bones.Head?.getWorldPosition(p);
    return this.root.worldToLocal(p);
  }
}
