"""Generate a self-contained Blender (bpy) script from a USS document.

The script recreates primitives, materials, lights, the active camera and the
animation channels as keyframes, then exposes ``configure_render`` which sets
the projection (panoramic equirect/fisheye in Cycles, stereo views) and renders.
Tested for generation only in P0 CI (Blender is not installed in CI).
"""
from __future__ import annotations

import json

from ..core.uss import Annulus, AssetRef, Cylinder, Empty, Plane, SceneSpec, Sphere

_PRELUDE = r'''
import bpy, math, json
from mathutils import Vector

def _hex(h):
    h = h.lstrip('#'); return tuple(int(h[i:i+2], 16) / 255.0 for i in (0, 2, 4)) + (1.0,)

def _mat(name, m):
    mat = bpy.data.materials.new(name); mat.use_nodes = True
    bsdf = mat.node_tree.nodes['Principled BSDF']
    bsdf.inputs['Base Color'].default_value = _hex(m['base_color'])
    bsdf.inputs['Roughness'].default_value = m['roughness']
    if m['emissive_strength'] > 0:
        key = 'Emission Color' if 'Emission Color' in bsdf.inputs else 'Emission'
        bsdf.inputs[key].default_value = _hex(m['emissive'])
        bsdf.inputs['Emission Strength'].default_value = m['emissive_strength']
    bsdf.inputs['Alpha'].default_value = m['opacity']
    return mat

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
OBJ = {}
'''

_RENDER = r'''
def configure_render(projection, width, height, eyes, frames, out_dir):
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 32
    scene.render.resolution_x, scene.render.resolution_y = width, height
    cam = scene.camera.data
    if projection != 'perspective':
        cam.type = 'PANO'
        try:
            cam.panorama_type = {'equirect360': 'EQUIRECTANGULAR', 'equirect180': 'EQUIRECTANGULAR',
                                 'fisheye180': 'FISHEYE_EQUIDISTANT'}[projection]
        except AttributeError:
            cam.cycles.panorama_type = 'EQUIRECTANGULAR'
        if projection == 'equirect180':
            cam.longitude_min, cam.longitude_max = -math.pi / 2, math.pi / 2
        if projection == 'fisheye180':
            cam.fisheye_fov = math.pi
    if len(eyes) == 2:
        scene.render.use_multiview = True
        scene.render.views_format = 'STEREO_3D'
        cam.stereo.interocular_distance = IPD
        cam.stereo.use_spherical_stereo = projection.startswith('equirect')
    for f in frames:
        scene.frame_set(f)
        scene.render.filepath = f"{out_dir}/{f:05d}"
        bpy.ops.render.render(write_still=True)
'''


def uss_to_bpy(spec: SceneSpec) -> str:
    lines = [_PRELUDE, f"scene.render.fps = {spec.fps}",
             f"scene.frame_end = {spec.frame_count}",
             f"scene.unit_settings.scale_length = {spec.meters_per_unit}"]
    for n in spec.nodes:
        g = n.geometry
        m = json.dumps(n.material.model_dump(mode="json"))
        if isinstance(g, Sphere):
            lines.append(f"bpy.ops.mesh.primitive_uv_sphere_add(radius={g.radius}, segments=64, ring_count=32)")
            lines.append(f"bpy.context.object.scale[2] = {1 - g.flattening}")
        elif isinstance(g, Cylinder):
            lines.append(f"bpy.ops.mesh.primitive_cylinder_add(radius={g.radius}, depth={g.height}, "
                         f"location=(0, 0, {g.height / 2}))")
            lines.append("bpy.ops.object.transform_apply(location=True)")
        elif isinstance(g, Annulus):
            lines.append(f"bpy.ops.mesh.primitive_circle_add(vertices=128, radius={g.outer_radius}, "
                         f"fill_type='NOTHING')")
            lines.append("o = bpy.context.object; bpy.ops.object.mode_set(mode='EDIT'); "
                         "bpy.ops.mesh.select_all(action='SELECT'); "
                         f"bpy.ops.mesh.extrude_region_shrink_fatten(TRANSFORM_OT_shrink_fatten="
                         f"{{'value': {g.outer_radius - g.inner_radius}}}); bpy.ops.object.mode_set(mode='OBJECT')")
        elif isinstance(g, Plane):
            lines.append("bpy.ops.mesh.primitive_plane_add(size=10000)")
        elif isinstance(g, Empty):
            lines.append("bpy.ops.object.empty_add(type='PLAIN_AXES')")
        elif isinstance(g, AssetRef):
            importer = {"gltf": "bpy.ops.import_scene.gltf", "glb": "bpy.ops.import_scene.gltf",
                        "usd": "bpy.ops.wm.usd_import", "usda": "bpy.ops.wm.usd_import",
                        "usdz": "bpy.ops.wm.usd_import"}.get(g.format)
            if importer is None:
                lines.append(f"# unsupported asset format {g.format} for {n.id}; skipped")
                continue
            lines.append(f"{importer}(filepath={g.uri!r})")
        # USS is Y-up; Blender is Z-up: rotate +90deg about X on the root empty below
        tx, ty, tz = n.transform.translation
        rx, ry, rz = n.transform.rotation_deg
        lines += [
            "o = bpy.context.object",
            f"o.name = {n.id!r}",
            f"o.data.materials.append(_mat({n.id + '-mat'!r}, json.loads({m!r})))" if not isinstance(g, (AssetRef, Empty)) else "",
            f"o.location = ({tx}, {-tz}, {ty})",
            f"o.rotation_euler = (math.radians({rx}), math.radians({-rz}), math.radians({ry}))",
            f"o.scale = (o.scale[0]*{n.transform.scale}, o.scale[1]*{n.transform.scale}, o.scale[2]*{n.transform.scale})",
            f"OBJ[{n.id!r}] = o",
        ]
    for n in spec.nodes:
        if n.parent:
            lines.append(f"OBJ[{n.id!r}].parent = OBJ[{n.parent!r}]")
    for L in spec.lights:
        if L.type == "directional":
            lines.append(f"ld = bpy.data.lights.new({L.id!r}, 'SUN'); ld.energy = {L.intensity * 3}")
            dx, dy, dz = L.direction
            lines.append(f"lo = bpy.data.objects.new({L.id!r}, ld); scene.collection.objects.link(lo)")
            lines.append(f"lo.rotation_euler = Vector(({dx}, {-dz}, {dy})).to_track_quat('-Z', 'Y').to_euler()")
        else:
            px, py, pz = L.position
            lines.append(f"ld = bpy.data.lights.new({L.id!r}, 'POINT'); ld.energy = {L.intensity * 100}")
            lines.append(f"lo = bpy.data.objects.new({L.id!r}, ld); scene.collection.objects.link(lo); "
                         f"lo.location = ({px}, {-pz}, {py})")
    cam = next(c for c in spec.cameras if c.id == spec.active_camera)
    px, py, pz = cam.position
    tx, ty, tz = cam.target
    lines += [
        "cd = bpy.data.cameras.new('cam'); co = bpy.data.objects.new('cam', cd); scene.collection.objects.link(co)",
        f"cd.angle = math.radians({cam.fov_deg}); cd.clip_end = 1e9",
        f"co.location = ({px}, {-pz}, {py})",
        f"co.rotation_euler = (Vector(({tx}, {-tz}, {ty})) - co.location).to_track_quat('-Z', 'Y').to_euler()",
        "scene.camera = co",
        f"IPD = {cam.ipd * spec.meters_per_unit}",
    ]
    for ch in spec.animations:
        if ch.path.startswith("camera.") or ch.path not in ("translation", "scale"):
            lines.append(f"# channel {ch.target}.{ch.path} exported via USD path in P1")
            continue
        for k in ch.keyframes:
            f = round(k.t * spec.fps) + 1
            if ch.path == "translation":
                x, y, z = k.value[:3]
                lines.append(f"OBJ[{ch.target!r}].location = ({x}, {-z}, {y}); "
                             f"OBJ[{ch.target!r}].keyframe_insert('location', frame={f})")
            else:
                s = k.value[0]
                lines.append(f"OBJ[{ch.target!r}].scale = ({s}, {s}, {s}); "
                             f"OBJ[{ch.target!r}].keyframe_insert('scale', frame={f})")
    lines.append(_RENDER)
    return "\n".join(x for x in lines if x)
