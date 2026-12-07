"""Domain-agnostic scene validators run for every production."""
from __future__ import annotations

import numpy as np

from .model import QualityIssue
from .scenegraph import world_transforms
from .uss import Cylinder, SceneSpec, Sphere, evaluate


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
