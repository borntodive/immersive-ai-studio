"""Domain-agnostic camera language: turns shot camera moves into USS camera channels.

Moves are expressed relative to a *subject* node (its bounding radius), so the
same vocabulary works for a planet 60,000 km wide and a forest sprite 1 m tall.

  static: {type: static, position, target}
  dolly:  {type: dolly, from, to, target}               (absolute coords or node ids)
  orbit:  {type: orbit, subject, distance_factor | distance, azimuth_deg: [a0, a1],
           elevation_deg: [e0, e1], fov_deg, azimuth_ref: world | key_light}
          distance_factor / distance may be a pair [start, end] for a push-in or pull-out.
          azimuth_ref key_light measures azimuth from the key light's side (0 = camera beside the
          light, subject fully lit; 90 = half lit; 180 = backlit), so a move stays on the lit side
          whatever direction the scene's light comes from.
  follow: {type: follow, subject, offset: [x,y,z], look_offset: [x,y,z]}
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .mathutil import rot_xyz
from .uss import (Annulus, AnimationChannel, AssetRef, Cylinder, Empty, Keyframe, Node, Plane, SceneSpec, Sphere,
                  sample_channel)


def node_extent(spec: SceneSpec, nid: str) -> float:
    """Bounding radius of a node and its descendants (local scale applied)."""
    kids = [n for n in spec.nodes if n.parent == nid]
    n = spec.node(nid)
    g = n.geometry
    r = {Sphere: lambda: g.radius, Annulus: lambda: g.outer_radius, Cylinder: lambda: max(g.radius, g.height),
         AssetRef: lambda: g.bounds_radius, Plane: lambda: 0.0, Empty: lambda: 0.0}[type(g)]()
    for k in kids:
        off = float(np.linalg.norm(k.transform.translation))
        r = max(r, off + node_extent(spec, k.id))
    return r * n.transform.scale


def node_position(spec: SceneSpec, nid: str, t: float) -> np.ndarray:
    """World-space position of a node at time t (parents + translation animations)."""
    def local(n: Node):
        tr = np.asarray(n.transform.translation, float)
        for ch in spec.animations:
            if ch.target == n.id and ch.path == "translation":
                tr = np.asarray(sample_channel(ch, t)[:3])
        return tr

    n = spec.node(nid)
    pos = local(n)
    while n.parent:
        p = spec.node(n.parent)
        pos = np.asarray(local(p)) + rot_xyz(p.transform.rotation_deg) @ (p.transform.scale * pos)
        n = p
    return pos


def _resolve(spec: SceneSpec, v: Any, t: float) -> np.ndarray:
    if isinstance(v, str):
        return node_position(spec, v, t)
    return np.asarray(v, float)


def key_light_azimuth_deg(spec: SceneSpec) -> float:
    """Azimuth (same convention as orbit moves) of the side the first directional light shines from."""
    light = next((li for li in spec.lights if li.type == "directional"), None)
    if light is None:
        return 0.0
    src = -np.asarray(light.direction, float)
    return math.degrees(math.atan2(src[0], src[2]))


def _lerp_pair(v: Any, u: float) -> float:
    if isinstance(v, (list, tuple)):
        return float(np.interp(u, [0, 1], v))
    return float(v)


def plan_camera(spec: SceneSpec, cam_id: str, shots: list[dict[str, Any]], samples_per_shot: int = 8) -> list[AnimationChannel]:
    """Return camera.position / camera.target channels covering all shots back to back."""
    pos_k: list[Keyframe] = []
    tgt_k: list[Keyframe] = []
    t0 = 0.0
    for shot in shots:
        mv = shot.get("camera") or {"type": "static"}
        dur = float(shot["duration_s"])
        kind = mv.get("type", "static")
        # dense keys (>= 6 per second) so linear interpolation follows the orbit arc without
        # visible changes of speed or direction between keys
        n = max(samples_per_shot, math.ceil(dur * 6) + 1) if kind in ("orbit", "follow") else 2
        for i in range(n):
            u = i / (n - 1)
            t = t0 + u * dur * (0.999 if i == n - 1 else 1)
            if kind == "orbit":
                subj = mv["subject"]
                c = node_position(spec, subj, t)
                if mv.get("distance") is not None:
                    dist = _lerp_pair(mv["distance"], u)
                else:
                    dist = _lerp_pair(mv.get("distance_factor", 3.0), u) * node_extent(spec, subj)
                ref = key_light_azimuth_deg(spec) if mv.get("azimuth_ref") == "key_light" else 0.0
                az = math.radians(ref + np.interp(u, [0, 1], mv.get("azimuth_deg", [0, 30])))
                el = math.radians(np.interp(u, [0, 1], mv.get("elevation_deg", [10, 10])))
                p = c + dist * np.array([math.cos(el) * math.sin(az), math.sin(el), math.cos(el) * math.cos(az)])
                tg = c + np.asarray(mv.get("look_offset", [0, 0, 0]), float)
            elif kind == "dolly":
                a, b = _resolve(spec, mv["from"], t), _resolve(spec, mv["to"], t)
                p = a + (b - a) * u
                tg = _resolve(spec, mv["target"], t)
            elif kind == "follow":
                c = node_position(spec, mv["subject"], t)
                p = c + np.asarray(mv.get("offset", [0, 1, 4]), float)
                tg = c + np.asarray(mv.get("look_offset", [0, 0.5, 0]), float)
            else:
                cam = next(cc for cc in spec.cameras if cc.id == cam_id)
                p = _resolve(spec, mv.get("position", cam.position), t)
                tg = _resolve(spec, mv.get("target", cam.target), t)
            pos_k.append(Keyframe(t=round(t, 5), value=[float(x) for x in p]))
            tgt_k.append(Keyframe(t=round(t, 5), value=[float(x) for x in tg]))
        t0 += dur
    # shots are hard cuts: use step between the last key of a shot and the first of the next
    return [AnimationChannel(target=cam_id, path="camera.position", interpolation="linear", keyframes=pos_k),
            AnimationChannel(target=cam_id, path="camera.target", interpolation="linear", keyframes=tgt_k)]
