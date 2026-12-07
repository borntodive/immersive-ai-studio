"""Scene-graph helpers shared by validators, cinematography and renderers."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .mathutil import rot_xyz
from .uss import SceneSpec


@dataclass
class WorldXf:
    R: np.ndarray
    T: np.ndarray
    s: float


def world_transforms(spec: SceneSpec) -> dict[str, WorldXf]:
    nodes = {n.id: n for n in spec.nodes}
    cache: dict[str, WorldXf] = {}

    def get(nid: str) -> WorldXf:
        if nid in cache:
            return cache[nid]
        n = nodes[nid]
        R = rot_xyz(n.transform.rotation_deg)
        T = np.asarray(n.transform.translation, float)
        s = float(n.transform.scale)
        if n.parent:
            p = get(n.parent)
            R, T, s = p.R @ R, p.T + p.R @ (p.s * T), p.s * s
        cache[nid] = WorldXf(R, T, s)
        return cache[nid]

    for nid in nodes:
        get(nid)
    return cache
