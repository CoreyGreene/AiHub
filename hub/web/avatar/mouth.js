// Her mouth: opens and closes with her voice. Her model's lips are only painted on (there's no jaw, no inside, and
// too few points on her face to part them), so the opening is painted too: a "sticker" is cut from her face around
// her mouth (the same triangles, so it follows every curve), fixed to her head, and the mouth opening is drawn on
// it, between her painted lips, as wide and tall as her voice is loud.
//
// Where her mouth is, is marked once per model in the AI Assistant page's viewer: `spot` = {center: [x, y, z] in
// her head bone's space, width: metres}. update(open) sets how open: 0 (closed) to 1 (wide).

import * as THREE from "three";

const SIZE = 256;  // the sticker's picture, in pixels (it's tiny on her face)

export class Mouth {
  /** Her mouth, if it's been marked for this model; else null. */
  static find(character, spot) {
    if (!spot || !character.bones.Head) return null;
    return new Mouth(character, spot);
  }

  constructor(character, spot) {
    this.open = 0;
    this.spot = spot;
    const head = character.bones.Head, w = spot.width;
    const c = new THREE.Vector3(...spot.center);
    // the sticker covers this much of her face around her mouth (her head's own terms, metres)
    this.half = { x: w * 0.95, y: w * 0.75 };

    // cut the triangles of her face around her mouth, in her head's terms (from her rest pose)
    character.model.updateMatrixWorld(true);
    const positions = [];
    const toHead = new THREE.Matrix4().copy(head.matrixWorld).invert();
    const a = new THREE.Vector3(), b = new THREE.Vector3(), d = new THREE.Vector3(), mid = new THREE.Vector3();
    character.model.traverse((mesh) => {
      if (!mesh.isSkinnedMesh) return;
      const pos = mesh.geometry.attributes.position, index = mesh.geometry.index;
      const count = index ? index.count : pos.count;
      const toLocal = new THREE.Matrix4().multiplyMatrices(toHead, mesh.matrixWorld);
      for (let i = 0; i < count; i += 3) {
        const [ia, ib, id] = index ? [index.getX(i), index.getX(i + 1), index.getX(i + 2)] : [i, i + 1, i + 2];
        a.fromBufferAttribute(pos, ia).applyMatrix4(toLocal);
        b.fromBufferAttribute(pos, ib).applyMatrix4(toLocal);
        d.fromBufferAttribute(pos, id).applyMatrix4(toLocal);
        mid.copy(a).add(b).add(d).divideScalar(3).sub(c);
        // near her mouth, on the front of her face (not the back of her head or under her chin)
        if (Math.abs(mid.x) > this.half.x * 1.3 || Math.abs(mid.y) > this.half.y * 1.3 || mid.z < -w * 0.6) continue;
        const normal = new THREE.Vector3().subVectors(b, a).cross(new THREE.Vector3().subVectors(d, a));
        if (normal.z <= 0) continue;  // facing away
        positions.push(...a.toArray(), ...b.toArray(), ...d.toArray());
      }
    });
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    // the picture is laid flat across her mouth: across is x, up is y
    const uv = [];
    for (let i = 0; i < positions.length; i += 3) {
      uv.push((positions[i] - c.x) / (2 * this.half.x) + 0.5, (positions[i + 1] - c.y) / (2 * this.half.y) + 0.5);
    }
    geo.setAttribute("uv", new THREE.Float32BufferAttribute(uv, 2));

    this.canvas = document.createElement("canvas");
    this.canvas.width = this.canvas.height = SIZE;
    this.picture = new THREE.CanvasTexture(this.canvas);
    this.picture.colorSpace = THREE.SRGBColorSpace;
    this.sticker = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({
      map: this.picture, transparent: true, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4,  // on her face, not under it
    }));
    this.sticker.renderOrder = 2;
    this.sticker.frustumCulled = false;
    head.add(this.sticker);
    this.drawn = -1;
    this.draw(0);
  }

  /** The opening, drawn on the sticker: o from 0 (nothing) to 1 (wide). */
  draw(o) {
    const g = this.canvas.getContext("2d"), s = SIZE;
    g.clearRect(0, 0, s, s);
    if (o < 0.02) return;
    // her mouth is about as wide as the sticker's middle two-thirds; open, the gap is up to about a third as tall
    const rx = s * (0.2 + 0.07 * o), ry = s * 0.17 * o;
    const cx = s / 2, cy = s / 2 + ry * 0.25;  // the lower lip drops more than the upper one lifts
    g.save();
    g.beginPath();
    g.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
    g.clip();
    const fill = g.createRadialGradient(cx, cy + ry * 0.2, 1, cx, cy, rx);
    fill.addColorStop(0, "#14040a");
    fill.addColorStop(1, "#4a1620");
    g.fillStyle = fill;
    g.fillRect(cx - rx, cy - ry, rx * 2, ry * 2);
    // a hint of teeth along the top, once it's open enough
    if (o > 0.35) {
      g.fillStyle = "rgba(236, 228, 222, 0.85)";
      g.fillRect(cx - rx * 0.7, cy - ry, rx * 1.4, ry * 0.32);
    }
    g.restore();
    // soft edges, so it sits in her painted lips rather than on them
    g.globalCompositeOperation = "destination-in";
    const edge = g.createRadialGradient(cx, cy, Math.max(1, rx * 0.55), cx, cy, rx);
    edge.addColorStop(0, "rgba(0,0,0,1)");
    edge.addColorStop(1, "rgba(0,0,0,0.35)");
    g.fillStyle = edge;
    g.fillRect(0, 0, s, s);
    g.globalCompositeOperation = "source-over";
  }

  /** open: 0 (closed) to 1 (wide), from her voice: quick to open, a little slower to close. */
  update(open, dt) {
    const rate = open > this.open ? 28 : 14;
    this.open += (open - this.open) * Math.min(1, dt * rate);
    const o = Math.min(1, this.open * 1.25);
    const step = Math.round(o * 40) / 40;  // redraw only when it changes enough to see
    if (step !== this.drawn) {
      this.draw(step);
      this.picture.needsUpdate = true;
      this.drawn = step;
    }
  }

  /** Take it off her (the mouth was marked again: it's made afresh). */
  remove() {
    this.sticker.removeFromParent();
    this.sticker.geometry.dispose();
    this.picture.dispose();
  }
}
