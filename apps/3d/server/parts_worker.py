"""Flatten parts of a model: pick thin parts (a chain, a wire side) and swap each for a flat picture.

Run with trellis-mac's .venv python (it has trimesh, scipy and OpenCV); 3D AI keeps it running
(parts.py) so a model is read once and every tap after that is quick. JSON lines in, answers out:

    {"id", "cmd": "pick", "glb", "seeds": [...], "tap": [x, y, z] | null, "view": [x, y, z], "preview": path}
        → {"id", "seeds", "parts": [{"faces"}], "picked", "faces"}  (picked: faces in any part)
          A tap on a picked part drops it; anywhere else it picks the part there. A seed is
          [x, y, z, vx, vy, vz]: the spot tapped and the way the camera looked at it.
    {"id", "cmd": "flatten", "glb", "seeds", "out"}
        → {"id", "done": true, "faces", "cards", "loose"}  (loose: faces of loose crumbs removed)

How a part is found, from the spot you tapped:
  1. How thick the model is everywhere (the model is filled in on a grid of little cubes, and
     each spot's depth to the outside is measured). The part is everything joined to the tap that
     is about as thin as the tap's spot, so it stops where something thicker starts (a post).
     Joined means touching, or a hair's gap apart (TRELLIS leaves those where a wire meets a rail).
  2. The flat surface it lies along (the plane holding most of it near the tap; when two hold
     about as much, the one facing the camera). Only what lies close to it counts, so one side
     of a wire basket stops at the corner.
  3. Seen from in front, an area (wires with gaps between them) keeps only itself: tubes and legs
     that run off it as lines are left out. A part that is all line (a chain) stays whole.
  4. Little loose bits inside it come along.
Where a part joined what stays, the hole left is closed, and small loose pieces left in the rest
(crumbs, the stub of a chain) are removed.
A flattened part becomes one rectangle, seen from both sides, whose picture is the part drawn
from straight in front (clear where the gaps are: glTF alphaMode MASK).
"""

import json
import os
import sys
import time

import cv2
import numpy as np
import trimesh
from PIL import Image
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

MARK = "@@PARTS "
GRID = 320          # cubes along the model's longest side, for measuring thickness
DEPTH = 10          # thickness is measured up to this many cubes in from the surface
CARD_MOST = 1024    # a card's picture is at most this many pixels on its long side
CARD_LEAST = 128
HOLE = 0.15         # gaps closed round by wires up to this share of the model across count as area
LINE = 0.03         # in a part's flat picture, strips narrower than 2 * this (of the model) are lines
AREA_SHARE = 0.3    # a part is an area (keep only it) when that is at least this share of it
LOOSE = 0.05        # after flattening, loose pieces smaller than this (of the model across) are removed
CRUMB = 150         # loose pieces with fewer faces are crumbs: they never join two parts
SUPER = 3           # cards are drawn this many times bigger, then shrunk (smooth edges)


def say(**msg) -> None:
    sys.stdout.write(MARK + json.dumps(msg) + "\n")
    sys.stdout.flush()


# ---------- reading a model ----------

class Model:
    """A GLB read once: its main mesh (the one with most faces), the other meshes, and what picking needs."""

    def __init__(self, path: str):
        self.path = path
        scene = trimesh.load(path, force="scene")
        meshes = []
        for node in scene.graph.nodes_geometry:
            transform, name = scene.graph[node]
            geom = scene.geometry[name]
            if isinstance(geom, trimesh.Trimesh) and len(geom.faces):
                geom = geom.copy()
                geom.apply_transform(transform)
                meshes.append(geom)
        if not meshes:
            raise ValueError("That model has no mesh in it.")
        meshes.sort(key=lambda m: -len(m.faces))
        self.mesh, self.others = meshes[0], meshes[1:]
        m = self.mesh
        self.size = float(m.extents.max())

        # joined: vertices at the same spot count as one (the texture splits them along its seams)
        key = np.round(m.vertices / (self.size * 1e-6)).astype(np.int64)
        _, first, self.weld = np.unique(key, axis=0, return_index=True, return_inverse=True)
        self.weld = self.weld.reshape(-1)
        self.wverts = m.vertices[first]
        self.wfaces = self.weld[m.faces]
        joined = trimesh.Trimesh(self.wverts, self.wfaces, process=False)
        self.adjacency = joined.face_adjacency
        self.centers = m.triangles_center
        self.normals = m.face_normals
        self.areas = m.area_faces
        self.face_tree = cKDTree(self.centers)
        n = len(m.faces)
        graph = coo_matrix((np.ones(len(self.adjacency)), (self.adjacency[:, 0], self.adjacency[:, 1])), shape=(n, n))
        self.n_pieces, self.piece = connected_components(graph, directed=False)
        self.piece_faces = np.bincount(self.piece)
        self.thick = self._thickness()
        self._regions = {}

    def _thickness(self) -> np.ndarray:
        """Each face's thickness (in model units, capped at about 2 * DEPTH cubes)."""
        m = self.mesh
        pitch = self.size / GRID
        lo = m.bounds[0] - 3 * pitch
        shape = np.ceil((m.bounds[1] + 3 * pitch - lo) / pitch).astype(int) + 1
        shell = np.zeros(shape, bool)
        # the surface: points spread over every face, about two per cube
        pts = [m.vertices, self.centers]
        tri = m.triangles
        for a, b in ((0.25, 0.25), (0.5, 0.25), (0.25, 0.5), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5)):
            pts.append(tri[:, 0] * (1 - a - b) + tri[:, 1] * a + tri[:, 2] * b)
        idx = np.floor((np.concatenate(pts) - lo) / pitch).astype(int)
        shell[idx[:, 0], idx[:, 1], idx[:, 2]] = True
        shell = ndimage.binary_closing(shell, iterations=1) | shell
        # outside: the empty space joined to the grid's edge; everything else is the solid
        labels, _ = ndimage.label(~shell)
        edge = np.unique(np.concatenate([labels[0].ravel(), labels[-1].ravel(), labels[:, 0].ravel(),
                                         labels[:, -1].ravel(), labels[:, :, 0].ravel(), labels[:, :, -1].ravel()]))
        solid = ~np.isin(labels, edge[edge > 0])
        depth = ndimage.distance_transform_edt(solid)
        deepest = ndimage.maximum_filter(depth, size=2 * DEPTH + 1)
        self.grid = shape
        self.cell = np.floor((self.centers - lo) / pitch).astype(int)  # each face's cube
        corner = np.floor((m.vertices - lo) / pitch).astype(int)
        self.corner_cells = corner[m.faces]                                 # its corners' cubes
        idx = self.cell
        return 2 * deepest[idx[:, 0], idx[:, 1], idx[:, 2]] * pitch

    # ---------- picking ----------

    def face_at(self, point) -> int:
        return int(self.face_tree.query(np.asarray(point, float))[1])

    def region(self, seed_point) -> dict:
        """The part found from one tap: its faces and its plane."""
        key = tuple(np.round(seed_point, 6))
        if key in self._regions:
            return self._regions[key]
        seed = self.face_at(seed_point[:3])
        view = np.asarray(seed_point[3:6], float) if len(seed_point) >= 6 else None
        if view is not None and np.linalg.norm(view) > 0:
            view = view / np.linalg.norm(view)
        else:
            view = None
        thick = self.thick
        # how thin: the tap's spot (its neighbourhood's middle value, so one odd face doesn't decide)
        near = self.face_tree.query_ball_point(self.centers[seed], 0.02 * self.size)
        t0 = float(np.median(thick[near]))
        limit = max(t0 * 1.6, t0 + 3 * self.size / GRID)
        thin = thick <= limit
        thin[seed] = True
        part = self._grow(seed, thin)

        # its plane: from spots near the tap, the one most of the part lies on
        tol = max(1.5 * limit, 0.012 * self.size)
        origin, normal = self._plane(part, seed, tol, view)
        dist = np.abs((self.centers - origin) @ normal)
        flat = thin & (dist <= tol)
        flat[seed] = True
        faces = self._grow(seed, flat)
        if len(faces) > 20:  # the plane again, from all of it
            origin, normal = _fit_plane(self.centers[faces], self.areas[faces], normal)
            dist = np.abs((self.centers - origin) @ normal)
            flat = thin & (dist <= tol)
            flat[seed] = True
            faces = self._grow(seed, flat)
        faces = self._main_area(faces, seed, origin, normal, t0)
        faces = self._add_loose_bits(faces, origin, normal, tol)
        found = {"faces": faces, "origin": origin, "normal": normal, "limit": limit}
        self._regions[key] = found
        return found

    def _grow(self, seed: int, allowed: np.ndarray) -> np.ndarray:
        """The faces joined to seed through allowed faces, or through touching cubes (TRELLIS often
        leaves a hair's gap where a wire meets a rail)."""
        allowed = allowed & ((self.piece_faces[self.piece] >= CRUMB) | (self.piece == self.piece[seed]))
        filled = np.zeros(self.grid, bool)
        for cells in (self.cell[allowed], *(self.corner_cells[allowed][:, i] for i in range(3))):
            filled[cells[:, 0], cells[:, 1], cells[:, 2]] = True
        labels, _ = ndimage.label(filled, structure=np.ones((3, 3, 3)))
        c = self.cell
        label = labels[c[:, 0], c[:, 1], c[:, 2]]
        return np.flatnonzero((label == label[seed]) & allowed)

    def _main_area(self, faces, seed, origin, normal, t0) -> np.ndarray:
        """Only the area around the tap, not the single tubes leading off it.

        Seen from straight in front, a wire side is an area (wires with gaps between them); a
        frame tube or a leg running off it is a line. The picture of the part is filled in (gaps
        closed), lines about as thick as the wire are worn away, and only the area holding the tap
        is kept. A part that is all line (a chain) is kept whole."""
        if len(faces) < 50:
            return faces
        u, v = _basis(normal)
        px = self.size / GRID
        rel = self.mesh.vertices[self.mesh.faces[faces]] - origin
        pu, pv = rel @ u, rel @ v
        u0, v0 = pu.min() - 4 * px, pv.min() - 4 * px
        w = int((pu.max() - u0) / px) + 6
        h = int((pv.max() - v0) / px) + 6
        img = np.zeros((h, w), np.uint8)
        poly = np.round(np.stack([(pu - u0) / px, (pv - v0) / px], axis=2) * 16).astype(np.int32)
        for p in poly:
            cv2.fillConvexPoly(img, p, 255, cv2.LINE_8, 4)

        def disc(r):
            r = max(1, int(round(r)))
            return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))

        wear_r = max(2.0, 2.5 * t0 / px, LINE * self.size / px)  # tubes and wires narrower than this go
        # fill the gaps the wires close round (a grid's cells), up to HOLE of the model across
        gaps, glabels, stats, _ = cv2.connectedComponentsWithStats((img == 0).astype(np.uint8), connectivity=4)
        small = (stats[:, cv2.CC_STAT_AREA] <= (HOLE * self.size / px) ** 2)
        small &= (stats[:, cv2.CC_STAT_LEFT] > 0) & (stats[:, cv2.CC_STAT_TOP] > 0)
        small &= (stats[:, cv2.CC_STAT_LEFT] + stats[:, cv2.CC_STAT_WIDTH] < w)
        small &= (stats[:, cv2.CC_STAT_TOP] + stats[:, cv2.CC_STAT_HEIGHT] < h)
        small[0] = False
        area = np.where(small[glabels] & (img == 0), 255, img).astype(np.uint8)
        core = cv2.morphologyEx(area, cv2.MORPH_OPEN, disc(wear_r))
        # areas that nearly touch are one (a cell with a wire missing splits a side in two)
        n, labels = cv2.connectedComponents((cv2.dilate(core, disc(wear_r)) > 0).astype(np.uint8))
        labels = np.where(core > 0, labels, 0)
        rel_c = self.centers[faces] - origin
        cu = np.clip(((rel_c @ u - u0) / px).astype(int), 0, w - 1)
        cv = np.clip(((rel_c @ v - v0) / px).astype(int), 0, h - 1)
        sp = self.centers[seed] - origin
        su = int(np.clip((sp @ u - u0) / px, 0, w - 1))
        sv = int(np.clip((sp @ v - v0) / px, 0, h - 1))
        if n <= 1:
            return faces  # all line: keep it whole
        keep_label = labels[sv, su]
        if keep_label == 0:  # the tap is on a line: the nearest area
            ys, xs = np.nonzero(labels)
            k = np.argmin((ys - sv) ** 2 + (xs - su) ** 2)
            if (ys[k] - sv) ** 2 + (xs[k] - su) ** 2 > (4 * wear_r) ** 2:
                return faces
            keep_label = labels[ys[k], xs[k]]
        blob = (labels == keep_label).astype(np.uint8)
        share = blob.sum() / max(1, (area > 0).sum())        # of the whole part
        lead = blob.sum() / max(1, (core > 0).sum())         # of the areas found in it
        if share < AREA_SHARE or lead < 0.5:
            return faces  # mostly line, or beads on a line (a chain whose links twist): keep it whole
        blob = cv2.dilate(blob, disc(3))  # its edge, and the stubs of tubes it holds
        return faces[blob[cv, cu] > 0]

    def _plane(self, faces: np.ndarray, seed: int, tol: float, view=None):
        """RANSAC: planes through the tap and two spots near it; the one holding most of the part's area.

        When two planes hold about as much (a chain hanging straight: half its links stand, half
        lie), the one facing the camera wins: you tap a part while looking at it."""
        pts, area = self.centers[faces], self.areas[faces]
        p0 = self.centers[seed]
        reach = 0.25 * self.size
        close = faces[np.linalg.norm(pts - p0, axis=1) < reach]
        if len(close) < 3:
            return p0, self.normals[seed]
        rng = np.random.default_rng(0)
        best, best_score = None, -1.0
        for _ in range(300):
            i, j = rng.choice(close, 2, replace=False)
            n = np.cross(self.centers[i] - p0, self.centers[j] - p0)
            length = np.linalg.norm(n)
            if length < 1e-12:
                continue
            n /= length
            score = area[np.abs((pts - p0) @ n) <= tol].sum()
            if view is not None:
                score *= 0.6 + 0.4 * abs(float(n @ view))
            if score > best_score:
                best, best_score = n, score
        if best is None:
            return p0, self.normals[seed]
        inliers = np.abs((pts - p0) @ best) <= tol
        return _fit_plane(pts[inliers], area[inliers], best)

    def _add_loose_bits(self, faces, origin, normal, tol) -> np.ndarray:
        """Small loose pieces lying inside the part (TRELLIS leaves crumbs around thin things)."""
        if not len(faces):
            return faces
        main = np.bincount(self.piece[faces]).argmax()
        small = self.piece_faces < max(CRUMB, 0.02 * len(faces))
        u, v = _basis(normal)
        rel = self.centers[faces] - origin
        lo = np.array([(rel @ u).min(), (rel @ v).min()])
        hi = np.array([(rel @ u).max(), (rel @ v).max()])
        rel = self.centers - origin
        inside = ((np.abs(rel @ normal) <= tol) & (rel @ u >= lo[0]) & (rel @ u <= hi[0])
                  & (rel @ v >= lo[1]) & (rel @ v <= hi[1]))
        piece_inside = np.bincount(self.piece, weights=inside, minlength=self.n_pieces) >= self.piece_faces * 0.9
        loose = small[self.piece] & piece_inside[self.piece] & (self.piece != main)
        return np.union1d(faces, np.flatnonzero(loose))

    def pick(self, seeds: list, tap, view=None) -> list:
        """The seeds after a tap: a tap on a picked part drops it, anywhere else adds one."""
        seeds = [list(map(float, s)) for s in seeds]
        view = list(map(float, view)) if view is not None else [0.0, 0.0, 0.0]
        if tap is not None:
            face = self.face_at(tap)
            hit = [i for i, s in enumerate(seeds) if face in set(self.region(s)["faces"].tolist())]
            if hit:
                seeds = [s for i, s in enumerate(seeds) if i not in hit]
            else:
                seeds.append(list(map(float, self.centers[face])) + view)
        return seeds

    def chosen(self, seeds) -> np.ndarray:
        mask = np.zeros(len(self.mesh.faces), bool)
        for s in seeds:
            mask[self.region(s)["faces"]] = True
        return mask

    # ---------- writing ----------

    def preview(self, seeds, out: str) -> None:
        """The model with the picked parts shown bright (as their own mesh)."""
        mask = self.chosen(seeds)
        meshes = [_keep(self.mesh, ~mask)] + self.others
        if mask.any():
            lit = trimesh.Trimesh(self.mesh.vertices, self.mesh.faces[mask], process=False)
            lit.remove_unreferenced_vertices()
            lit.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[40, 210, 255, 255], emissiveFactor=[0.1, 0.55, 0.75],
                metallicFactor=0.0, roughnessFactor=0.6, doubleSided=True))
            meshes.append(lit)
        _export(meshes, out)

    def flatten(self, seeds, out: str) -> dict:
        regions = [self.region(s) for s in seeds]
        mask = np.zeros(len(self.mesh.faces), bool)
        cards = []
        for r in regions:
            faces = np.setdiff1d(r["faces"], np.flatnonzero(mask))  # a face goes in one card only
            if len(faces) < 4:
                continue
            mask[faces] = True
            cards.append(self._card(faces, r["origin"], r["normal"]))
        loose = self._loose(~mask)
        rest = _keep(self.mesh, ~(mask | loose))
        rest = _patch_holes(rest, self.mesh, mask, self.weld)
        meshes = [rest] + self.others + cards
        _export(meshes, out)
        return {"faces": int(sum(len(m.faces) for m in meshes)), "cards": len(cards),
                "loose": int(loose.sum())}

    def _loose(self, kept: np.ndarray) -> np.ndarray:
        """The faces of small loose pieces in what stays: TRELLIS's crumbs, and stubs a flattened
        part leaves behind (the end of a chain). A piece is loose when nothing joins it to the rest
        and it is under LOOSE of the model across; bigger ones (a tube cut free) stay."""
        a, b = self.adjacency[:, 0], self.adjacency[:, 1]
        both = kept[a] & kept[b]
        n = len(kept)
        _, label = connected_components(coo_matrix((np.ones(both.sum()), (a[both], b[both])), shape=(n, n)),
                                        directed=False)
        label = np.where(kept, label, -1)
        ids = np.unique(label[kept])
        corners = self.mesh.vertices[self.mesh.faces[np.flatnonzero(kept)]]  # (k, 3, 3)
        lab = label[kept]
        lo = np.full((len(ids), 3), np.inf)
        hi = np.full((len(ids), 3), -np.inf)
        idx = np.searchsorted(ids, lab)
        for c in range(3):
            np.minimum.at(lo, idx, corners[:, c])
            np.maximum.at(hi, idx, corners[:, c])
        counts = np.bincount(idx, minlength=len(ids))
        small = ((hi - lo).max(axis=1) < LOOSE * self.size) & (counts < counts.max())
        out = np.zeros(n, bool)
        out[np.flatnonzero(kept)[small[idx]]] = True
        return out

    def _card(self, faces, origin, normal) -> trimesh.Trimesh:
        """One part drawn from straight in front onto a see-through rectangle."""
        m = self.mesh
        u, v = _basis(normal)
        verts = m.vertices[m.faces[faces]]                    # (k, 3, 3)
        rel = verts - origin
        pu, pv, pn = rel @ u, rel @ v, (rel @ normal).mean(axis=1)
        pad = 0.01 * self.size
        u0, u1 = pu.min() - pad, pu.max() + pad
        v0, v1 = pv.min() - pad, pv.max() + pad
        long_side = max(u1 - u0, v1 - v0)
        px = int(np.clip(round(CARD_MOST * 1.5 * long_side / self.size), CARD_LEAST, CARD_MOST))
        w = max(8, int(round(px * (u1 - u0) / long_side)))
        h = max(8, int(round(px * (v1 - v0) / long_side)))
        W, H = w * SUPER, h * SUPER

        colour = _face_colours(m, faces)                       # (k, 4) 0..255
        order = np.argsort(pn)                                 # far side first, near side drawn over it
        xs = (pu - u0) / (u1 - u0) * W
        ys = (v1 - pv) / (v1 - v0) * H
        shift = 4
        poly = np.round(np.stack([xs, ys], axis=2) * (1 << shift)).astype(np.int32)
        img = np.zeros((H, W, 3), np.uint8)
        alpha = np.zeros((H, W), np.uint8)
        for k in order:
            c = colour[k]
            cv2.fillConvexPoly(img, poly[k], (int(c[0]), int(c[1]), int(c[2])), cv2.LINE_8, shift)
            cv2.fillConvexPoly(alpha, poly[k], 255, cv2.LINE_8, shift)
        # tiny triangles can fall between pixels: close pinholes inside the part
        hole = cv2.morphologyEx(alpha, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        grown = cv2.dilate(img, np.ones((3, 3), np.uint8))
        img = np.where((hole > alpha)[..., None], grown, img)
        alpha = hole
        # shrink: colour weighted by coverage, so edges don't go dark
        a = cv2.resize(alpha.astype(np.float32) / 255, (w, h), interpolation=cv2.INTER_AREA)
        rgb = cv2.resize(img.astype(np.float32) * (alpha[..., None] / 255), (w, h), interpolation=cv2.INTER_AREA)
        rgb = rgb / np.maximum(a[..., None], 1e-6)
        # the clear pixels take their nearest part colour (no dark fringe when the texture is filtered)
        solid = a > 0.02
        if solid.any():
            _, (iy, ix) = ndimage.distance_transform_edt(~solid, return_indices=True)
            rgb = rgb[iy, ix]
        rgba = np.dstack([np.clip(rgb, 0, 255), np.clip(a * 255, 0, 255)]).astype(np.uint8)

        corners = np.array([[u0, v0], [u1, v0], [u1, v1], [u0, v1]])
        mid = (pn.min() + pn.max()) / 2
        pos = origin + corners[:, :1] * u + corners[:, 1:] * v + mid * normal
        uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float)
        metal, rough = _metal_rough(m, faces)
        card = trimesh.Trimesh(pos, [[0, 1, 2], [0, 2, 3]], process=False)
        card.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.material.PBRMaterial(
            baseColorTexture=Image.fromarray(rgba, "RGBA"), metallicFactor=metal, roughnessFactor=rough,
            alphaMode="MASK", alphaCutoff=0.5, doubleSided=True))
        return card


# ---------- helpers ----------

def _fit_plane(pts, weights, hint=None):
    """The plane closest to the points. With a hint (the plane chosen before), it may only turn a
    little from it: a part that is long and thin (a straight chain) fits many planes equally."""
    w = weights / max(weights.sum(), 1e-12)
    c = (pts * w[:, None]).sum(axis=0)
    d = (pts - c) * np.sqrt(w)[:, None]
    _, _, vt = np.linalg.svd(d, full_matrices=False)
    n = vt[2]
    if hint is not None and abs(float(n @ hint)) < np.cos(np.radians(15)):
        n = hint
    return c, n


def _basis(normal):
    """Two directions along the plane; u kept as level as it can be (the picture isn't tilted)."""
    up = np.array([0.0, 1.0, 0.0])
    u = np.cross(up, normal)
    if np.linalg.norm(u) < 1e-6:
        u = np.cross([1.0, 0.0, 0.0], normal)
    u /= np.linalg.norm(u)
    return u, np.cross(normal, u)


def _texture(material, attr):
    tex = getattr(material, attr, None)
    return None if tex is None else np.asarray(tex.convert("RGBA"))


def _sample(img, uv):
    h, w = img.shape[:2]
    x = np.clip((uv[:, 0] % 1.0) * (w - 1), 0, w - 1).astype(int)
    y = np.clip((1 - uv[:, 1] % 1.0) * (h - 1), 0, h - 1).astype(int)
    return img[y, x].astype(np.float32)


def _face_colours(mesh, faces) -> np.ndarray:
    mat = mesh.visual.material
    factor = getattr(mat, "baseColorFactor", None)
    factor = np.asarray([255, 255, 255, 255] if factor is None else factor, np.float32)
    if factor.max() <= 1.0:
        factor = factor * 255
    img = _texture(mat, "baseColorTexture")
    uv = getattr(mesh.visual, "uv", None)
    if img is None or uv is None:
        return np.tile(factor, (len(faces), 1))
    tri_uv = uv[mesh.faces[faces]]
    c = (_sample(img, tri_uv[:, 0]) + _sample(img, tri_uv[:, 1]) + _sample(img, tri_uv[:, 2])
         + 3 * _sample(img, tri_uv.mean(axis=1))) / 6
    return c * factor / 255


def _metal_rough(mesh, faces):
    mat = mesh.visual.material
    metal = float(getattr(mat, "metallicFactor", None) if getattr(mat, "metallicFactor", None) is not None else 1.0)
    rough = float(getattr(mat, "roughnessFactor", None) if getattr(mat, "roughnessFactor", None) is not None else 1.0)
    img = _texture(mat, "metallicRoughnessTexture")
    uv = getattr(mesh.visual, "uv", None)
    if img is not None and uv is not None:
        s = _sample(img, uv[mesh.faces[faces]].mean(axis=1))
        w = mesh.area_faces[faces]
        rough *= float((s[:, 1] * w).sum() / w.sum() / 255)
        metal *= float((s[:, 2] * w).sum() / w.sum() / 255)
    return round(metal, 3), round(rough, 3)


def _keep(mesh, mask) -> trimesh.Trimesh:
    out = mesh.copy()
    out.update_faces(mask)
    out.remove_unreferenced_vertices()
    return out


def _patch_holes(rest, mesh, removed, weld) -> trimesh.Trimesh:
    """Close the holes left where a flattened part joined what stays (where the chain went into a post).

    Each hole's rim is the edges a kept face shares with a removed one; it's closed with a fan of
    triangles to its middle, coloured like the rim."""
    faces = mesh.faces
    wf = weld[faces]
    owner = {}
    for f in np.flatnonzero(removed):
        a, b, c = wf[f]
        for e in ((a, b), (b, c), (c, a)):
            owner[(e[1], e[0])] = True  # the same edge, as a kept face walks it
    rim = []  # (welded a, welded b, original a, original b) as the kept face walks it
    for f in np.flatnonzero(~removed):
        ws, os_ = wf[f], faces[f]
        for i in range(3):
            j = (i + 1) % 3
            if (ws[i], ws[j]) in owner:
                rim.append((ws[i], ws[j], os_[i], os_[j]))
    if not rim:
        return rest
    by_start = {}
    for r in rim:
        by_start.setdefault(r[0], []).append(r)
    new_v, new_uv, new_f = [], [], []
    uv = getattr(mesh.visual, "uv", None)
    used = set()
    for first in rim:
        if (first[0], first[1]) in used:
            continue
        loop, cur = [], first
        while cur is not None and len(loop) < 2000:
            used.add((cur[0], cur[1]))
            loop.append(cur)
            cur = next((r for r in by_start.get(cur[1], []) if (r[0], r[1]) not in used), None)
        if len(loop) < 3 or len(loop) >= 2000:
            continue
        pts = np.array([mesh.vertices[o_a] for _, _, o_a, _ in loop])
        middle = pts.mean(axis=0)
        for _, _, oa_, ob_ in loop:  # the kept face walks a→b; the patch walks b→a
            base = len(new_v)
            new_v += [mesh.vertices[ob_], mesh.vertices[oa_], middle]
            if uv is not None:
                new_uv += [uv[ob_], uv[oa_], (uv[oa_] + uv[ob_]) / 2]
            new_f.append([base, base + 1, base + 2])
    if not new_f:
        return rest
    patch = trimesh.Trimesh(np.array(new_v), np.array(new_f), process=False)
    if uv is not None:
        patch.visual = trimesh.visual.TextureVisuals(uv=np.array(new_uv), material=mesh.visual.material)
    return trimesh.util.concatenate([rest, patch])


def _export(meshes, out: str) -> None:
    scene = trimesh.Scene()
    for i, m in enumerate(meshes):
        scene.add_geometry(m, geom_name=f"part_{i}")
    data = trimesh.exchange.gltf.export_glb(scene, include_normals=True)
    with open(out + ".saving", "wb") as f:
        f.write(data)
    os.replace(out + ".saving", out)


# ---------- the loop ----------

_model: Model | None = None


def model(path: str) -> Model:
    global _model
    if _model is None or _model.path != path:
        _model = None
        _model = Model(path)
    return _model


def handle(job: dict) -> dict:
    m = model(job["glb"])
    seeds = job.get("seeds") or []
    if job["cmd"] == "pick":
        seeds = m.pick(seeds, job.get("tap"), job.get("view"))
        parts = [{"faces": int(len(m.region(s)["faces"]))} for s in seeds]
        if job.get("preview"):
            m.preview(seeds, job["preview"])
        return {"seeds": seeds, "parts": parts, "picked": int(m.chosen(seeds).sum()), "faces": int(len(m.mesh.faces))}
    if job["cmd"] == "flatten":
        if not seeds:
            raise ValueError("Pick a part first.")
        return {"done": True, **m.flatten(seeds, job["out"])}
    raise ValueError(f"Unknown command {job['cmd']!r}.")


def main() -> None:
    say(ready=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        job = json.loads(line)
        t0 = time.time()
        try:
            answer = handle(job)
            say(id=job.get("id"), seconds=round(time.time() - t0, 2), **answer)
        except Exception as err:  # report it and keep going
            import traceback

            traceback.print_exc(file=sys.stderr)
            say(id=job.get("id"), error=f"{type(err).__name__}: {err}")


if __name__ == "__main__":
    main()
