"""Camera ray generation for every delivery geometry.

Rendering is engine-independent: a delivery format is just a *projection* plus
an *eye* (mono / left / right). The same scene + same renderer produce flat,
stereo, VR180, VR360 (omni-directional stereo) and fulldome frames, which is
what keeps left/right eyes and delivery formats coherent by construction.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from ..core.uss import CameraSpec

Projection = Literal["perspective", "equirect360", "equirect180", "fisheye180"]


@dataclass
class Rays:
    origins: np.ndarray  # (H, W, 3)
    dirs: np.ndarray  # (H, W, 3) unit
    valid: np.ndarray  # (H, W) bool


def _norm(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def camera_basis(cam: CameraSpec) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    pos = np.asarray(cam.position, float)
    f = np.asarray(cam.target, float) - pos
    f /= np.linalg.norm(f)
    up = np.asarray(cam.up, float)
    r = np.cross(f, up)
    if np.linalg.norm(r) < 1e-9:  # looking straight up/down
        r = np.cross(f, np.array([0.0, 0.0, 1.0]))
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    return pos, r, u, f


def generate_rays(cam: CameraSpec, width: int, height: int, projection: Projection = "perspective",
                  eye: int = 0) -> Rays:
    """eye: 0 mono, -1 left, +1 right."""
    pos, r, u, f = camera_basis(cam)
    half = 0.5 * cam.ipd * eye
    xs = (np.arange(width) + 0.5) / width
    ys = (np.arange(height) + 0.5) / height
    X, Y = np.meshgrid(xs, ys)
    valid = np.ones((height, width), bool)

    if projection == "perspective":
        aspect = width / height
        th = np.tan(np.radians(cam.fov_deg) / 2)
        px = (2 * X - 1) * th * aspect
        py = (1 - 2 * Y) * th
        d = px[..., None] * r + py[..., None] * u + f
        d = _norm(d)
        o = np.broadcast_to(pos + half * r, d.shape).copy()
        return Rays(o, d, valid)

    if projection in ("equirect360", "equirect180"):
        span = 2 * np.pi if projection == "equirect360" else np.pi
        lon = (X - 0.5) * span
        lat = (0.5 - Y) * np.pi
        cl = np.cos(lat)[..., None]
        d = cl * np.sin(lon)[..., None] * r + np.sin(lat)[..., None] * u + cl * np.cos(lon)[..., None] * f
        d = _norm(d)
        # omni-directional stereo: eye offset perpendicular to the horizontal view direction
        off = np.cos(lon)[..., None] * r - np.sin(lon)[..., None] * f
        o = pos + half * off
        return Rays(np.broadcast_to(o, d.shape).copy(), d, valid)

    if projection == "fisheye180":
        # azimuthal equidistant (domemaster): image centre = camera forward
        nx, ny = 2 * X - 1, 1 - 2 * Y
        rad = np.sqrt(nx ** 2 + ny ** 2)
        valid = rad <= 1.0
        theta = rad * (np.pi / 2)
        phi = np.arctan2(ny, nx)
        st = np.sin(theta)[..., None]
        d = st * np.cos(phi)[..., None] * r + st * np.sin(phi)[..., None] * u + np.cos(theta)[..., None] * f
        d = _norm(d)
        o = np.broadcast_to(pos + half * r, d.shape).copy()
        return Rays(o, d, valid)

    raise ValueError(f"unknown projection {projection}")
