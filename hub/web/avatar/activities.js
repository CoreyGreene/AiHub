// Things she does on her own, made in code (basic: to be refined, or replaced by real animations later).
// Each is a pose, worked out once from her rest pose by pointing her limbs (like her standing pose), plus a little
// motion on top each frame. Directions are in her own terms: +x her left, +y up, +z the way she faces.
//
//   sit       sits on the floor, legs out, hands in her lap, looking about
//   read      sits and reads a book (a book appears in her hands), turning a page now and then
//   stretch   arms up over her head, leaning side to side
//   look_away nothing special in the pose: the page turns her around, and she looks about
//   shine     reaches forward and rubs in little circles (polishing a Dock icon: the page puts her beside one)
//   trash     bends right over and rummages in the Dock's Trash (the page puts her beside it, only when it has
//             something in it), then straightens, turns to you (the page: after TRASH_LOOK seconds) and throws her
//             arms up: "why haven't you emptied this?"

import * as THREE from "three";
import { aimDelta } from "./character.js";

const V = (x, y, z) => new THREE.Vector3(x, y, z);
const I = new THREE.Quaternion(), euler = new THREE.Euler(), q = new THREE.Quaternion();
const FORWARD = 1;  // the sign that bends her spine forward (her bones' own axes)
export const TRASH_LOOK = 3.5;  // seconds into the Trash one when she turns to you

export class Activities {
  static NAMES = ["sit", "read", "stretch", "look_away", "shine", "trash"];

  constructor(character) {
    this.ch = character;
    const sides = (fn) => ["Left", "Right"].flatMap((side) => fn(side, side === "Left" ? 1 : -1));
    const legsOut = sides((s, out) => [[`${s}UpLeg`, `${s}Leg`, V(0.1 * out, -0.1, 1)], [`${s}Leg`, `${s}Foot`, V(0.08 * out, -0.12, 1)]]);
    this.poses = {
      sit: this.pose([...legsOut,
        ...sides((s, out) => [[`${s}Arm`, `${s}ForeArm`, V(0.3 * out, -0.75, 0.4)], [`${s}ForeArm`, `${s}Hand`, V(0.1 * out, -0.45, 1)]])]),
      read: this.pose([...legsOut,
        ...sides((s, out) => [[`${s}Arm`, `${s}ForeArm`, V(0.3 * out, -0.8, 0.3)], [`${s}ForeArm`, `${s}Hand`, V(-0.3 * out, 0.3, 1)]])]),
      stretch: this.pose(sides((s, out) => [[`${s}Arm`, `${s}ForeArm`, V(0.22 * out, 1, 0.05)], [`${s}ForeArm`, `${s}Hand`, V(0.06 * out, 1, 0)]])),
      look_away: {},
      shine: this.pose([["RightArm", "RightForeArm", V(-0.12, -0.75, 0.7)], ["RightForeArm", "RightHand", V(-0.05, -0.6, 0.8)],
                        ["LeftArm", "LeftForeArm", V(0.2, -1, 0.1)], ["LeftForeArm", "LeftHand", V(0.08, -1, 0.35)]]),
      trash: this.pose(sides((s, out) => [[`${s}Arm`, `${s}ForeArm`, V(0.12 * out, -0.6, 0.8)], [`${s}ForeArm`, `${s}Hand`, V(0.02 * out, -0.75, 0.6)]])),
      why: this.pose(sides((s, out) => [[`${s}Arm`, `${s}ForeArm`, V(0.8 * out, 0.55, 0.25)], [`${s}ForeArm`, `${s}Hand`, V(0.45 * out, 0.85, 0.3)]])),
    };

    // sitting: her hips come down to about knee height off the floor
    character.model.updateMatrixWorld(true);
    const hips = new THREE.Vector3();
    character.bones.Hips?.getWorldPosition(hips);
    this.sitDrop = -(character.root.worldToLocal(hips).y - character.height * 0.07);

    this.book = this.makeBook();
  }

  /** A pose: for each [bone, its child, direction], the turn that points the bone that way (in order, so a
   *  forearm's turn is from where its upper arm points). */
  pose(steps) {
    const ch = this.ch, deltas = {};
    for (const [bone, child, dir] of steps) {
      const b = ch.bones[bone], c = ch.bones[child];
      if (!b || !c) continue;
      deltas[bone] = aimDelta(ch.model, b, c, dir);
      b.quaternion.multiply(deltas[bone]);
    }
    for (const name of Object.keys(deltas)) ch.bones[name].quaternion.copy(ch.rest[name]);
    ch.model.updateMatrixWorld(true);
    return deltas;
  }

  /** A little open book, held in front of her chest (on her upper spine, so it goes where she does). */
  makeBook() {
    const ch = this.ch, h = ch.height, spine = ch.bones.Spine2;
    if (!spine) return null;
    const book = new THREE.Group();
    const cover = new THREE.MeshStandardMaterial({ color: 0x6b2a2a, roughness: 0.8 });
    const paper = new THREE.MeshStandardMaterial({ color: 0xf2ede2, roughness: 0.9 });
    const w = h * 0.075, tall = h * 0.1, thick = h * 0.004;
    for (const side of [-1, 1]) {
      const half = new THREE.Group();
      const back = new THREE.Mesh(new THREE.BoxGeometry(w, tall, thick), cover);
      const pages = new THREE.Mesh(new THREE.BoxGeometry(w * 0.94, tall * 0.94, thick * 2.5), paper);
      back.position.x = pages.position.x = side * w / 2;
      pages.position.z = thick * 1.6;
      half.add(back, pages);
      half.rotation.y = -side * 0.35;  // open, like a V towards her
      book.add(half);
    }
    const page = new THREE.Mesh(new THREE.PlaneGeometry(w * 0.9, tall * 0.9), paper);
    page.geometry.translate(w * 0.45, 0, 0);
    page.position.z = thick * 3.2;
    book.add(page);
    this.page = page;
    // in front of her chest and a little down, tipped towards her face
    ch.model.updateMatrixWorld(true);
    const at = new THREE.Vector3();
    spine.getWorldPosition(at);
    at.add(V(0, -h * 0.13, h * 0.17));
    book.position.copy(spine.worldToLocal(at));
    const turn = spine.getWorldQuaternion(new THREE.Quaternion()).invert();
    book.quaternion.copy(turn).multiply(q.setFromEuler(euler.set(-0.55, Math.PI, 0)));  // its face towards her
    book.visible = false;
    spine.add(book);
    return book;
  }

  /** Put the book between her hands (each frame: it goes where they do), facing her eyes. */
  holdBook() {
    const ch = this.ch, l = ch.bones.LeftHand, r = ch.bones.RightHand, head = ch.bones.Head, spine = ch.bones.Spine2;
    if (!this.book || !l || !r || !head) return;
    ch.model.updateMatrixWorld(true);
    const a = l.getWorldPosition(new THREE.Vector3()), b = r.getWorldPosition(new THREE.Vector3());
    const mid = a.add(b).multiplyScalar(0.5);
    const eyes = head.getWorldPosition(new THREE.Vector3());
    mid.y += ch.height * 0.035 * ch.root.scale.y;  // held by its lower half
    const look = new THREE.Matrix4().lookAt(eyes, mid, new THREE.Vector3(0, 1, 0));  // its pages towards her eyes
    const world = new THREE.Quaternion().setFromRotationMatrix(look).multiply(q.setFromEuler(euler.set(0, Math.PI, 0)));
    this.book.position.copy(spine.worldToLocal(mid));
    this.book.quaternion.copy(spine.getWorldQuaternion(new THREE.Quaternion()).invert().multiply(world));
  }

  turn(name, x, y, z, w) {
    const b = this.ch.bones[name];
    if (b && w) b.quaternion.multiply(q.setFromEuler(euler.set(x * w, y * w, z * w)));
  }

  /** Put her in this activity's pose, w of the way (0..1); `since`: seconds into it; t: the time. How far she's
   *  lowered (metres, for sitting). */
  apply(name, w, since, t) {
    const pose = this.poses[name];
    if (!pose) return 0;
    // the Trash one: peering in, then (having turned to you) arms up
    const peek = name === "trash" ? Math.max(0, Math.min(1, 1 - (since - TRASH_LOOK) / 0.5)) : 1;
    const why = name === "trash" ? Math.max(0, Math.min(1, (since - TRASH_LOOK - 0.4) / 0.35)) : 0;
    for (const [bone, delta] of Object.entries(pose)) this.ch.bones[bone].quaternion.multiply(I.clone().slerp(delta, w * peek));
    if (why) for (const [bone, delta] of Object.entries(this.poses.why)) this.ch.bones[bone].quaternion.multiply(I.clone().slerp(delta, w * why));
    if (this.book && (name === "read" || this.book.visible)) this.book.visible = name === "read" && w > 0.6;
    const f = FORWARD;
    switch (name) {
      case "sit":
        this.turn("Head", Math.sin(t * 0.4) * 0.08, Math.sin(t * 0.23) * 0.5, 0, w);  // looking about
        this.turn("Spine", f * 0.08, 0, 0, w);
        return this.sitDrop * w;
      case "read": {
        this.turn("Head", f * 0.45, Math.sin(t * 0.3) * 0.05, 0, w);  // down at the book
        this.turn("Spine1", f * 0.12, 0, 0, w);
        this.holdBook();
        // a page turns every 7 seconds, taking about a second
        const phase = since % 7;
        if (this.page) this.page.rotation.y = phase < 1 ? -Math.PI * phase : 0;
        return this.sitDrop * w;
      }
      case "stretch":
        this.turn("Spine", 0, 0, Math.sin(since * 1.1) * 0.22, w);   // leaning side to side
        this.turn("Spine2", -f * 0.08, 0, 0, w);                      // a little back
        this.turn("Head", -f * 0.15, 0, Math.sin(since * 1.1) * 0.1, w);
        return 0;
      case "look_away":
        this.turn("Head", Math.sin(t * 0.7) * 0.1, Math.sin(t * 0.45) * 0.7, 0, w);
        return 0;
      case "shine":
        this.turn("Spine", f * 0.2, 0, 0, w);  // bending down to the icon (it's about knee high)
        this.turn("Spine1", f * 0.35, 0, 0, w);
        this.turn("RightForeArm", Math.sin(since * 9) * 0.25, 0, Math.cos(since * 9) * 0.25, w);  // little circles
        this.turn("Head", f * 0.25, 0, 0, w);
        return 0;
      case "trash": {
        const p = w * peek;
        this.turn("Spine", f * 0.35, 0, 0, p);
        this.turn("Spine1", f * 0.35, 0, 0, p);
        this.turn("Spine2", f * 0.25, 0, 0, p);
        this.turn("Head", f * 0.3, Math.sin(since * 1.7) * 0.3, 0, p);
        this.turn("LeftForeArm", Math.sin(since * 5) * 0.3, 0, 0, p);  // rummaging
        this.turn("RightForeArm", Math.cos(since * 4.3) * 0.3, 0, 0, p);
        // "why?!": head tilted, a little lean back, arms bobbing as if to say it again
        this.turn("Head", -f * 0.1, 0, 0.22, w * why);
        this.turn("Spine2", -f * 0.08, 0, 0, w * why);
        this.turn("LeftForeArm", Math.sin(since * 6) * 0.12, 0, 0, w * why);
        this.turn("RightForeArm", Math.sin(since * 6) * 0.12, 0, 0, w * why);
        return 0;
      }
    }
    return 0;
  }
}
