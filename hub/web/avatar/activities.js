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
const HELD = { can: true, cloth: true };  // things a move can put in her hand (moves.js: held)
const CAN_COLORS = [0xc8102e, 0x1f7a3a, 0x2b5fb0, 0xd9d9d9, 0xf2a900];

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
      const build = (list) => {
        const out = list.map((k) => ({ t: Math.max(0, +k.t || 0), ...this.buildKey(k.pose || {}) })).sort((a, b) => a.t - b.t);
        if (out[0].t > 0) out.unshift({ t: 0, q: this.stand.q, lift: 0 });  // she starts from standing
        return out;
      };
      let keys, high = null;
      this.atRest(() => {
        keys = build(move.keys);
        if (Array.isArray(move.reach?.keys) && move.reach.keys.length) high = build(move.reach.keys);
      });
      const info = { name: move.name, title: move.title || move.name, about: move.about || "", seconds: move.seconds || [8, 12],
                     chance: move.chance ?? 1, needs: move.needs || null, face: move.face || null, faceYouAt: move.faceYouAt ?? null,
                     emptiesTrashAt: move.emptiesTrashAt ?? null };
      const held = (Array.isArray(move.held) ? move.held : []).filter((h) => HELD[h?.thing]);
      const reach = high && { keys: high, hand: move.reach.hand === "Left" ? "Left" : "Right" };
      this.moves.set(move.name, { info, keys, reach, level: 0, loop: !!move.loop,
                                  sway: Array.isArray(move.sway) ? move.sway : [], prop: move.prop || null, held });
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
    lift = Number.isFinite(lift) ? lift : 0;
    lift += Math.max(0, Math.min(0.4, Number(full.up) || 0));  // in the air (a jump)
    const hand = {};  // where her hands are (her knuckles), on the floor: metres, her terms
    for (const side of Object.keys(SIDES)) {
      const b = this.bones[side + "HandMiddle1"] || this.bones[side + "Hand"];
      if (b) hand[side] = b.getWorldPosition(new THREE.Vector3()).add(V(0, lift, 0));
    }
    for (const [n, b] of Object.entries(this.bones)) b.quaternion.copy(this.restQ[n]);
    model.updateMatrixWorld(true);
    return { q: out, lift, hand };
  }

  /**
   * A move with `reach` (a second set of keys, with her hand higher) fits itself to something `height` metres up
   * (the top of a Dock icon): how far between its keys and its reach keys she goes (0..1), from then on. Returns
   * where her hand is then: {up, ahead, out} (metres, her terms), or null for a move without it.
   */
  fit(name, height) {
    const m = this.moves.get(name);
    if (!m?.reach) return null;
    const side = m.reach.hand, low = m.keys[m.keys.length - 1].hand[side], high = m.reach.keys[m.reach.keys.length - 1].hand[side];
    if (!low || !high) return null;
    m.level = Math.max(0, Math.min(1, (height - low.y) / Math.max(1e-6, high.y - low.y)));
    const at = low.clone().lerp(high, m.level);
    return { up: at.y, ahead: at.z, out: at.x };
  }

  // a move's pose `since` seconds in: {q, lift} (blended between its keys; and its reach keys, as far as it's fitted)
  at(move, since) {
    const low = this.atKeys(move.keys, move.loop, since);
    if (!move.reach || !(move.level > 0)) return low;
    const high = this.atKeys(move.reach.keys, move.loop, since), u = move.level, out = {};
    for (const name of Object.keys(this.bones)) {
      const qa = low.q[name], qb = high.q[name];
      if (qa || qb) out[name] = (qa || I).clone().slerp(qb || I, u);
    }
    return { q: out, lift: low.lift + (high.lift - low.lift) * u };
  }

  atKeys(keys, loop, since) {
    const last = keys[keys.length - 1];
    let time = since;
    if (loop && last.t > 0) time = since % last.t;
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
    this.holdThings(playing, still, t);
    return lift * still;
  }

  // ---- things in her hands (a move's `held`: a can, a cloth), and ones she has let go of: they fall, bounce, lie on
  // the floor a while, and fade. Held ones are in her space (they go where her hand does); let go, they're in the
  // scene's (they stay where they fell as she walks off) ----
  holdThings(playing, still, t) {
    const dt = Math.max(0, Math.min(0.1, t - (this.lastT ?? t)));
    this.lastT = t;
    this.inHand ??= new Map();  // "move@start|i": {mesh, at (where it was), v (how fast it moves), gone}
    this.loose ??= [];
    const live = new Set();
    for (const l of playing) {
      if (!l.move.held.length || l.weight * still < 0.5) continue;
      const run = `${l.name}@${(t - l.since).toFixed(1)}`;
      l.move.held.forEach((h, i) => {
        const key = `${run}|${i}`, from = h.from ?? 0, to = h.to ?? Infinity;
        if (l.since < from) return;
        let got = this.inHand.get(key);
        live.add(key);
        if (l.since >= to) {  // let go: dropped (it falls), or put away (it goes)
          if (got && !got.gone) {
            got.gone = true;
            if (h.drop) this.letGo(got, h, t); else got.mesh.removeFromParent();
          }
          if (!got) this.inHand.set(key, { gone: true });  // its time was missed (a slow frame): never made
          return;
        }
        if (!got) {
          got = { mesh: this.makeThing(h.thing), at: null, v: V(0, 0, 0), thing: h.thing };
          this.ch.root.add(got.mesh);
          this.inHand.set(key, got);
        }
        this.inHandAt(got, h, dt);
      });
    }
    for (const [key, got] of this.inHand) {  // its move has ended (or she was stopped): gone from her hand
      if (live.has(key)) continue;
      if (!got.gone) got.mesh?.removeFromParent();
      this.inHand.delete(key);
    }
    this.fall(dt, t);
  }

  /** A can (of soda) or a cloth, life-sized to her (a little bigger, to read on the desktop), in metres. */
  makeThing(thing) {
    const k = (this.ch.height / 1.7) * 1.35;
    const fade = (m) => Object.assign(m, { transparent: true });
    if (thing === "cloth") {
      // a rag bunched up under her palm (flat, it would be edge-on to the desktop's side view, and vanish)
      const g = new THREE.SphereGeometry(0.05 * k, 12, 8);
      g.scale(1, 1.15, 0.42);
      const p = g.attributes.position;
      for (let i = 0; i < p.count; i++) {
        // lumpy, from where each point is (so the points along the sphere's seam move together: no cracks)
        const lump = 1 + 0.13 * Math.sin((p.getX(i) * 140 + p.getY(i) * 90) / k) * Math.cos(p.getZ(i) * 260 / k);
        p.setXYZ(i, p.getX(i) * lump, p.getY(i) * lump, p.getZ(i) * lump);
      }
      g.computeVertexNormals();
      const cloth = new THREE.Mesh(g, fade(new THREE.MeshStandardMaterial({ color: 0xf2c230, roughness: 1, flatShading: true })));
      cloth.userData.r = 0.007 * k;
      return cloth;
    }
    const r = 0.033 * k, tall = 0.122 * k;
    const metal = fade(new THREE.MeshStandardMaterial({ color: 0xcfd3d8, metalness: 0.85, roughness: 0.3 }));
    const paint = fade(new THREE.MeshStandardMaterial({ color: CAN_COLORS[Math.floor(Math.random() * CAN_COLORS.length)],
                                                        metalness: 0.45, roughness: 0.35 }));
    const can = new THREE.Group();
    can.add(new THREE.Mesh(new THREE.CylinderGeometry(r, r, tall, 20), [paint, metal, metal]));
    const band = new THREE.Mesh(new THREE.CylinderGeometry(r * 1.01, r * 1.01, tall * 0.22, 20, 1, true),
                                fade(new THREE.MeshStandardMaterial({ color: 0xf4f4f4, roughness: 0.5 })));
    band.position.y = tall * 0.05;
    can.add(band);
    can.userData.r = r;
    return can;
  }

  // a held thing, in her hand this frame: a can in her fist (upright, as the knuckles run), a cloth under her palm
  inHandAt(got, h, dt) {
    const ch = this.ch, side = h.hand === "Left" ? "Left" : "Right";
    const wrist = this.bones[side + "Hand"], mid = this.bones[`${side}HandMiddle1`] || wrist;
    const index = this.bones[`${side}HandIndex1`], pinky = this.bones[`${side}HandPinky1`];
    if (!wrist || !index || !pinky) return;
    ch.root.updateMatrixWorld(true);
    const local = (b) => ch.root.worldToLocal(b.getWorldPosition(new THREE.Vector3()));
    const w = local(wrist), m = local(mid), i = local(index), p = local(pinky);
    const palm = p.clone().sub(w).cross(i.clone().sub(w)).multiplyScalar(SIDES[side]).normalize();
    const r = got.mesh.userData.r, mesh = got.mesh;
    if (got.thing === "cloth") {  // flat against her palm, between it and whatever she's rubbing
      mesh.position.copy(m).lerp(w, 0.35).addScaledVector(palm, r * 3);
      const ahead = m.clone().sub(w);
      ahead.addScaledVector(palm, -ahead.dot(palm));
      if (ahead.lengthSq() < 1e-8) ahead.set(0, 0, 1);
      ahead.normalize();
      const across = new THREE.Vector3().crossVectors(ahead, palm);
      mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(across, ahead, palm));
    } else {
      mesh.position.copy(m).lerp(w, 0.15).addScaledVector(palm, r * 1.1);
      // upright, tipped a little the way her knuckles run (always as if held the right way up)
      const axis = p.clone().sub(i).normalize();
      if (axis.y < 0) axis.negate();
      mesh.quaternion.setFromUnitVectors(V(0, 1, 0), axis.lerp(V(0, 1, 0), 0.75).normalize());
    }
    // how fast it's moving (in the scene), so it flies on when let go
    const world = mesh.getWorldPosition(new THREE.Vector3());
    if (got.at && dt > 0) got.v.copy(world).sub(got.at).divideScalar(dt);
    got.at = world;
  }

  // let go of a held thing: into the scene, moving as her hand was (and thrown, if the move says: her terms, m/s)
  letGo(got, h, t) {
    const root = this.ch.root, scene = root.parent, mesh = got.mesh;
    if (!scene) return mesh.removeFromParent();
    root.updateMatrixWorld(true);
    const s = root.getWorldScale(new THREE.Vector3()).y;  // scene units a metre
    scene.attach(mesh);
    // dropped, it moves on as her hand was; thrown, mostly as the move says (her swing would fling it off the screen)
    const v = got.v.clone().multiplyScalar(Array.isArray(h.throw) ? 0.15 : 1);
    if (Array.isArray(h.throw)) v.add(V(...h.throw).applyQuaternion(root.getWorldQuaternion(new THREE.Quaternion())).multiplyScalar(s));
    const floor = root.getWorldPosition(new THREE.Vector3()).y - this.ch.lift * s;  // her feet are on it
    this.loose.push({ mesh, v, s, floor, r: mesh.userData.r * s, born: t, bounces: 0, spin: (Math.random() < 0.5 ? -1 : 1) * (5 + Math.random() * 5) });
  }

  fall(dt, t) {
    const Z = V(0, 0, 1);
    for (const c of [...this.loose]) {
      const age = t - c.born;
      if (age > 13 || age < 0) {
        c.mesh.removeFromParent();
        this.loose.splice(this.loose.indexOf(c), 1);
        continue;
      }
      if (age > 12) c.mesh.traverse((o) => { if (o.material) for (const m of [].concat(o.material)) m.opacity = 13 - age; });
      const pos = c.mesh.position, rest = c.floor + c.r;  // lying on its side: its middle one radius up
      if (!c.lying) {
        c.v.y -= 9.8 * c.s * dt;
        pos.addScaledVector(c.v, dt);
        c.mesh.rotateOnWorldAxis(Z, c.spin * dt);  // tumbling as it falls
        if (pos.y > rest) continue;
        pos.y = rest;
        if (c.v.y < -1.2 * c.s && c.bounces < 2) {  // a bounce, smaller each time
          c.v.y *= -0.3;
          c.v.x *= 0.55;
          c.v.z *= 0.55;
          c.spin *= -0.5;
          c.bounces++;
          continue;
        }
        c.lying = true;  // down: on its side, sliding to a stop
        const axis = V(0, 1, 0).applyQuaternion(c.mesh.quaternion);
        c.lie = new THREE.Quaternion().setFromUnitVectors(V(0, 1, 0), V(axis.x >= 0 ? 1 : -1, 0, 0));
        c.v.y = 0;
      }
      c.mesh.quaternion.slerp(c.lie, Math.min(1, dt * 14));
      pos.x += c.v.x * dt;
      pos.z += c.v.z * dt;
      c.v.multiplyScalar(Math.max(0, 1 - dt * 5));
    }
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
