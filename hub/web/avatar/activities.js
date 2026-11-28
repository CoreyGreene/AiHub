// Plays her moves (moves.js: plain data, and how a move is written). For each key of a move, her pose is worked out
// once from her rest pose: her spine and head turned, then her limbs pointed the way the key says, her fingers
// curled, and how far to lower her so her feet (or seat, or knees) are on the floor. Each frame the playing move's
// keys are blended, standing is blended into that by the move's weight, and small endless motions (sway) go on top.
//
// Directions are in her own terms: +x her left, +y up, +z the way she faces.

import * as THREE from "three";
import { aimDelta, findBone } from "./character.js";
import { MOVES, STAND } from "./moves.js";

const V = (x, y, z) => new THREE.Vector3(x, y, z);
const I = new THREE.Quaternion(), euler = new THREE.Euler(), q = new THREE.Quaternion(), q2 = new THREE.Quaternion();
const RAD = Math.PI / 180;
const SIDES = { Left: 1, Right: -1 };
const LIMBS = [["UpLeg", "Leg"], ["Leg", "Foot"], ["Foot", "ToeBase"], ["Arm", "ForeArm"], ["ForeArm", "Hand"],
               ["Hand", "HandMiddle1"]];  // [part, the joint it points at], hip to toe, shoulder to hand
const BOTH = { UpLegs: "UpLeg", Legs: "Leg", Feet: "Foot", Arms: "Arm", ForeArms: "ForeArm", Hands: "Hand" };
const TURNS = ["Hips", "Spine", "Spine1", "Spine2", "Neck", "Head"];
const FINGERS = { Thumb: 0.35, Index: 1, Middle: 1, Ring: 1, Pinky: 1 };  // how much each curls
const CURL = [70, 85, 60];  // degrees at each joint of a finger, in a fist
const smooth = (u) => u * u * (3 - 2 * u);

export class Activities {
  constructor(character, extra = []) {
    this.ch = character;
    this.bones = {};      // every bone a pose can move, by plain name
    this.restQ = {};      // its rest turn (its own), and (restW) its rest turn in her space
    this.restW = {};
    this.moves = new Map();
    this.atRest(() => {
      this.findBones();
      this.stand = { ...this.buildKey(STAND.pose, false), sway: STAND.sway };
      for (const move of [...MOVES, ...extra]) this.add(move);
    });
    this.book = this.makeBook();
  }

  /** Every move: [{name, title, about, seconds, chance, needs, face, faceYouAt}]. */
  list() { return [...this.moves.values()].map((m) => m.info); }

  /** Add a move (see moves.js). False if it isn't one. */
  add(move) {
    if (!move || typeof move.name !== "string" || !Array.isArray(move.keys) || !move.keys.length) return false;
    try {
      let keys;
      this.atRest(() => {
        keys = move.keys.map((k) => ({ t: Math.max(0, +k.t || 0), ...this.buildKey(k.pose || {}) }))
          .sort((a, b) => a.t - b.t);
      });
      if (keys[0].t > 0) keys.unshift({ t: 0, q: this.stand.q, lift: 0 });  // she starts from standing
      const info = { name: move.name, title: move.title || move.name, about: move.about || "", seconds: move.seconds || [8, 12],
                     chance: move.chance ?? 1, needs: move.needs || null, face: move.face || null, faceYouAt: move.faceYouAt ?? null };
      this.moves.set(move.name, { info, keys, loop: !!move.loop, sway: Array.isArray(move.sway) ? move.sway : [], prop: move.prop || null });
      return true;
    } catch (err) {
      console.warn(`The move "${move.name}" couldn't be read:`, err);
      return false;
    }
  }

  // run fn with her in her rest pose, standing at the middle, unturned (poses are worked out there)
  atRest(fn) {
    const root = this.ch.root, was = [root.position.clone(), root.quaternion.clone(), root.scale.clone()];
    const parent = root.parent;
    root.removeFromParent();
    root.position.set(0, 0, 0); root.quaternion.identity(); root.scale.set(1, 1, 1);
    const turns = Object.entries(this.bones).map(([n, b]) => [b, b.quaternion.clone()]);
    for (const [n, b] of Object.entries(this.bones)) b.quaternion.copy(this.restQ[n]);
    root.updateMatrixWorld(true);
    try { fn(); } finally {
      for (const [b, was] of turns) b.quaternion.copy(was);
      root.position.copy(was[0]); root.quaternion.copy(was[1]); root.scale.copy(was[2]);
      parent?.add(root);
      root.updateMatrixWorld(true);
    }
  }

  findBones() {
    const model = this.ch.model, names = [...TURNS];
    for (const side of Object.keys(SIDES)) {
      for (const part of ["UpLeg", "Leg", "Foot", "ToeBase", "Shoulder", "Arm", "ForeArm", "Hand"]) names.push(side + part);
      for (const f of Object.keys(FINGERS)) for (const n of [1, 2, 3, 4]) names.push(`${side}Hand${f}${n}`);
    }
    for (const n of names) {
      const b = this.ch.bones[n] || findBone(model, n);
      if (!b) continue;
      this.bones[n] = b;
      this.restQ[n] = (this.ch.rest[n] || b.quaternion).clone();
      this.restW[n] = b.getWorldQuaternion(new THREE.Quaternion());
    }
    const at = (n) => this.bones[n]?.getWorldPosition(new THREE.Vector3());
    // feet flat: the way each foot points at rest
    // her shoulders: the way each points at rest (from her chest out to the top of her arm)
    this.shoulderDir = {};
    for (const side of Object.keys(SIDES)) {
      const sh = at(side + "Shoulder"), top = at(side + "Arm");
      if (sh && top) this.shoulderDir[side] = top.sub(sh).normalize();
    }
    this.flat = {};
    for (const side of Object.keys(SIDES)) {
      const foot = at(side + "Foot"), toe = at(side + "ToeBase");
      if (foot && toe) this.flat[side] = toe.sub(foot).normalize();
    }
    // what touches the floor, and how high each of those sits when it does
    const h = this.ch.height;
    // [bone, a spot on it (its own terms; none: the joint itself), how high that sits when it's on the floor]
    this.contacts = [];
    for (const side of Object.keys(SIDES)) {
      for (const part of ["Foot", "ToeBase"]) {  // her soles: the floor under her heel and under her toes
        const p = at(side + part);
        if (p) this.contacts.push([side + part, this.bones[side + part].worldToLocal(V(p.x, 0, p.z)), 0]);
      }
      if (at(side + "Foot")) this.contacts.push([side + "Foot", null, h * 0.03]);  // the back of her heel
      if (at(side + "Leg")) this.contacts.push([side + "Leg", null, h * 0.035]);   // knees
    }
    if (at("Hips")) this.contacts.push(["Hips", null, h * 0.07]);                  // her seat
    // fingers: the axis each joint curls about (towards her palm), in the joint's own terms
    this.curl = {};
    for (const [side, sign] of Object.entries(SIDES)) {
      const wrist = at(side + "Hand"), index = at(`${side}HandIndex1`), pinky = at(`${side}HandPinky1`);
      if (!wrist || !index || !pinky) continue;
      const palm = pinky.sub(wrist).cross(index.sub(wrist)).multiplyScalar(sign).normalize();
      for (const f of Object.keys(FINGERS)) {
        for (const n of [1, 2, 3]) {
          const a = at(`${side}Hand${f}${n}`), b = at(`${side}Hand${f}${n + 1}`);
          if (!a || !b) continue;
          const axis = b.sub(a).normalize().cross(palm).normalize();
          this.curl[`${side}Hand${f}${n}`] = axis.applyQuaternion(this.restW[`${side}Hand${f}${n}`].clone().invert());
        }
      }
    }
  }

  // [bend, turn, tilt] in degrees (in her terms) as a turn of this bone, in the bone's own terms
  turnOf(name, [bend = 0, turn = 0, tilt = 0], out = new THREE.Quaternion()) {
    const w = this.restW[name];
    q2.setFromEuler(euler.set(bend * RAD, turn * RAD, -tilt * RAD, "YXZ"));
    return out.copy(w).invert().multiply(q2).multiply(w);
  }

  /** One key's pose: {q: {bone: its turn from rest}, lift: metres to move her so she's on the floor}. */
  buildKey(pose, onStand = true) {
    const model = this.ch.model, spec = {};
    const full = onStand ? { ...STAND.pose, ...pose } : pose;
    for (const [k, v] of Object.entries(full)) {  // both sides at once: her right mirrors her left
      if (!BOTH[k]) continue;
      for (const [side, sign] of Object.entries(SIDES)) spec[side + BOTH[k]] = v === "flat" ? v : [v[0] * sign, v[1], v[2]];
    }
    for (const [k, v] of Object.entries(full)) if (!BOTH[k]) spec[k] = v;
    for (const [n, b] of Object.entries(this.bones)) b.quaternion.copy(this.restQ[n]);
    const out = {};
    const set = (name, delta) => { out[name] = delta; this.bones[name].quaternion.multiply(delta); };
    for (const name of TURNS) if (spec[name] && this.bones[name]) set(name, this.turnOf(name, spec[name]));
    // an arm raised above level lifts its shoulder with it, as a real one does (up to about 25 degrees, arm straight up)
    for (const side of Object.keys(SIDES)) {
      const want = spec[side + "Arm"], sh = this.bones[side + "Shoulder"], top = this.bones[side + "Arm"];
      if (!Array.isArray(want) || !sh || !top || !this.shoulderDir[side]) continue;
      const up = Math.max(0, V(...want).normalize().y);
      if (up < 0.05) continue;
      const rest = this.shoulderDir[side];
      const lifted = rest.clone().applyAxisAngle(V(0, 0, 1), SIDES[side] * up * 0.45);
      set(side + "Shoulder", aimDelta(model, sh, top, lifted));
    }
    for (const side of Object.keys(SIDES)) {
      for (const [part, to] of LIMBS) {
        const want = spec[side + part], bone = this.bones[side + part], child = this.bones[side + to];
        if (!want || !bone || !child) continue;
        const dir = want === "flat" ? this.flat[side] : V(...want);
        if (dir && dir.lengthSq() > 0) set(side + part, aimDelta(model, bone, child, dir));
      }
      const curl = Math.max(0, Math.min(1, spec[side + "Fingers"] ?? spec.fingers ?? 0));
      for (const [f, much] of Object.entries(FINGERS)) {
        for (const n of [1, 2, 3]) {
          const name = `${side}Hand${f}${n}`;
          if (this.curl[name]) set(name, new THREE.Quaternion().setFromAxisAngle(this.curl[name], curl * much * CURL[n - 1] * RAD));
        }
      }
    }
    model.updateMatrixWorld(true);
    let lift = -Infinity;
    const p = new THREE.Vector3();
    for (const [name, spot, clear] of this.contacts) {
      const bone = this.bones[name];
      lift = Math.max(lift, clear - (spot ? bone.localToWorld(p.copy(spot)) : bone.getWorldPosition(p)).y);
    }
    for (const [n, b] of Object.entries(this.bones)) b.quaternion.copy(this.restQ[n]);
    model.updateMatrixWorld(true);
    return { q: out, lift: Number.isFinite(lift) ? lift : 0 };
  }

  // a move's pose `since` seconds in: {q, lift} (blended between its keys)
  at(move, since) {
    const keys = move.keys, last = keys[keys.length - 1];
    let time = since;
    if (move.loop && last.t > 0) time = since % last.t;
    if (keys.length === 1 || time >= last.t) return last;
    let i = 0;
    while (i < keys.length - 2 && keys[i + 1].t <= time) i++;
    const a = keys[i], b = keys[i + 1];
    const u = smooth(Math.max(0, Math.min(1, (time - a.t) / Math.max(1e-6, b.t - a.t))));
    const out = {};
    for (const name of Object.keys(this.bones)) {
      const qa = a.q[name], qb = b.q[name];
      if (qa || qb) out[name] = (qa || I).clone().slerp(qb || I, u);
    }
    return { q: out, lift: a.lift + (b.lift - a.lift) * u };
  }

  /**
   * Pose her: standing, with each of `layers` ([{name, weight 0..1, since: seconds into it}]) blended over it in
   * turn; all of it `still` of the way (0..1: the rest is an animation playing). t: the time, for sway.
   * Returns how far to move her up (metres; negative: down, sitting).
   */
  pose(layers, still, t) {
    const playing = layers.map((l) => ({ ...l, move: this.moves.get(l.name) })).filter((l) => l.move && l.weight > 0);
    for (const l of playing) l.now = this.at(l.move, l.since);
    let lift = 0, busy = 0;
    for (const l of playing) { lift += (l.now.lift - lift) * l.weight; busy = Math.max(busy, l.weight); }
    if (still > 0) {
      for (const [name, bone] of Object.entries(this.bones)) {
        let turn = this.stand.q[name];
        for (const l of playing) turn = (turn || I).clone().slerp(l.now.q[name] || I, l.weight);
        if (turn) bone.quaternion.multiply(still < 1 ? q.copy(I).slerp(turn, still) : turn);
      }
      this.sway(this.stand.sway, (1 - busy) * still, t, t);
      for (const l of playing) this.sway(l.move.sway, l.weight * still, t, l.since);
    }
    const reading = playing.find((l) => l.move.prop === "book");
    if (this.book) {
      this.book.visible = !!reading && reading.weight * still > 0.6;
      if (this.book.visible) this.holdBook(reading.since);
    }
    return lift * still;
  }

  sway(list, w, t, since) {
    if (w <= 0) return;
    for (const s of list) {
      const bone = this.bones[s.bone];
      if (!bone || (s.from != null && since < s.from) || (s.to != null && since > s.to)) continue;
      let fade = 1;  // ease in and out at the ends of its time
      if (s.from != null) fade = Math.min(fade, (since - s.from) / 0.3);
      if (s.to != null) fade = Math.min(fade, (s.to - since) / 0.3);
      const wave = Math.sin((t * (s.speed || 0.1) + (s.phase || 0)) * 2 * Math.PI) * w * Math.max(0, Math.min(1, fade));
      bone.quaternion.multiply(this.turnOf(s.bone, [(s.bend || 0) * wave, (s.turn || 0) * wave, (s.tilt || 0) * wave], q));
    }
  }

  /** A little open book: its pages face +z, its spine runs up and down. */
  makeBook() {
    const ch = this.ch, h = ch.height;
    const book = new THREE.Group();
    const cover = new THREE.MeshStandardMaterial({ color: 0x6b2a2a, roughness: 0.8 });
    const paper = new THREE.MeshStandardMaterial({ color: 0xf2ede2, roughness: 0.9, side: THREE.DoubleSide });
    const w = h * 0.07, tall = h * 0.098, thick = h * 0.004;
    this.bookSize = { w, tall };
    for (const side of [-1, 1]) {
      const half = new THREE.Group();
      const back = new THREE.Mesh(new THREE.BoxGeometry(w, tall, thick), cover);
      const pages = new THREE.Mesh(new THREE.BoxGeometry(w * 0.94, tall * 0.94, thick * 2.5), paper);
      back.position.x = pages.position.x = side * w / 2;
      pages.position.z = thick * 1.6;
      half.add(back, pages);
      half.rotation.y = -side * 0.3;  // open, like a V towards whoever reads it
      book.add(half);
    }
    const page = new THREE.Mesh(new THREE.PlaneGeometry(w * 0.9, tall * 0.9), paper);
    page.geometry.translate(w * 0.45, 0, 0);
    page.position.z = thick * 3.2;
    book.add(page);
    this.page = page;
    book.visible = false;
    ch.root.add(book);
    return book;
  }

  /** The book between her hands (each frame: it goes where they do), open towards her eyes. */
  holdBook(since) {
    const ch = this.ch, head = ch.bones.Head;
    const l = this.bones.LeftHandMiddle1 || this.bones.LeftHand, r = this.bones.RightHandMiddle1 || this.bones.RightHand;
    if (!l || !r || !head) return;
    ch.root.updateMatrixWorld(true);
    const local = (bone) => ch.root.worldToLocal(bone.getWorldPosition(new THREE.Vector3()));
    const a = local(l), b = local(r), eyes = local(head).add(V(0, ch.height * 0.05, ch.height * 0.03));
    const mid = a.clone().add(b).multiplyScalar(0.5);
    const up = V(0, 1, 0), across = a.sub(b).normalize();
    const face = eyes.clone().sub(mid).normalize();              // from the book to her eyes
    face.sub(across.clone().multiplyScalar(face.dot(across))).normalize();  // square to the line between her hands
    const top = new THREE.Vector3().crossVectors(face, across).normalize();
    if (top.dot(up) < 0) top.negate();
    const side = new THREE.Vector3().crossVectors(top, face).normalize();
    this.book.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(side, top, face));
    this.book.position.copy(mid).add(top.multiplyScalar(this.bookSize.tall * 0.22)).add(face.multiplyScalar(-ch.height * 0.012));
    // a page turns every 7 seconds, taking about a second
    const phase = since % 7;
    this.page.rotation.y = phase < 1.1 ? -Math.PI * smooth(phase / 1.1) : 0;
  }
}
