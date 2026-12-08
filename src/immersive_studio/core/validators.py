"""Domain-agnostic scene validators run for every production."""
from __future__ import annotations

import numpy as np

from .model import QualityIssue
from .scenegraph import world_transforms
from .uss import Annulus, Cylinder, SceneSpec, Sphere, evaluate


def camera_clearance(spec: SceneSpec, samples: int = 12) -> list[QualityIssue]:
    """The active camera must never be inside a solid sphere or cylinder."""
    issues: list[QualityIssue] = []
    for k in range(samples + 1):
        t = spec.duration_s * k / samples
        s = evaluate(spec, t)
        cam = next(c for c in s.cameras if c.id == s.active_camera)
        xfs = world_transforms(s)
        p = np.asarray(cam.position, float)
        for n in s.nodes:
            g, xf = n.geometry, xfs[n.id]
            local = xf.R.T @ (p - xf.T) / xf.s
            inside = False
            if isinstance(g, Sphere):
                k_ = 1 / (1 - g.flattening)
                inside = float(np.linalg.norm(local * np.array([1, k_, 1]))) < g.radius
            elif isinstance(g, Cylinder):
                inside = 0 <= local[1] <= g.height and float(np.hypot(local[0], local[2])) < g.radius
            if inside:
                issues.append(QualityIssue(severity="error", code="scene.camera_inside_geometry",
                                           subject=f"{spec.id}@{t:.2f}s",
                                           message=f"camera is inside '{n.id}'"))
                return issues
    return issues


def subject_lighting(spec: SceneSpec, samples: int = 16, max_phase_deg: float = 110.0) -> list[QualityIssue]:
    """Warn when the camera spends most of a scene looking at the unlit side of what it frames.

    Phase angle = angle between (target -> camera) and (target -> key light). Above ~110 degrees
    the framed subject is a thin crescent or a silhouette: fine as an intentional beat, but not
    for most of a scene.
    """
    light = next((li for li in spec.lights if li.type == "directional"), None)
    if light is None or spec.duration_s <= 0:
        return []
    src = -np.asarray(light.direction, float)
    src /= max(1e-9, float(np.linalg.norm(src)))
    dark = 0
    for k in range(samples):
        s = evaluate(spec, spec.duration_s * (k + 0.5) / samples)
        cam = next(c for c in s.cameras if c.id == s.active_camera)
        v = np.asarray(cam.position, float) - np.asarray(cam.target, float)
        n = float(np.linalg.norm(v))
        if n > 0 and np.degrees(np.arccos(np.clip(float(v @ src) / n, -1, 1))) > max_phase_deg:
            dark += 1
    if dark > samples // 2:
        return [QualityIssue(severity="warning", code="camera.subject_unlit", subject=spec.id,
                             message=f"camera looks at the unlit side for {100 * dark // samples}% of the scene "
                                     f"(phase angle > {max_phase_deg:.0f} deg); use azimuth_ref: key_light")]
    return []


def subject_framing(spec: SceneSpec, samples: int = 16, aspect: float = 16 / 9,
                    margin: float = 0.97) -> list[QualityIssue]:
    """Warn when the framed subject spills out of the frame for most of a scene.

    The subject is whatever sits at the camera target; spheres are tested by their silhouette
    radius, flat rings by points on their outer edge (projected with the camera's vertical FOV).
    """
    cut = 0
    for k in range(samples):
        s = evaluate(spec, spec.duration_s * (k + 0.5) / samples)
        cam = next(c for c in s.cameras if c.id == s.active_camera)
        p, tg = np.asarray(cam.position, float), np.asarray(cam.target, float)
        fwd = tg - p
        fwd /= max(1e-12, float(np.linalg.norm(fwd)))
        right = np.cross(fwd, np.asarray(cam.up, float))
        right /= max(1e-12, float(np.linalg.norm(right)))
        up = np.cross(right, fwd)
        th = np.tan(np.radians(cam.fov_deg) / 2)
        xfs = world_transforms(s)
        out = False
        for n in s.nodes:
            g, xf = n.geometry, xfs[n.id]
            if float(np.linalg.norm(xf.T - tg)) > 1e-3 * max(1.0, float(np.linalg.norm(p - tg))):
                continue  # not the framed subject
            if isinstance(g, Annulus):
                a = np.linspace(0, 2 * np.pi, 64, endpoint=False)
                local = np.stack([np.cos(a), np.zeros_like(a), np.sin(a)], 1) * g.outer_radius
                pts = (xf.R @ (local * xf.s).T).T + xf.T
            elif isinstance(g, Sphere):
                r = g.radius * xf.s
                pts = xf.T + r * np.stack([right, -right, up, -up])
            else:
                continue
            v = pts - p
            z = v @ fwd
            if (z <= 0).any():
                out = True
                break
            x, y = (v @ right) / (z * th * aspect), (v @ up) / (z * th)
            if np.abs(x).max() > margin or np.abs(y).max() > margin:
                out = True
                break
        cut += out
    if cut > samples // 4:
        return [QualityIssue(severity="warning", code="camera.subject_cropped", subject=spec.id,
                             message=f"the framed subject spills out of frame for {100 * cut // samples}% "
                                     f"of the scene; pull the camera back or widen the lens")]
    return []
