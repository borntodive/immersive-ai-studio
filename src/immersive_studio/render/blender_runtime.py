"""USS interpreter that runs *inside Blender* (``blender -b --python`` or a Python with ``bpy``).

Usage: <blender|python> ... blender_runtime.py -- job.json
job.json = {"uss": <SceneSpec JSON>, "projection", "eyes", "width", "height",
            "frames", "fps", "out_dir", "quality": <QualityProfile dict>}

It is shipped as a file and never imported by the studio package (no bpy
dependency outside Blender). Coordinates: USS is Y-up, Blender is Z-up;
p_blender = C @ p_uss with C = [[1,0,0],[0,0,-1],[0,1,0]].
"""
import json
import math
import os
import sys

import bpy
import bmesh
from mathutils import Matrix, Vector

C = Matrix(((1, 0, 0), (0, 0, -1), (0, 1, 0)))


# --------------------------------------------------------------------------- helpers
def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgba(hexstr, alpha=1.0):
    h = hexstr.lstrip("#")
    return tuple(srgb_to_linear(int(h[i:i + 2], 16) / 255.0) for i in (0, 2, 4)) + (alpha,)


def vec(p):
    return C @ Vector(p)


def rot_uss(deg):
    ax, ay, az = (math.radians(a) for a in deg)
    Rx = Matrix.Rotation(ax, 3, "X")
    Ry = Matrix.Rotation(ay, 3, "Y")
    Rz = Matrix.Rotation(az, 3, "Z")
    return Rz @ Ry @ Rx


def local_matrix(translation, rotation_deg, scale):
    R = C @ rot_uss(rotation_deg) @ C.transposed()
    M = R.to_4x4() @ Matrix.Diagonal((scale, scale, scale, 1.0))
    M.translation = vec(translation)
    return M


def set_interp(kind):
    prefs = bpy.context.preferences.edit
    prefs.keyframe_new_interpolation_type = {"linear": "LINEAR", "step": "CONSTANT", "smooth": "BEZIER"}[kind]


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


# --------------------------------------------------------------------------- materials
def _nodes(mat):
    if hasattr(mat, "use_nodes"):
        try:
            mat.use_nodes = True
        except Exception:
            pass
    return mat.node_tree.nodes, mat.node_tree.links


def _ramp(nodes, stops, interp="LINEAR"):
    r = nodes.new("ShaderNodeValToRGB")
    cr = r.color_ramp
    cr.interpolation = interp
    while len(cr.elements) > 1:
        cr.elements.remove(cr.elements[-1])
    for i, (pos, col) in enumerate(stops):
        e = cr.elements[0] if i == 0 else cr.elements.new(pos)
        e.position = pos
        e.color = col
    return r


def _math(nodes, links, op, a=None, b=None, va=None, vb=None):
    n = nodes.new("ShaderNodeMath")
    n.operation = op
    if a is not None:
        links.new(a, n.inputs[0])
    elif va is not None:
        n.inputs[0].default_value = va
    if b is not None:
        links.new(b, n.inputs[1])
    elif vb is not None:
        n.inputs[1].default_value = vb
    return n.outputs[0]


TEXTURES = {}  # asset id -> local image path (from job["textures"])


def _texture(nodes, links, bsdf, m, tc):
    """Bind an equirect (sphere) or radial (annulus) image texture; mirrors raycast.py conventions."""
    tex = m.get("texture")
    path = TEXTURES.get(tex["asset_id"]) if tex else None
    if not path or not os.path.exists(path):
        return False
    img = nodes.new("ShaderNodeTexImage")
    img.image = bpy.data.images.load(path, check_existing=True)
    img.interpolation = "Cubic"
    sep = nodes.new("ShaderNodeSeparateXYZ")
    links.new(tc.outputs["Object"], sep.inputs[0])
    comb = nodes.new("ShaderNodeCombineXYZ")
    if tex["mapping"] == "equirect":
        img.extension = "REPEAT"
        ln = nodes.new("ShaderNodeVectorMath")
        ln.operation = "LENGTH"
        links.new(tc.outputs["Object"], ln.inputs[0])
        lat = _math(nodes, links, "ARCSINE", _math(nodes, links, "DIVIDE", sep.outputs["Z"], ln.outputs["Value"]))
        lon = _math(nodes, links, "ARCTAN2", sep.outputs["Y"], sep.outputs["X"])
        u = _math(nodes, links, "MULTIPLY_ADD", lon, vb=1.0 / (2 * math.pi))
        u.node.inputs[2].default_value = 0.5
        v = _math(nodes, links, "MULTIPLY_ADD", lat, vb=1.0 / math.pi)
        v.node.inputs[2].default_value = 0.5
        links.new(u, comb.inputs["X"])
        links.new(v, comb.inputs["Y"])
        links.new(comb.outputs[0], img.inputs["Vector"])
        links.new(img.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        img.extension = "CLIP"  # outside [r0, r1] -> transparent
        r = _math(nodes, links, "SQRT", _math(nodes, links, "ADD",
                                               _math(nodes, links, "POWER", sep.outputs["X"], vb=2),
                                               _math(nodes, links, "POWER", sep.outputs["Y"], vb=2)))
        mr = nodes.new("ShaderNodeMapRange")
        mr.clamp = False
        links.new(r, mr.inputs["Value"])
        mr.inputs["From Min"].default_value = tex["r0"]
        mr.inputs["From Max"].default_value = tex["r1"]
        links.new(mr.outputs["Result"], comb.inputs["X"])
        comb.inputs["Y"].default_value = 0.5
        links.new(comb.outputs[0], img.inputs["Vector"])
        links.new(img.outputs["Color"], bsdf.inputs["Base Color"])
        links.new(_math(nodes, links, "MULTIPLY", img.outputs["Alpha"], vb=m["opacity"]), bsdf.inputs["Alpha"])
    return True


def make_material(name, m, flat_disc=False):
    mat = bpy.data.materials.new(name)
    nodes, links = _nodes(mat)
    bsdf = nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = rgba(m["base_color"])
    bsdf.inputs["Roughness"].default_value = m["roughness"]
    if m["emissive_strength"] > 0:
        key = "Emission Color" if "Emission Color" in bsdf.inputs else "Emission"
        bsdf.inputs[key].default_value = rgba(m["emissive"])
        bsdf.inputs["Emission Strength"].default_value = m["emissive_strength"] * 2.0
    bsdf.inputs["Alpha"].default_value = m["opacity"]
    pat = m.get("pattern")
    if pat:
        tc = nodes.new("ShaderNodeTexCoord")
        obj = tc.outputs["Object"]
        if pat["type"] == "latitude_bands":
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(obj, sep.inputs[0])
            ln = nodes.new("ShaderNodeVectorMath")
            ln.operation = "LENGTH"
            links.new(obj, ln.inputs[0])
            sin_lat = _math(nodes, links, "DIVIDE", sep.outputs["Z"], ln.outputs["Value"])
            lat = _math(nodes, links, "ARCSINE", sin_lat)
            v = _math(nodes, links, "MULTIPLY", lat, vb=pat["frequency"])
            if pat.get("turbulence"):
                nz = nodes.new("ShaderNodeTexNoise")
                nz.inputs["Scale"].default_value = 6.0
                links.new(tc.outputs["Generated"], nz.inputs["Vector"])
                d = _math(nodes, links, "SUBTRACT", nz.outputs["Fac"], vb=0.5)
                v = _math(nodes, links, "ADD", v, _math(nodes, links, "MULTIPLY", d, vb=pat["turbulence"]))
            s = _math(nodes, links, "SINE", v)
            u = _math(nodes, links, "MULTIPLY_ADD", s, vb=0.5)
            u.node.inputs[2].default_value = 0.5
            cols = pat["colors"]
            ramp = _ramp(nodes, [(i / (len(cols) - 1), rgba(c)) for i, c in enumerate(cols)])
            links.new(u, ramp.inputs["Fac"])
            links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
        elif pat["type"] == "radial_bands":
            sep = nodes.new("ShaderNodeSeparateXYZ")
            links.new(obj, sep.inputs[0])
            r = _math(nodes, links, "SQRT", _math(nodes, links, "ADD",
                                                   _math(nodes, links, "POWER", sep.outputs["X"], vb=2),
                                                   _math(nodes, links, "POWER", sep.outputs["Y"], vb=2)))
            bands = pat["bands"]
            r0, r1 = bands[0]["r0"], bands[-1]["r1"]
            mr = nodes.new("ShaderNodeMapRange")
            links.new(r, mr.inputs["Value"])
            mr.inputs["From Min"].default_value = r0
            mr.inputs["From Max"].default_value = r1
            stops = [((b["r0"] - r0) / (r1 - r0), rgba(b["color"], b["opacity"])) for b in bands[:31]]
            ramp = _ramp(nodes, stops, "CONSTANT")
            links.new(mr.outputs["Result"], ramp.inputs["Fac"])
            links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
            alpha = _math(nodes, links, "MULTIPLY", ramp.outputs["Alpha"], vb=m["opacity"])
            links.new(alpha, bsdf.inputs["Alpha"])
        elif pat["type"] == "checker":
            ck = nodes.new("ShaderNodeTexChecker")
            links.new(obj, ck.inputs["Vector"])
            ck.inputs["Scale"].default_value = 1.0 / max(pat["size"], 1e-6)
            ck.inputs["Color1"].default_value = rgba(pat["colors"][0])
            ck.inputs["Color2"].default_value = rgba(pat["colors"][1])
            links.new(ck.outputs["Color"], bsdf.inputs["Base Color"])
        elif pat["type"] == "noise":
            nz = nodes.new("ShaderNodeTexNoise")
            links.new(obj, nz.inputs["Vector"])
            nz.inputs["Scale"].default_value = pat["scale"]
            nz.inputs["Detail"].default_value = 8.0
            ramp = _ramp(nodes, [(0.3, rgba(pat["colors"][0])), (0.7, rgba(pat["colors"][1]))])
            links.new(nz.outputs["Fac"], ramp.inputs["Fac"])
            links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
            bump = nodes.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = 0.3
            links.new(nz.outputs["Fac"], bump.inputs["Height"])
            links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    if m.get("texture"):
        _texture(nodes, links, bsdf, m, nodes.new("ShaderNodeTexCoord"))
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED" if (m["opacity"] < 1 or flat_disc) else "DITHERED"
    return mat


# --------------------------------------------------------------------------- geometry
def make_object(node):
    g = node["geometry"]
    t = g["type"]
    name = node["id"]
    if t == "empty":
        obj = bpy.data.objects.new(name, None)
        return link(obj)
    if t == "asset":
        root = link(bpy.data.objects.new(name, None))
        before = set(bpy.data.objects)
        uri = g["uri"]
        if g["format"] in ("gltf", "glb"):
            bpy.ops.import_scene.gltf(filepath=uri)
        elif g["format"] in ("usd", "usda", "usdz"):
            bpy.ops.wm.usd_import(filepath=uri)
        for o in set(bpy.data.objects) - before:
            if o.parent is None:
                o.parent = root
        return root
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    if t == "sphere":
        bmesh.ops.create_uvsphere(bm, u_segments=128, v_segments=64, radius=g["radius"])
        bmesh.ops.scale(bm, vec=(1, 1, 1 - g.get("flattening", 0.0)), verts=bm.verts)
    elif t == "cylinder":
        bmesh.ops.create_cone(bm, cap_ends=True, segments=64, radius1=g["radius"], radius2=g["radius"],
                              depth=g["height"])
        bmesh.ops.translate(bm, vec=(0, 0, g["height"] / 2), verts=bm.verts)
    elif t == "annulus":
        n = 256
        ri, ro = g["inner_radius"], g["outer_radius"]
        inner = [bm.verts.new((ri * math.cos(2 * math.pi * k / n), ri * math.sin(2 * math.pi * k / n), 0))
                 for k in range(n)]
        outer = [bm.verts.new((ro * math.cos(2 * math.pi * k / n), ro * math.sin(2 * math.pi * k / n), 0))
                 for k in range(n)]
        for k in range(n):
            j = (k + 1) % n
            bm.faces.new((inner[k], outer[k], outer[j], inner[j]))
    elif t == "plane":
        e = 5000.0
        vs = [bm.verts.new(p) for p in ((-e, -e, 0), (e, -e, 0), (e, e, 0), (-e, e, 0))]
        bm.faces.new(vs)
    bm.to_mesh(mesh)
    bm.free()
    for p in mesh.polygons:
        p.use_smooth = t in ("sphere", "cylinder")
    obj = link(bpy.data.objects.new(name, mesh))
    mesh.materials.append(make_material(name + "-mat", node["material"], flat_disc=t == "annulus"))
    if not node.get("cast_shadows", True):
        obj.visible_shadow = False
    return obj


# --------------------------------------------------------------------------- world
def make_world(sky):
    w = bpy.data.worlds.new("world")
    bpy.context.scene.world = w
    nodes, links = _nodes(w)
    bg = nodes.get("Background")
    tc = nodes.new("ShaderNodeTexCoord")
    sep = nodes.new("ShaderNodeSeparateXYZ")
    links.new(tc.outputs["Generated"], sep.inputs[0])
    tex = sky.get("texture")
    path = TEXTURES.get(tex["asset_id"]) if tex else None
    if path and os.path.exists(path):
        # equirect background; the default vector of an environment texture is the view direction,
        # which matches raycast.py (USS -> Blender axes x, -z, y)
        env = nodes.new("ShaderNodeTexEnvironment")
        env.image = bpy.data.images.load(path, check_existing=True)
        env.interpolation = "Cubic"
        env.projection = "EQUIRECTANGULAR"
        links.new(env.outputs["Color"], bg.inputs["Color"])
        # seen by the camera only: a backdrop at infinity must not light the scene (the key light does)
        lp = nodes.new("ShaderNodeLightPath")
        k = float(sky.get("texture_strength", 1.0))
        links.new(_math(nodes, links, "MULTIPLY", lp.outputs["Is Camera Ray"], vb=k), bg.inputs["Strength"])
        return
    ramp = _ramp(nodes, [(0.0, rgba(sky["horizon"])), (1.0, rgba(sky["zenith"]))])
    if sky["type"] == "color":
        bg.inputs["Color"].default_value = rgba(sky["zenith"])
        color = None
    else:
        z = _math(nodes, links, "MAXIMUM", sep.outputs["Z"], vb=0.0)
        links.new(_math(nodes, links, "POWER", z, vb=0.6), ramp.inputs["Fac"])
        color = ramp.outputs["Color"]
    if sky["type"] == "starfield" and color is not None:
        vor = nodes.new("ShaderNodeTexVoronoi")
        vor.inputs["Scale"].default_value = 300.0
        links.new(tc.outputs["Generated"], vor.inputs["Vector"])
        # a star covers ~pi*r^2 of its Voronoi cell: radius chosen so coverage ~= star_density
        radius = math.sqrt(max(sky["star_density"], 1e-6) / math.pi)
        star = _math(nodes, links, "LESS_THAN", vor.outputs["Distance"], vb=radius)
        mag = nodes.new("ShaderNodeTexNoise")  # per-star brightness variation
        mag.inputs["Scale"].default_value = 900.0
        links.new(tc.outputs["Generated"], mag.inputs["Vector"])
        bright = _math(nodes, links, "MULTIPLY", star, _math(nodes, links, "POWER", mag.outputs["Fac"], vb=3.0))
        bright = _math(nodes, links, "MULTIPLY", bright, vb=12.0)
        add = nodes.new("ShaderNodeMix")
        add.data_type = "RGBA"
        add.blend_type = "ADD"
        add.inputs["Factor"].default_value = 1.0
        links.new(color, add.inputs[6])
        links.new(bright, add.inputs[7])
        color = add.outputs[2]
    if color is not None:
        links.new(color, bg.inputs["Color"])
    bg.inputs["Strength"].default_value = 1.0 if sky["type"] != "starfield" else 0.6


# --------------------------------------------------------------------------- lights / camera
def make_lights(lights, units_scale):
    for L in lights:
        if L["type"] == "directional":
            ld = bpy.data.lights.new(L["id"], "SUN")
            ld.energy = L["intensity"] * 4.0
            ld.angle = math.radians(0.6)
            ld.color = rgba(L["color"])[:3]
            lo = link(bpy.data.objects.new(L["id"], ld))
            d = vec(L["direction"])
            lo.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
        else:
            ld = bpy.data.lights.new(L["id"], "POINT")
            ld.energy = L["intensity"] * 60.0
            ld.color = rgba(L["color"])[:3]
            lo = link(bpy.data.objects.new(L["id"], ld))
            lo.location = vec(L["position"])


def make_camera(spec, job):
    cam = next(c for c in spec["cameras"] if c["id"] == spec["active_camera"])
    cd = bpy.data.cameras.new("cam")
    co = link(bpy.data.objects.new("cam", cd))
    tgt = link(bpy.data.objects.new("cam_target", None))
    co.location = vec(cam["position"])
    tgt.location = vec(cam["target"])
    con = co.constraints.new("TRACK_TO")
    con.target = tgt
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"
    cd.lens_unit = "FOV"
    fov = math.radians(cam["fov_deg"])
    cd.sensor_fit = "VERTICAL"
    cd.angle = fov
    dist = (Vector(cam["position"]) - Vector(cam["target"])).length
    cd.clip_start = max(1e-3, dist * 1e-4)
    cd.clip_end = dist * 1e4
    proj = job["projection"]
    if proj != "perspective":
        cd.type = "PANO"
        holder = cd if hasattr(cd, "panorama_type") else cd.cycles
        if proj.startswith("equirect"):
            holder.panorama_type = "EQUIRECTANGULAR"
            if proj == "equirect180":
                holder.longitude_min, holder.longitude_max = -math.pi / 2, math.pi / 2
        else:
            holder.panorama_type = "FISHEYE_EQUIDISTANT"
            holder.fisheye_fov = math.pi
    if len(job["eyes"]) == 2:
        sc = bpy.context.scene
        sc.render.use_multiview = True
        sc.render.views_format = "STEREO_3D"
        sc.render.image_settings.views_format = "INDIVIDUAL"
        cd.stereo.convergence_mode = "PARALLEL"
        cd.stereo.interocular_distance = cam["ipd"]
        cd.stereo.use_spherical_stereo = proj.startswith("equirect")
    return co, tgt


# --------------------------------------------------------------------------- animation
def animate(spec, objs, cam_obj, tgt_obj, fps):
    for ch in spec["animations"]:
        set_interp(ch["interpolation"])
        if ch["path"].startswith("camera."):
            target = cam_obj if ch["path"] == "camera.position" else tgt_obj
            for k in ch["keyframes"]:
                target.location = vec(k["value"][:3])
                target.keyframe_insert("location", frame=k["t"] * fps + 1)
            continue
        obj, node = objs[ch["target"]]
        for k in ch["keyframes"]:
            v = k["value"]
            if ch["path"] == "translation":
                obj.location = vec(v[:3])
                obj.keyframe_insert("location", frame=k["t"] * fps + 1)
            elif ch["path"] == "rotation_deg":
                obj.rotation_euler = (C @ rot_uss(v[:3]) @ C.transposed()).to_euler("XYZ")
                obj.keyframe_insert("rotation_euler", frame=k["t"] * fps + 1)
            else:
                obj.scale = (v[0], v[0], v[0])
                obj.keyframe_insert("scale", frame=k["t"] * fps + 1)


# --------------------------------------------------------------------------- render settings
def configure(job, spec):
    sc = bpy.context.scene
    q = job["quality"]
    sc.render.engine = "CYCLES"
    sc.cycles.samples = max(1, q["samples"])
    sc.cycles.use_adaptive_sampling = True
    sc.cycles.adaptive_threshold = q["adaptive_threshold"]
    sc.cycles.max_bounces = q["max_bounces"]
    sc.cycles.use_denoising = q["denoise"]
    sc.render.use_motion_blur = q["motion_blur"]
    sc.render.resolution_x, sc.render.resolution_y = job["width"], job["height"]
    sc.render.resolution_percentage = 100
    sc.render.fps = job["fps"]
    sc.frame_start = 1
    sc.frame_end = max(job["frames"]) + 1 if job["frames"] else 1
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.image_settings.color_depth = "8"
    sc.render.film_transparent = False
    sc.cycles.seed = int(spec.get("provenance", {}).get("generator_seed", 0))
    for vt in ("AgX", "Filmic", "Standard"):
        try:
            sc.view_settings.view_transform = vt
            break
        except TypeError:
            continue
    try:  # use a GPU when present (RunPod), otherwise CPU
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev_type in ("OPTIX", "CUDA", "HIP", "METAL"):
            try:
                prefs.compute_device_type = dev_type
                prefs.get_devices()
                gpus = [d for d in prefs.devices if d.type != "CPU"]
                if gpus:
                    for d in prefs.devices:
                        d.use = True
                    sc.cycles.device = "GPU"
                    break
            except TypeError:
                continue
    except Exception:
        pass


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    with open(argv[0]) as fh:
        job = json.load(fh)
    spec = job["uss"]
    TEXTURES.update(job.get("textures") or {})
    bpy.ops.wm.read_factory_settings(use_empty=True)
    configure(job, spec)
    objs = {}
    for node in spec["nodes"]:
        objs[node["id"]] = (make_object(node), node)
    for nid, (obj, node) in objs.items():
        if node.get("parent"):
            obj.parent = objs[node["parent"]][0]
            obj.matrix_parent_inverse = Matrix.Identity(4)
        tr = node["transform"]
        obj.matrix_basis = local_matrix(tr["translation"], tr["rotation_deg"], tr["scale"])
        obj.hide_render = not node.get("visible", True)
    make_world(spec["sky"])
    make_lights(spec["lights"], spec.get("meters_per_unit", 1.0))
    cam_obj, tgt_obj = make_camera(spec, job)
    bpy.context.scene.camera = cam_obj
    animate(spec, objs, cam_obj, tgt_obj, job["fps"])
    out = job["out_dir"]
    stereo = len(job["eyes"]) == 2
    for sub in (("left", "right") if stereo else ("mono",)):
        os.makedirs(os.path.join(out, sub), exist_ok=True)
    tmp = os.path.join(out, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    for f in job["frames"]:
        bpy.context.scene.frame_set(f + 1)
        base = os.path.join(tmp, f"{f:05d}")
        bpy.context.scene.render.filepath = base
        bpy.ops.render.render(write_still=True)
        if stereo:
            os.replace(base + "_L.png", os.path.join(out, "left", f"{f:05d}.png"))
            os.replace(base + "_R.png", os.path.join(out, "right", f"{f:05d}.png"))
        else:
            os.replace(base + ".png", os.path.join(out, "mono", f"{f:05d}.png"))
    os.rmdir(tmp)
    with open(os.path.join(out, "blender_info.json"), "w") as fh:
        json.dump({"blender": bpy.app.version_string, "device": bpy.context.scene.cycles.device}, fh)


if __name__ == "__main__":
    main()
