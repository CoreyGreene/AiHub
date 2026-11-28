// Her mouth: her lips part and move with her voice. Her model has painted lips and no inside to her mouth, so:
//   - her lips themselves move: two shapes are worked out for her face (once, from where her mouth is): "open"
//     (her lower lip, chin and jaw drop, her upper lip lifts a little) and "wide" (the corners of her mouth pull out,
//     or in), and blended in as she speaks;
//   - the inside is a little card set just behind the front of her lips, fixed to her head, on which the gap is
//     drawn exactly as wide and tall as her lips have parted: dark, with her top teeth (they stay put, so more of
//     them shows the wider she opens), and her tongue and bottom teeth once it's open enough.
//
// Where her mouth is, is marked once per model in the AI Assistant page's viewer: `spot` = {center: [x, y, z] in
// her head bone's space, between her lips; width: metres}. update(level) sets how open, from her voice's loudness.

import * as THREE from "three";

const PX = 256;       // the card's picture, pixels across (it's tiny on her face)
const LIP = 0.0002;   // metres: skin this far under the line between her lips, and lower, goes with her jaw
const smoothstep = (a, b, x) => { const u = Math.max(0, Math.min(1, (x - a) / (b - a))); return u * u * (3 - 2 * u); };

export class Mouth {
  /** Her mouth, if it's been marked for this model; else null. */
  static find(character, spot) {
    if (!spot || !character.bones.Head) return null;
    return new Mouth(character, spot);
  }

  constructor(character, spot) {
    this.open = 0;      // how open, following her voice (0..1)
    this.wide = 0;      // corners out (+) or in (-)
    this.time = 0;
    this.spot = spot;
    const head = character.bones.Head, w = this.w = spot.width;
    const c = new THREE.Vector3(...spot.center);
    this.down = w * 0.38;   // how far her lower lip drops, wide open (about a centimetre), and her upper lip lifts
    this.up = w * 0.07;
    this.reach = w * 0.62;  // how far each side of the middle her lips part
    this.meshes = [];       // [{mesh, open, wide}]: her skin, and which of its shapes are these two

    // her skin's two shapes. Each point of her skin is looked at in her head's terms, as her model's file has it
    // (shapes are added there, before her bones move her)
    const crease = [];
    const skins = [];
    character.model.traverse((mesh) => {
      if (!mesh.isSkinnedMesh) return;
      const bone = mesh.skeleton.bones.indexOf(head);
      if (bone >= 0) skins.push([mesh, new THREE.Matrix4().multiplyMatrices(mesh.skeleton.boneInverses[bone], mesh.bindMatrix)]);
    });
    c.y = this.lipLine(skins, c);
    for (const [mesh, toHead] of skins) {
      const fromHead = new THREE.Matrix3().setFromMatrix4(toHead.clone().invert());
      const X = new THREE.Vector3(1, 0, 0).applyMatrix3(fromHead), Y = new THREE.Vector3(0, 1, 0).applyMatrix3(fromHead),
            Z = new THREE.Vector3(0, 0, 1).applyMatrix3(fromHead);
      const pos = mesh.geometry.attributes.position;
      const open = new Float32Array(pos.count * 3), wide = new Float32Array(pos.count * 3);
      const p = new THREE.Vector3(), d = new THREE.Vector3();
      for (let i = 0; i < pos.count; i++) {
        p.fromBufferAttribute(pos, i).applyMatrix4(toHead).sub(c);
        if (Math.abs(p.x) > w * 1.3 || p.y > w * 0.7 || p.y < -w * 1.8 || p.z < -w * 0.7) continue;  // not her mouth or chin
        if (Math.abs(p.y) < w * 0.1 && Math.abs(p.x) < w * 0.8) crease.push([p.x, p.z]);
        if (p.y >= -LIP) {  // her upper lip: up a little, less the further above the line
          d.copy(Y).multiplyScalar(this.up * this.parted(p.x) * (1 - smoothstep(0, w * 0.5, p.y)));
        } else {            // her lower lip, chin and jaw: down (and a touch back), a wider part of her face lower down
          const below = -p.y;
          const across = w * (0.62 + 0.45 * smoothstep(0, w * 1.3, below));
          const amount = this.down * Math.max(0, 1 - (p.x / across) ** 2) ** 1.3
            * (1 - 0.6 * smoothstep(w * 0.4, w * 1.3, below)) * (1 - smoothstep(w * 1.25, w * 1.75, below));
          d.copy(Y).multiplyScalar(-amount).addScaledVector(Z, -0.18 * amount);
        }
        d.toArray(open, i * 3);
        const corner = Math.exp(-((p.y / (w * 0.4)) ** 2)) * smoothstep(w * 0.1, w * 0.6, Math.abs(p.x))
          * (1 - smoothstep(w * 0.75, w * 1.25, Math.abs(p.x)));
        d.copy(X).multiplyScalar(Math.sign(p.x) * w * 0.08 * corner).toArray(wide, i * 3);
      }
      const geo = mesh.geometry, shapes = (geo.morphAttributes.position ||= []);
      shapes.push(new THREE.BufferAttribute(open, 3), new THREE.BufferAttribute(wide, 3));
      geo.morphTargetsRelative = true;
      mesh.updateMorphTargets();
      mesh.material.needsUpdate = true;
      this.meshes.push({ mesh, open: shapes.length - 2, wide: shapes.length - 1 });
    }

    // the card: across her mouth, curved back at the sides as her lips are (fitted to the crease between them),
    // standing just in front of where her lips meet
    let a = 0, b = 0;
    if (crease.length > 3) {  // least squares: z = a + b x^2
      let n = 0, sx = 0, sxx = 0, sz = 0, sxz = 0;
      for (const [x, z] of crease) { const q = x * x; n++; sx += q; sxx += q * q; sz += z; sxz += q * z; }
      const det = n * sxx - sx * sx;
      if (Math.abs(det) > 1e-18) { b = (n * sxz - sx * sz) / det; a = (sz - b * sx) / n; }
    }
    this.across = w * 1.6;                       // the card: this wide,
    this.top = this.up + w * 0.06;               // from this far above the line
    this.tall = this.top + this.down + w * 0.07; // ... this tall
    const geo = new THREE.PlaneGeometry(this.across, this.tall, 24, 1);
    geo.translate(0, this.top - this.tall / 2, 0);
    const at = geo.attributes.position;
    for (let i = 0; i < at.count; i++) at.setZ(i, a + b * at.getX(i) ** 2 + w * 0.06);
    this.canvas = document.createElement("canvas");
    this.canvas.width = PX;
    this.canvas.height = Math.round(PX * this.tall / this.across);
    this.scale = PX / this.across;  // pixels a metre
    this.picture = new THREE.CanvasTexture(this.canvas);
    this.picture.colorSpace = THREE.SRGBColorSpace;
    this.card = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ map: this.picture, transparent: true, depthWrite: false }));
    this.card.position.copy(c);
    this.card.renderOrder = 2;
    this.card.frustumCulled = false;
    head.add(this.card);
    this.drawn = "";
    this.draw(0, 0);
  }

  // The height of the line between her lips, near where her mouth was marked (a click is a millimetre out). A
  // model made for this has a level row of points right along that line, and another just under it: the upper of
  // the two fullest rows near the mark. A model without them: as marked.
  lipLine(skins, c) {
    const bin = 0.0001, rows = new Map(), sums = new Map(), p = new THREE.Vector3(), w = this.w;
    for (const [mesh, toHead] of skins) {
      const pos = mesh.geometry.attributes.position;
      for (let i = 0; i < pos.count; i++) {
        p.fromBufferAttribute(pos, i).applyMatrix4(toHead).sub(c);
        if (Math.abs(p.x) > w * 0.6 || Math.abs(p.y) > w * 0.2 || p.z < -w * 0.3) continue;
        const k = Math.round(p.y / bin);
        rows.set(k, (rows.get(k) || 0) + 1);
        sums.set(k, (sums.get(k) || 0) + p.y);
      }
    }
    const count = (k) => (rows.get(k - 1) || 0) + (rows.get(k) || 0) + (rows.get(k + 1) || 0);
    const most = Math.max(0, ...[...rows.keys()].map(count));
    if (most < 30) return c.y;
    const top = Math.max(...[...rows.keys()].filter((k) => count(k) >= most * 0.8));
    return c.y + [top - 1, top, top + 1].reduce((sum, k) => sum + (sums.get(k) || 0), 0) / count(top);  // that row's middle
  }

  // how much her lips part at x across from the middle of her mouth: 1 in the middle, 0 from `reach` out
  parted(x) { return Math.max(0, 1 - (x / this.reach) ** 2) ** 1.3; }

  /** The inside of her mouth, drawn on the card: o from 0 (closed) to 1 (wide open); wide: her corners out or in. */
  draw(o, wide) {
    const g = this.canvas.getContext("2d"), k = this.scale, w = this.w;
    g.clearRect(0, 0, this.canvas.width, this.canvas.height);
    if (o < 0.02) return;
    const X = (x) => (x + this.across / 2) * k, Y = (y) => (this.top - y) * k;  // metres (from the middle of the line) to pixels
    const edge = 0.0003;  // drawn a hair over her lips' edges, so no skin shows between
    const top = (x) => this.up * o * this.parted(x) + edge, bottom = (x) => -(this.down * o * this.parted(x) + LIP * 2 + edge);
    const reach = this.reach * (1 + 0.06 * wide);
    g.save();
    g.beginPath();
    for (let i = 0; i <= 32; i++) { const x = -reach + (2 * reach * i) / 32; g.lineTo(X(x), Y(top(x * this.reach / reach))); }
    for (let i = 32; i >= 0; i--) { const x = -reach + (2 * reach * i) / 32; g.lineTo(X(x), Y(bottom(x * this.reach / reach))); }
    g.closePath();
    g.clip();
    const dark = g.createLinearGradient(0, Y(this.up), 0, Y(-this.down));
    dark.addColorStop(0, "#2c0a13");
    dark.addColorStop(1, "#13040a");
    g.fillStyle = dark;
    g.fillRect(0, 0, this.canvas.width, this.canvas.height);
    const low = bottom(0);  // the top of her lower lip, in the middle
    if (o > 0.3) {  // her tongue, lying low
      g.fillStyle = `rgba(178, 84, 102, ${0.9 * Math.min(1, (o - 0.3) / 0.25)})`;
      g.beginPath();
      g.ellipse(X(0), Y(low + this.down * o * 0.16), w * 0.33 * k, this.down * o * 0.3 * k, 0, 0, Math.PI * 2);
      g.fill();
    }
    // her bottom teeth go with her jaw: just showing over her lower lip, once it's open enough
    if (o > 0.45) this.teeth(g, X, Y, low - w * 0.05, low + w * 0.07 * Math.min(1, (o - 0.45) / 0.3), [0.17, 0.17, 0.17], 0.85);
    // her top teeth stay where they are: her lip lifts and her jaw drops away from them
    this.teeth(g, X, Y, this.up + w * 0.05, -w * 0.085, [0.27, 0.21, 0.22], 1);
    const shade = g.createLinearGradient(0, Y(this.up * o), 0, Y(-w * 0.1));  // her upper lip's shadow on them
    shade.addColorStop(0, "rgba(40, 8, 16, 0.55)");
    shade.addColorStop(1, "rgba(40, 8, 16, 0)");
    g.fillStyle = shade;
    g.fillRect(0, 0, this.canvas.width, this.canvas.height);
    g.restore();
  }

  /** A row of teeth, from `gum` to their biting `edge` (metres up from the line), each `widths` of her mouth's width
   *  from the middle out. Further round, they sit a little higher (top row) and look narrower. */
  teeth(g, X, Y, gum, edge, widths, alpha) {
    const w = this.w, k = this.scale;
    g.save();
    g.globalAlpha = alpha;
    let x = 0;
    for (const part of widths) {
      const across = part * w;
      for (const side of [-1, 1]) {
        const left = side > 0 ? x : -x - across, mid = left + across / 2;
        const bite = edge + (gum - edge) * 0.3 * (mid / this.reach) ** 2;
        const y0 = Math.min(Y(gum), Y(bite)), tall = Math.abs(Y(gum) - Y(bite));
        const light = g.createLinearGradient(0, Y(gum), 0, Y(bite));
        light.addColorStop(0, "#cbbfb9");
        light.addColorStop(0.5, "#f4efe9");
        light.addColorStop(1, "#e7e0d9");
        g.fillStyle = light;
        g.beginPath();
        g.roundRect(X(left) + 0.5, y0, across * k - 1, tall, across * k * 0.25);
        g.fill();
      }
      x += across;
    }
    g.restore();
  }

  /** level: her voice's loudness now, 0..1 (0: not speaking). Quick to open, a little slower to close; quiet speech
   *  already opens it a fair way. As she speaks the corners of her mouth work in and out, so it isn't one shape. */
  update(level, dt) {
    this.time += dt;
    this.open += (level - this.open) * Math.min(1, dt * (level > this.open ? 30 : 15));
    const o = 1 - Math.exp(-3.4 * this.open);
    const talking = Math.min(1, o * 3);
    const want = (Math.sin(this.time * 5.3) * 0.6 + Math.sin(this.time * 8.9 + 1) * 0.4) * talking;
    this.wide += (want - this.wide) * Math.min(1, dt * 12);
    for (const { mesh, open, wide } of this.meshes) {
      mesh.morphTargetInfluences[open] = o;
      mesh.morphTargetInfluences[wide] = this.wide;
    }
    const key = `${Math.round(o * 50)}:${Math.round(this.wide * 8)}`;  // redraw only when it changes enough to see
    if (key !== this.drawn) {
      this.draw(o, this.wide);
      this.picture.needsUpdate = true;
      this.drawn = key;
    }
  }

  /** Take it off her (the mouth was marked again: it's made afresh). */
  remove() {
    for (const { mesh, open } of this.meshes) {
      const geo = mesh.geometry;
      geo.morphAttributes.position.splice(open, 2);
      if (!geo.morphAttributes.position.length) {
        delete geo.morphAttributes.position;
        geo.morphTargetsRelative = false;
      }
      mesh.updateMorphTargets();
      geo.dispose();  // so her skin is sent to the graphics card afresh, without these shapes
      mesh.material.needsUpdate = true;
    }
    this.card.removeFromParent();
    this.card.geometry.dispose();
    this.picture.dispose();
  }
}
