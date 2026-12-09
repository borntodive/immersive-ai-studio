"""Preview ray-caster: a dependency-free (numpy) renderer for USS documents.

It is the P0 reference backend: fast enough for low-resolution previews on CPU,
fully deterministic (identical input -> identical pixels), and aware of every
delivery projection. Production-quality rendering goes to Blender / Unreal
backends that consume the same USS document.
"""
from __future__ import annotations

import hashlib
import numpy as np

from ..core.uss import (Annulus, AssetRef, Checker, Cylinder, Empty, LatitudeBands, Noise, Node, Plane,
                        RadialBands, SceneSpec, Sphere)
from ..core.scenegraph import WorldXf, world_transforms
from .projection import Rays

INF = np.inf


def hex_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]) ** 2.2  # to linear


# --------------------------------------------------------------------------- noise
def _hash3(ix, iy, iz):
    h = (ix * 73856093) ^ (iy * 19349663) ^ (iz * 83492791)
    h = (h ^ (h >> 13)) * 1274126177
    return ((h ^ (h >> 16)) & 0xFFFF) / 65535.0


def value_noise(p: np.ndarray) -> np.ndarray:
    fl = np.floor(p)
    i = fl.astype(np.int64)
    fr = p - fl
    w = fr * fr * (3 - 2 * fr)
    out = 0.0
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                c = _hash3(i[..., 0] + dx, i[..., 1] + dy, i[..., 2] + dz)
                wx = w[..., 0] if dx else 1 - w[..., 0]
                wy = w[..., 1] if dy else 1 - w[..., 1]
                wz = w[..., 2] if dz else 1 - w[..., 2]
                out = out + c * wx * wy * wz
    return out


# --------------------------------------------------------------------------- textures
_TEX_CACHE: dict[str, np.ndarray] = {}


def load_texture(path: str) -> np.ndarray:
    """RGBA float image in linear light (alpha untouched), cached per path."""
    if path not in _TEX_CACHE:
        from PIL import Image
        im = np.asarray(Image.open(path).convert("RGBA"), dtype=np.float32) / 255.0
        im[..., :3] = im[..., :3] ** 2.2
        _TEX_CACHE[path] = im
    return _TEX_CACHE[path]


def sample(img: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Bilinear lookup; u wraps, v is clamped; v = 1 is the top row."""
    H, W, _ = img.shape
    x = (np.mod(u, 1.0)) * W - 0.5
    y = (1.0 - np.clip(v, 0.0, 1.0)) * (H - 1)
    x0 = np.floor(x).astype(int)
    y0 = np.clip(np.floor(y).astype(int), 0, H - 1)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    x0m, x1m = x0 % W, (x0 + 1) % W
    y1 = np.clip(y0 + 1, 0, H - 1)
    top = img[y0, x0m] * (1 - fx) + img[y0, x1m] * fx
    bot = img[y1, x0m] * (1 - fx) + img[y1, x1m] * fx
    return top * (1 - fy) + bot * fy


# --------------------------------------------------------------------------- primitives
class Prim:
    def __init__(self, node: Node, xf: WorldXf, textures: dict[str, str] | None = None):
        self.node, self.xf = node, xf
        g = node.geometry
        self.geom = Sphere(radius=g.bounds_radius) if isinstance(g, AssetRef) else g
        tex = node.material.texture
        path = (textures or {}).get(tex.asset_id) if tex else None
        self.tex_img = load_texture(path) if path else None
        self.translucent = isinstance(self.geom, Annulus) and self._has_alpha()

    def _has_alpha(self) -> bool:
        m = self.node.material
        if m.opacity < 1 or (self.tex_img is not None and m.texture.mapping == "radial"):
            return True
        return isinstance(m.pattern, RadialBands) and any(b.opacity < 1 for b in m.pattern.bands)

    def to_local(self, o, d):
        Rt = self.xf.R.T
        ol = (o - self.xf.T) @ Rt.T / self.xf.s
        dl = d @ Rt.T / self.xf.s
        return ol, dl

    def bounds(self):
        """World-space bounding sphere (center, radius) or None for unbounded geometry."""
        g = self.geom
        if isinstance(g, Plane):
            return None
        if isinstance(g, Sphere):
            c, r = np.zeros(3), g.radius
        elif isinstance(g, Annulus):
            c, r = np.zeros(3), g.outer_radius
        else:  # Cylinder
            c, r = np.array([0.0, g.height / 2, 0.0]), float(np.hypot(g.radius, g.height / 2))
        return self.xf.T + self.xf.R @ (self.xf.s * c), r * self.xf.s * 1.0001

    def intersect(self, o, d):
        """Return (t, local_point, local_normal) with t=inf where no hit (bounding-sphere culled)."""
        if not hasattr(self, "_b"):
            self._b = self.bounds()
        if self._b is None:
            return self._intersect(o, d)
        c, r = self._b
        oc = o - c
        b = np.einsum("ij,ij->i", oc, d)
        cc = np.einsum("ij,ij->i", oc, oc) - r * r
        m = (b * b - cc >= 0) & ((b <= 0) | (cc <= 0))
        n = o.shape[0]
        t = np.full(n, INF)
        pl = np.zeros((n, 3))
        nl = np.zeros((n, 3))
        if m.any():
            tt, pp, nn = self._intersect(o[m], d[m])
            t[m], pl[m], nl[m] = tt, pp, nn
        return t, pl, nl

    def _intersect(self, o, d):
        ol, dl = self.to_local(o, d)
        g = self.geom
        n = o.shape[0]
        t = np.full(n, INF)
        nl = np.zeros((n, 3))
        if isinstance(g, Sphere):
            k = 1.0 / (1.0 - g.flattening)
            sc = np.array([1.0, k, 1.0])
            O, D = ol * sc, dl * sc
            a = np.einsum("ij,ij->i", D, D)
            b = 2 * np.einsum("ij,ij->i", O, D)
            c = np.einsum("ij,ij->i", O, O) - g.radius ** 2
            disc = b * b - 4 * a * c
            ok = disc >= 0
            sq = np.sqrt(np.where(ok, disc, 0))
            t0 = (-b - sq) / (2 * a)
            t1 = (-b + sq) / (2 * a)
            tt = np.where(t0 > 1e-9, t0, np.where(t1 > 1e-9, t1, INF))
            t = np.where(ok, tt, INF)
            p = ol + dl * np.where(np.isfinite(t), t, 0)[:, None]
            nl = p * np.array([1.0, k * k, 1.0])
        elif isinstance(g, (Annulus, Plane)):
            dy = dl[:, 1]
            with np.errstate(divide="ignore", invalid="ignore"):
                tt = -ol[:, 1] / dy
            tt = np.where((np.abs(dy) > 1e-12) & (tt > 1e-9), tt, INF)
            p = ol + dl * np.where(np.isfinite(tt), tt, 0)[:, None]
            if isinstance(g, Annulus):
                rr = np.hypot(p[:, 0], p[:, 2])
                tt = np.where((rr >= g.inner_radius) & (rr <= g.outer_radius), tt, INF)
            t = tt
            nl = np.zeros((n, 3))
            nl[:, 1] = np.where(dl[:, 1] < 0, 1.0, -1.0)
        elif isinstance(g, Cylinder):
            a = dl[:, 0] ** 2 + dl[:, 2] ** 2
            b = 2 * (ol[:, 0] * dl[:, 0] + ol[:, 2] * dl[:, 2])
            c = ol[:, 0] ** 2 + ol[:, 2] ** 2 - g.radius ** 2
            disc = b * b - 4 * a * c
            ok = (disc >= 0) & (a > 1e-12)
            sq = np.sqrt(np.where(ok, disc, 0))
            with np.errstate(divide="ignore", invalid="ignore"):
                t0 = np.where(ok, (-b - sq) / (2 * a), INF)
            y0 = ol[:, 1] + dl[:, 1] * np.where(np.isfinite(t0), t0, 0)
            side = np.where((t0 > 1e-9) & (y0 >= 0) & (y0 <= g.height), t0, INF)
            with np.errstate(divide="ignore", invalid="ignore"):
                tc = (g.height - ol[:, 1]) / dl[:, 1]
            pc = ol + dl * np.where(np.isfinite(tc), tc, 0)[:, None]
            cap = np.where((tc > 1e-9) & (pc[:, 0] ** 2 + pc[:, 2] ** 2 <= g.radius ** 2), tc, INF)
            t = np.minimum(side, cap)
            p = ol + dl * np.where(np.isfinite(t), t, 0)[:, None]
            nl = np.where((cap < side)[:, None], np.array([0.0, 1.0, 0.0]), p * np.array([1.0, 0.0, 1.0]))
        p = ol + dl * np.where(np.isfinite(t), t, 0)[:, None]
        return t, p, nl

    def world_normal(self, nl):
        nw = nl @ self.xf.R.T
        nrm = np.linalg.norm(nw, axis=1, keepdims=True)
        return nw / np.where(nrm > 0, nrm, 1)

    def albedo_alpha(self, pl):
        m = self.node.material
        n = pl.shape[0]
        col = np.tile(hex_rgb(m.base_color), (n, 1))
        alpha = np.full(n, m.opacity)
        pat = m.pattern
        if isinstance(pat, LatitudeBands):
            rad = np.linalg.norm(pl, axis=1)
            lat = np.arcsin(np.clip(pl[:, 1] / np.where(rad > 0, rad, 1), -1, 1))
            v = lat * pat.frequency
            if pat.turbulence:
                v = v + pat.turbulence * (value_noise(pl / max(rad.max(), 1e-9) * 8) - 0.5)
            cols = np.array([hex_rgb(c) for c in pat.colors])
            x = (np.sin(v) * 0.5 + 0.5) * (len(cols) - 1)
            i0 = np.clip(np.floor(x).astype(int), 0, len(cols) - 2)
            fr = (x - i0)[:, None]
            col = cols[i0] * (1 - fr) + cols[i0 + 1] * fr
        elif isinstance(pat, RadialBands):
            rr = np.hypot(pl[:, 0], pl[:, 2])
            alpha = np.zeros(n)
            for b in pat.bands:
                sel = (rr >= b.r0) & (rr < b.r1)
                col[sel] = hex_rgb(b.color)
                alpha[sel] = b.opacity * m.opacity
        elif isinstance(pat, Checker):
            k = (np.floor(pl[:, 0] / pat.size) + np.floor(pl[:, 2] / pat.size)).astype(int) % 2
            col = np.where(k[:, None] == 0, hex_rgb(pat.colors[0]), hex_rgb(pat.colors[1]))
        elif isinstance(pat, Noise):
            v = value_noise(pl * pat.scale)[:, None]
            col = hex_rgb(pat.colors[0]) * (1 - v) + hex_rgb(pat.colors[1]) * v
        if self.tex_img is not None and n:
            tex = m.texture
            if tex.mapping == "equirect":  # same convention as blender_runtime (Blender local = x, -z, y)
                rad = np.linalg.norm(pl, axis=1)
                lat = np.arcsin(np.clip(pl[:, 1] / np.where(rad > 0, rad, 1), -1, 1))
                lon = np.arctan2(-pl[:, 2], pl[:, 0])
                rgba = sample(self.tex_img, lon / (2 * np.pi) + 0.5, lat / np.pi + 0.5)
                col = rgba[:, :3]
            else:  # radial strip: left = r0, right = r1
                rr = np.hypot(pl[:, 0], pl[:, 2])
                u = (rr - tex.r0) / max(tex.r1 - tex.r0, 1e-9)
                inside = (u >= 0) & (u <= 1)
                rgba = sample(self.tex_img, np.clip(u, 0, 0.9999), np.full(n, 0.5))
                col = rgba[:, :3]
                alpha = np.where(inside, rgba[:, 3] * m.opacity, 0.0)
        return col, alpha


# --------------------------------------------------------------------------- renderer
class PreviewRaycaster:
    id = "preview_raycast"

    def render(self, spec: SceneSpec, rays: Rays, textures: dict[str, str] | None = None) -> np.ndarray:
        H, W, _ = rays.dirs.shape
        o = rays.origins.reshape(-1, 3)
        d = rays.dirs.reshape(-1, 3)
        xfs = world_transforms(spec)
        self._textures = textures or {}
        prims = [Prim(n, xfs[n.id], textures) for n in spec.nodes
                 if n.visible and not isinstance(n.geometry, Empty)]
        color = self._trace(spec, prims, o, d)
        color = color.reshape(H, W, 3)
        color[~rays.valid] = 0.0
        srgb = np.clip(color, 0, 1) ** (1 / 2.2)
        return (srgb * 255 + 0.5).astype(np.uint8)

    def _sky(self, spec: SceneSpec, d: np.ndarray) -> np.ndarray:
        sky = spec.sky
        path = getattr(self, "_textures", {}).get(sky.texture.asset_id) if sky.texture else None
        if path:  # equirect background seen from inside (Blender environment-texture convention)
            lat = np.arcsin(np.clip(d[:, 1], -1, 1))
            lon = np.arctan2(d[:, 2], d[:, 0])
            return sample(load_texture(path), lon / (2 * np.pi) + 0.5, lat / np.pi + 0.5)[:, :3] * sky.texture_strength
        if sky.type == "color":
            return np.tile(hex_rgb(sky.zenith), (d.shape[0], 1))
        h = np.clip(d[:, 1], -1, 1)
        w = np.clip(h, 0, 1)[:, None] ** 0.6
        col = hex_rgb(sky.horizon) * (1 - w) + hex_rgb(sky.zenith) * w
        if sky.type == "starfield":
            # stars at infinity, quantised on a direction grid: identical for both eyes and every frame
            g = np.floor((d * 0.5 + 0.5) * 900).astype(np.int64)
            hsh = _hash3(g[:, 0], g[:, 1], g[:, 2])
            star = hsh < sky.star_density
            mag = (sky.star_density - hsh).clip(0) / max(sky.star_density, 1e-9)
            col = col + (star * (0.4 + 2.0 * mag))[:, None]
        return col

    def _closest(self, prims, o, d, translucent: bool):
        n = o.shape[0]
        best_t = np.full(n, INF)
        best_i = np.full(n, -1)
        best_p = np.zeros((n, 3))
        best_n = np.zeros((n, 3))
        for i, pr in enumerate(prims):
            if pr.translucent != translucent:
                continue
            t, pl, nl = pr.intersect(o, d)
            closer = t < best_t
            best_t = np.where(closer, t, best_t)
            best_i = np.where(closer, i, best_i)
            best_p[closer] = pl[closer]
            best_n[closer] = nl[closer]
        return best_t, best_i, best_p, best_n

    def _transmittance(self, prims, o, d, max_t):
        tr = np.ones(o.shape[0])
        for pr in prims:
            if not pr.node.cast_shadows:
                continue
            t, pl, _ = pr.intersect(o, d)
            hit = t < max_t
            if not hit.any():
                continue
            if pr.translucent:
                _, a = pr.albedo_alpha(pl)
                tr = np.where(hit, tr * (1 - a), tr)
            else:
                tr = np.where(hit, 0.0, tr)
        return tr

    def _shade(self, spec, prims, idx, t, pl, nl, o, d):
        n = o.shape[0]
        out = np.zeros((n, 3))
        alpha_out = np.ones(n)
        hit = idx >= 0
        if not hit.any():
            return out, alpha_out
        H = int(hit.sum())
        hidx = idx[hit]
        P = o[hit] + d[hit] * t[hit][:, None]
        N = np.zeros((H, 3))
        alb = np.zeros((H, 3))
        alpha = np.ones(H)
        emis = np.zeros((H, 3))
        two_sided = np.zeros(H, bool)
        for i in np.unique(hidx):
            sel = hidx == i
            pr = prims[i]
            m = pr.node.material
            N[sel] = pr.world_normal(nl[hit][sel])
            alb[sel], alpha[sel] = pr.albedo_alpha(pl[hit][sel])
            emis[sel] = hex_rgb(m.emissive) * m.emissive_strength
            two_sided[sel] = pr.translucent
        light = np.full((H, 3), spec.sky.ambient)
        scale = np.maximum(np.abs(P).max(axis=1), 1.0)
        for L in spec.lights:
            if L.type == "directional":
                ldir = -np.asarray(L.direction, float)
                ldir = np.broadcast_to(ldir / np.linalg.norm(ldir), P.shape)
                dist = np.full(H, INF)
                atten = 1.0
            else:
                v = np.asarray(L.position, float) - P
                dist = np.linalg.norm(v, axis=1)
                ldir = v / dist[:, None]
                atten = (1.0 / (1.0 + dist ** 2))[:, None]
            ndl = np.einsum("ij,ij->i", N, ldir)
            ndl = np.where(two_sided, np.abs(ndl) * 0.85 + 0.15, ndl)  # thin translucent sheets
            ndl = np.clip(ndl, 0, None)
            lit = ndl > 0
            tr = np.zeros(H)
            if lit.any():
                origin = P[lit] + ldir[lit] * (1e-6 * scale[lit])[:, None]
                dl = dist[lit] if np.ndim(dist) else dist
                tr[lit] = self._transmittance(prims, origin, np.ascontiguousarray(ldir[lit]), dl)
            light = light + (ndl * tr)[:, None] * hex_rgb(L.color) * L.intensity * atten
        out[hit] = alb * light + emis
        alpha_out[hit] = alpha
        return out, alpha_out

    def _trace(self, spec, prims, o, d):
        t_o, i_o, p_o, n_o = self._closest(prims, o, d, translucent=False)
        base, _ = self._shade(spec, prims, i_o, t_o, p_o, n_o, o, d)
        sky = self._sky(spec, d)
        color = np.where((i_o >= 0)[:, None], base, sky)
        if any(p.translucent for p in prims):
            t_a, i_a, p_a, n_a = self._closest(prims, o, d, translucent=True)
            front = (i_a >= 0) & (t_a < t_o)
            if front.any():
                i_a = np.where(front, i_a, -1)
                lay, a = self._shade(spec, prims, i_a, t_a, p_a, n_a, o, d)
                color = np.where(front[:, None], lay * a[:, None] + color * (1 - a[:, None]), color)
        return color


def frame_digest(img: np.ndarray) -> str:
    return hashlib.sha256(img.tobytes()).hexdigest()[:16]
