"""USS -> standard interchange formats (no custom geometry formats).

* OpenUSD ASCII (.usda): UsdGeom Sphere/Cylinder/Mesh prims with xformOps and
  time-sampled translations. Readable by usdview, Blender, Unreal, Omniverse.
* glTF 2.0 (.gltf, embedded buffer): tessellated primitives, PBR materials,
  TRS nodes and translation/scale animations. Used by the interactive runtime
  (WebXR / OpenXR / Meta Quest) pipeline.
"""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path

import numpy as np

from ..core.uss import Annulus, AssetRef, Cylinder, Empty, Plane, SceneSpec, Sphere


def _hexf(h: str) -> list[float]:
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]


def _ident(s: str) -> str:
    out = "".join(c if c.isalnum() or c == "_" else "_" for c in s)
    return out if out[:1].isalpha() else "n_" + out


# --------------------------------------------------------------------------- tessellation
def tessellate(geom, segments: int = 32) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (positions Nx3 float32, normals Nx3 float32, indices Mx3 uint32)."""
    if isinstance(geom, AssetRef):
        geom = Sphere(radius=geom.bounds_radius)
    if isinstance(geom, Sphere):
        rings, segs = segments // 2, segments
        k = 1.0 - geom.flattening
        P, N = [], []
        for i in range(rings + 1):
            th = math.pi * i / rings
            for j in range(segs + 1):
                ph = 2 * math.pi * j / segs
                n = (math.sin(th) * math.cos(ph), math.cos(th), math.sin(th) * math.sin(ph))
                P.append((geom.radius * n[0], geom.radius * n[1] * k, geom.radius * n[2]))
                N.append(n)
        idx = []
        for i in range(rings):
            for j in range(segs):
                a, b = i * (segs + 1) + j, (i + 1) * (segs + 1) + j
                idx += [(a, b, a + 1), (a + 1, b, b + 1)]
    elif isinstance(geom, Annulus):
        P, N, idx = [], [], []
        for j in range(segments + 1):
            ph = 2 * math.pi * j / segments
            c, s = math.cos(ph), math.sin(ph)
            P += [(geom.inner_radius * c, 0, geom.inner_radius * s), (geom.outer_radius * c, 0, geom.outer_radius * s)]
            N += [(0, 1, 0), (0, 1, 0)]
        for j in range(segments):
            a = 2 * j
            idx += [(a, a + 2, a + 1), (a + 1, a + 2, a + 3)]
    elif isinstance(geom, Plane):
        e = 500.0
        P = [(-e, 0, -e), (e, 0, -e), (e, 0, e), (-e, 0, e)]
        N = [(0, 1, 0)] * 4
        idx = [(0, 2, 1), (0, 3, 2)]
    elif isinstance(geom, Cylinder):
        P, N, idx = [], [], []
        for j in range(segments + 1):
            ph = 2 * math.pi * j / segments
            c, s = math.cos(ph), math.sin(ph)
            P += [(geom.radius * c, 0, geom.radius * s), (geom.radius * c, geom.height, geom.radius * s)]
            N += [(c, 0, s), (c, 0, s)]
        for j in range(segments):
            a = 2 * j
            idx += [(a, a + 1, a + 2), (a + 1, a + 3, a + 2)]
        top = len(P)
        P.append((0, geom.height, 0))
        N.append((0, 1, 0))
        for j in range(segments + 1):
            ph = 2 * math.pi * j / segments
            P.append((geom.radius * math.cos(ph), geom.height, geom.radius * math.sin(ph)))
            N.append((0, 1, 0))
        for j in range(segments):
            idx.append((top, top + 2 + j, top + 1 + j))
    else:
        raise TypeError(geom)
    return (np.asarray(P, np.float32), np.asarray(N, np.float32), np.asarray(idx, np.uint32))


# --------------------------------------------------------------------------- glTF
def to_gltf(spec: SceneSpec, path: Path) -> Path:
    buf = bytearray()
    accessors, views, meshes, nodes, materials, anims_samplers, anims_channels = [], [], [], [], [], [], []

    def add(data: np.ndarray, target: int | None, comp: int, typ: str, minmax: bool = False) -> int:
        while len(buf) % 4:
            buf.append(0)
        off = len(buf)
        raw = data.tobytes()
        buf.extend(raw)
        v = {"buffer": 0, "byteOffset": off, "byteLength": len(raw)}
        if target:
            v["target"] = target
        views.append(v)
        acc = {"bufferView": len(views) - 1, "componentType": comp, "count": int(data.shape[0]), "type": typ}
        if minmax:
            acc["min"] = data.min(axis=0).tolist() if data.ndim > 1 else [float(data.min())]
            acc["max"] = data.max(axis=0).tolist() if data.ndim > 1 else [float(data.max())]
        accessors.append(acc)
        return len(accessors) - 1

    index_of = {}
    for n in spec.nodes:
        rx, ry, rz = (math.radians(a) for a in n.transform.rotation_deg)
        if isinstance(n.geometry, Empty):
            index_of[n.id] = len(nodes)
            nodes.append({"name": n.id, "translation": list(n.transform.translation),
                          "rotation": _quat_xyz(rx, ry, rz), "scale": [n.transform.scale] * 3,
                          "extras": {"continuity_id": n.continuity_id, "kind": n.kind}})
            continue
        P, N, I = tessellate(n.geometry)
        m = n.material
        mat = {"name": n.id + "-mat", "pbrMetallicRoughness": {
            "baseColorFactor": _hexf(m.base_color) + [m.opacity], "metallicFactor": 0.0,
            "roughnessFactor": m.roughness}, "doubleSided": isinstance(n.geometry, (Annulus, Plane))}
        if m.emissive_strength > 0:
            mat["emissiveFactor"] = [min(1.0, c * m.emissive_strength) for c in _hexf(m.emissive)]
        if m.opacity < 1 or isinstance(n.geometry, Annulus):
            mat["alphaMode"] = "BLEND"
        materials.append(mat)
        a_pos = add(P, 34962, 5126, "VEC3", True)
        a_nrm = add(N, 34962, 5126, "VEC3")
        a_idx = add(I.reshape(-1), 34963, 5125, "SCALAR")
        meshes.append({"name": n.id, "primitives": [{"attributes": {"POSITION": a_pos, "NORMAL": a_nrm},
                                                     "indices": a_idx, "material": len(materials) - 1}]})
        q = _quat_xyz(rx, ry, rz)
        node = {"name": n.id, "mesh": len(meshes) - 1, "translation": list(n.transform.translation),
                "rotation": q, "scale": [n.transform.scale] * 3,
                "extras": {"continuity_id": n.continuity_id, "kind": n.kind, "tags": n.tags}}
        index_of[n.id] = len(nodes)
        nodes.append(node)
    roots = []
    for n in spec.nodes:
        if n.parent:
            nodes[index_of[n.parent]].setdefault("children", []).append(index_of[n.id])
        else:
            roots.append(index_of[n.id])
    for ch in spec.animations:
        if ch.target not in index_of or ch.path not in ("translation", "scale"):
            continue
        times = np.asarray([k.t for k in ch.keyframes], np.float32)
        if ch.path == "translation":
            vals = np.asarray([k.value[:3] for k in ch.keyframes], np.float32)
            typ = "VEC3"
        else:
            vals = np.asarray([[k.value[0]] * 3 for k in ch.keyframes], np.float32)
            typ = "VEC3"
        a_in = add(times, None, 5126, "SCALAR", True)
        a_out = add(vals, None, 5126, typ)
        anims_samplers.append({"input": a_in, "output": a_out,
                               "interpolation": "STEP" if ch.interpolation == "step" else "LINEAR"})
        anims_channels.append({"sampler": len(anims_samplers) - 1,
                               "target": {"node": index_of[ch.target], "path": ch.path}})
    cam = next(c for c in spec.cameras if c.id == spec.active_camera)
    nodes.append({"name": "camera", "camera": 0, "translation": list(cam.position),
                  "rotation": _look_quat(cam.position, cam.target)})
    roots.append(len(nodes) - 1)
    doc = {
        "asset": {"version": "2.0", "generator": f"immersive-ai-studio USS {spec.uss_version}"},
        "scene": 0, "scenes": [{"name": spec.id, "nodes": roots,
                                "extras": {"uss_id": spec.id, "meters_per_unit": spec.meters_per_unit}}],
        "nodes": nodes, "meshes": meshes, "materials": materials,
        "cameras": [{"type": "perspective", "perspective": {"yfov": math.radians(cam.fov_deg), "znear": 0.01,
                                                             "aspectRatio": 16 / 9}}],
        "accessors": accessors, "bufferViews": views,
        "buffers": [{"byteLength": len(buf),
                     "uri": "data:application/octet-stream;base64," + base64.b64encode(bytes(buf)).decode()}],
    }
    if anims_channels:
        doc["animations"] = [{"name": "main", "samplers": anims_samplers, "channels": anims_channels}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    return path


def _quat_xyz(rx, ry, rz) -> list[float]:
    # R = Rz Ry Rx  ->  q = qz * qy * qx
    def q(axis, a):
        s = math.sin(a / 2)
        return [axis[0] * s, axis[1] * s, axis[2] * s, math.cos(a / 2)]

    def mul(a, b):
        ax, ay, az, aw = a
        bx, by, bz, bw = b
        return [aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
                aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz]

    return mul(mul(q((0, 0, 1), rz), q((0, 1, 0), ry)), q((1, 0, 0), rx))


def _look_quat(pos, target) -> list[float]:
    f = np.asarray(target, float) - np.asarray(pos, float)
    f /= np.linalg.norm(f)
    yaw = math.atan2(-f[0], -f[2])
    pitch = math.asin(max(-1.0, min(1.0, f[1])))
    return _quat_xyz(pitch, yaw, 0.0)


# --------------------------------------------------------------------------- OpenUSD
def to_usda(spec: SceneSpec, path: Path) -> Path:
    out = ['#usda 1.0', '(', f'    defaultPrim = "{_ident(spec.id)}"', '    upAxis = "Y"',
           f'    metersPerUnit = {spec.meters_per_unit}', f'    timeCodesPerSecond = {spec.fps}',
           '    startTimeCode = 0', f'    endTimeCode = {spec.frame_count}',
           f'    customLayerData = {{ string uss_version = "{spec.uss_version}" }}', ')', '',
           f'def Xform "{_ident(spec.id)}"', '{']
    children: dict[str | None, list] = {}
    for n in spec.nodes:
        children.setdefault(n.parent, []).append(n)
    anim = {(c.target, c.path): c for c in spec.animations}

    def emit(n, ind):
        pad = "    " * ind
        g = n.geometry
        typ = {Sphere: "Sphere", Cylinder: "Cylinder", Empty: "Xform"}.get(type(g), "Mesh")
        if isinstance(g, AssetRef):
            out.append(f'{pad}def Xform "{_ident(n.id)}" ( prepend references = @{g.uri}@ )')
        else:
            out.append(f'{pad}def {typ} "{_ident(n.id)}"')
        out.append(pad + "{")
        p2 = pad + "    "
        if isinstance(g, Sphere):
            out.append(f"{p2}double radius = {g.radius}")
        elif isinstance(g, Cylinder):
            out.append(f"{p2}double radius = {g.radius}")
            out.append(f"{p2}double height = {g.height}")
            out.append(f'{p2}uniform token axis = "Y"')
        elif isinstance(g, (Annulus, Plane)):
            P, _, I = tessellate(g, 64)
            pts = ", ".join(f"({x:.6g}, {y:.6g}, {z:.6g})" for x, y, z in P)
            out.append(f"{p2}point3f[] points = [{pts}]")
            out.append(f"{p2}int[] faceVertexCounts = [{', '.join(['3'] * len(I))}]")
            out.append(f"{p2}int[] faceVertexIndices = [{', '.join(str(int(i)) for i in I.reshape(-1))}]")
            out.append(f"{p2}uniform bool doubleSided = 1")
        if not isinstance(g, Empty):
            out.append(f"{p2}color3f[] primvars:displayColor = [({', '.join(f'{c:.4f}' for c in _hexf(n.material.base_color))})]")
            out.append(f"{p2}float[] primvars:displayOpacity = [{n.material.opacity}]")
        out.append(f'{p2}custom string uss:continuityId = "{n.continuity_id}"')
        tr = anim.get((n.id, "translation"))
        if tr:
            samples = ", ".join(f"{round(k.t * spec.fps)}: ({k.value[0]}, {k.value[1]}, {k.value[2]})" for k in tr.keyframes)
            out.append(f"{p2}double3 xformOp:translate.timeSamples = {{ {samples} }}")
        else:
            x, y, z = n.transform.translation
            out.append(f"{p2}double3 xformOp:translate = ({x}, {y}, {z})")
        rx, ry, rz = n.transform.rotation_deg
        out.append(f"{p2}float3 xformOp:rotateXYZ = ({rx}, {ry}, {rz})")
        s = n.transform.scale
        out.append(f"{p2}float3 xformOp:scale = ({s}, {s}, {s})")
        out.append(f'{p2}uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateXYZ", "xformOp:scale"]')
        for c in children.get(n.id, []):
            emit(c, ind + 1)
        out.append(pad + "}")

    for n in children.get(None, []):
        emit(n, 1)
    out.append("}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n")
    return path

