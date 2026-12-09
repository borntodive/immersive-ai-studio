"""Licensed reference assets (textures): licence gate, cache/hash, binding, renderer conventions, credits."""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import ias_plugins.astronomy as astro_plugin
import ias_plugins.astronomy.data as astro_data
from immersive_studio.core.brief import load_brief
from immersive_studio.core.external_assets import AssetFetcher, AssetUnavailable, ExternalAsset
from immersive_studio.core.pipeline import Pipeline
from immersive_studio.core.scenegraph import WorldXf
from immersive_studio.core.uss import Annulus, Material, Node, Sphere, TextureMap
from immersive_studio.render.raycast import Prim

from conftest import SATURN, make_config


def _img(path: Path, w: int, h: int, fn) -> Path:
    arr = np.zeros((h, w, 4), np.uint8)
    for x in range(w):
        arr[:, x] = fn(x / (w - 1))
    Image.fromarray(arr, "RGBA").save(path)
    return path


@pytest.fixture
def maps(tmp_path):
    # globe: left half red, right half blue; rings: alpha ramps 0 -> 1 from r0 to r1, green
    globe = _img(tmp_path / "globe.png", 64, 32, lambda u: (255, 0, 0, 255) if u < 0.5 else (0, 0, 255, 255))
    rings = _img(tmp_path / "rings.png", 64, 4, lambda u: (0, 255, 0, int(255 * u)))
    return globe, rings


def _asset(aid, path, **kw):
    return ExternalAsset(id=aid, url=path.resolve().as_uri(), license="CC BY 4.0", credit="Test credit", **kw)


def test_licence_and_scheme_are_mandatory():
    with pytest.raises(ValueError):
        ExternalAsset(id="x", url="http://example.org/a.jpg", license="CC BY 4.0", credit="c")
    with pytest.raises(ValueError):
        ExternalAsset(id="x", url="https://example.org/a.jpg", license="unknown", credit="c")
    with pytest.raises(ValueError):
        ExternalAsset(id="x", url="https://example.org/a.jpg", license="", credit="c")


def test_fetcher_caches_and_verifies_hash(tmp_path, maps):
    calls = []

    def fetch(url):
        calls.append(url)
        return Path(url.removeprefix("file://")).read_bytes()

    f = AssetFetcher(tmp_path / "cache", fetch=fetch)
    p1, d1 = f.get(_asset("g", maps[0]))
    p2, d2 = f.get(_asset("g", maps[0]))
    assert p1 == p2 and d1 == d2 and len(calls) == 1  # second call served from cache
    with pytest.raises(AssetUnavailable, match="sha256"):
        AssetFetcher(tmp_path / "c2", fetch=fetch).get(_asset("g", maps[0], sha256="0" * 64))
    with pytest.raises(AssetUnavailable, match="network"):
        AssetFetcher(tmp_path / "c3", allow_network=False).get(
            ExternalAsset(id="n", url="https://example.org/a.jpg", license="PD", credit="cc"))


def test_mirror_is_preferred_and_verified(tmp_path, maps):
    def no_network(url):
        raise AssertionError("network must not be used when a mirror exists")

    a = ExternalAsset(id="m", url="https://example.org/a.png", license="CC BY 4.0", credit="cc",
                      mirror_path=str(maps[0]))
    path, digest = AssetFetcher(tmp_path / "c", fetch=no_network, allow_network=False).get(a)
    assert path.read_bytes() == maps[0].read_bytes()
    with pytest.raises(AssetUnavailable, match="sha256"):
        AssetFetcher(tmp_path / "c2", fetch=no_network).get(a.model_copy(update={"sha256": "1" * 64}))


def test_equirect_and_radial_conventions(maps):
    ident = WorldXf(np.eye(3), np.zeros(3), 1.0)
    tex = {"g": str(maps[0]), "r": str(maps[1])}
    globe = Prim(Node(id="g", geometry=Sphere(radius=1.0),
                      material=Material(texture=TextureMap(asset_id="g", mapping="equirect"))), ident, tex)
    # lon = atan2(-z, x): +Z -> u=0.25 (red half), -Z -> u=0.75 (blue half); same as blender_runtime
    col, _ = globe.albedo_alpha(np.array([[0.0, 0.0, 1.0], [0.0, 0.0, -1.0]]))
    assert col[0, 0] > 0.9 and col[0, 2] < 0.1 and col[1, 2] > 0.9 and col[1, 0] < 0.1
    ring = Prim(Node(id="r", geometry=Annulus(inner_radius=1.0, outer_radius=3.0),
                     material=Material(texture=TextureMap(asset_id="r", mapping="radial", r0=1.0, r1=3.0))),
                ident, tex)
    assert ring.translucent
    col, alpha = ring.albedo_alpha(np.array([[1.05, 0, 0], [2.0, 0, 0], [2.95, 0, 0], [3.5, 0, 0]]))
    assert alpha[0] < 0.1 and 0.4 < alpha[1] < 0.6 and alpha[2] > 0.9 and alpha[3] == 0
    assert col[1, 1] > 0.9


def _saturn_only(monkeypatch):
    """Keep these tests about the planet: no moon maps, and a sky map that cannot be obtained."""
    for moon in ("mimas", "enceladus"):
        monkeypatch.delitem(astro_data.TEXTURES, moon, raising=False)
    monkeypatch.setattr(astro_plugin, "SKY", astro_data.SKY.model_copy(update={"mirror_path": ""}))


def _saturn_with(monkeypatch, maps):
    _saturn_only(monkeypatch)
    tex = astro_data.TEXTURES["saturn"]
    monkeypatch.setitem(tex, "globe", {"2k": _asset("saturn-globe-2k", maps[0])})
    monkeypatch.setitem(tex, "rings", _asset("saturn-rings", maps[1]))


def test_pipeline_binds_textures_with_credits(tmp_path, monkeypatch, maps):
    _saturn_with(monkeypatch, maps)
    res = Pipeline(make_config(tmp_path / "a", deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert res.report.passed
    credits = res.manifest["credits"]
    assert {c["asset"] for c in credits} == {"saturn-globe-2k", "saturn-rings"}
    assert all(c["license"] == "CC BY 4.0" and len(c["sha256"]) == 64 for c in credits)
    assert (res.run_dir / "CREDITS.txt").read_text().count("Test credit") == 2
    spec = next(iter(res.specs.values()))
    textured = {n.id: n.material.texture for n in spec.nodes if n.material.texture}
    assert len(textured) == 2 and all(len(t.sha256) == 64 for t in textured.values())
    assert any(s.startswith("asset:") for s in spec.provenance.source_ids)
    # the textured render differs from the procedural one
    plain = Pipeline(make_config(tmp_path / "b", deliveries=["flat_2d"]))
    brief = load_brief(SATURN)
    for env in brief.environments:
        env.params["reference_textures"] = False
    base = plain.run(brief)
    assert res.manifest["frame_digests"] != base.manifest["frame_digests"]
    assert "credits" in base.manifest and base.manifest["credits"] == []


def test_unavailable_asset_falls_back_with_warning(tmp_path, monkeypatch):
    # fetch_external_assets=False, no mirrored copy: no image can be obtained
    _saturn_only(monkeypatch)
    tex = astro_data.TEXTURES["saturn"]
    monkeypatch.setitem(tex, "globe", {k: v.model_copy(update={"mirror_path": ""}) for k, v in tex["globe"].items()})
    monkeypatch.setitem(tex, "rings", tex["rings"].model_copy(update={"mirror_path": ""}))
    res = Pipeline(make_config(tmp_path, deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert res.report.passed
    codes = [i.code for i in res.report.issues if i.severity == "warning"]
    assert codes.count("asset.unavailable") == 3  # globe, rings, sky
    spec = next(iter(res.specs.values()))
    assert all(n.material.texture is None for n in spec.nodes)  # never an untracked image
    assert spec.sky.texture is None
    uss = json.loads(next(res.run_dir.joinpath("uss").glob("*.uss.json")).read_text())
    assert all(n["material"]["texture"] is None for n in uss["nodes"])


def test_undeclared_texture_is_an_error(tmp_path):
    pipe = Pipeline(make_config(tmp_path))
    pipe._ext_assets = {}
    from immersive_studio.core.uss import CameraSpec, SceneSpec
    spec = SceneSpec(id="s", duration_s=1.0, cameras=[CameraSpec(id="main", position=(0, 0, 5), target=(0, 0, 0))], nodes=[Node(id="n", geometry=Sphere(radius=1.0), material=Material(
        texture=TextureMap(asset_id="ghost", mapping="equirect")))])
    pipe._resolve_assets([spec])
    assert [i.code for i in pipe.asset_issues] == ["asset.undeclared"]
    assert spec.nodes[0].material.texture is None


@pytest.mark.skipif(os.environ.get("IAS_FETCH_REAL_ASSETS") != "1",
                    reason="downloads real reference textures (CI blender job only)")
def test_real_reference_textures_render(tmp_path):
    """Download the real licensed maps, print their hashes and render textured vs procedural frames."""
    from immersive_studio.render.base import BlenderBackend, PreviewBackend
    from immersive_studio.render.quality import PROFILES
    root = Path(os.environ.get("IAS_ARTIFACTS") or tmp_path) / "reference-textures"
    pipe = Pipeline(make_config(tmp_path / "wd", fetch_external_assets=True, deliveries=["flat_2d"]))
    est = pipe.estimate(load_brief(SATURN))
    assert est["frames"] > 0
    assert {c["asset"] for c in pipe.credits} == {"saturn-globe-2k", "saturn-rings", "mimas-globe",
                                                  "enceladus-globe", "stars-milky-way"}, pipe.asset_issues
    for c in pipe.credits:
        print(f"ASSET {c['asset']} sha256={c['sha256']} url={c['url']}")
    textured = next(iter(pipe._last_specs.values()))
    plain = textured.model_copy(deep=True)
    for n in plain.nodes:
        n.material.texture = None
    q = {**PROFILES["draft"].blender_settings(), "samples": 24}
    blender = BlenderBackend()
    for label, spec, tex in (("textured", textured, pipe.texture_paths), ("procedural", plain, {})):
        kw = dict(projection="perspective", eyes=(0,), width=480, height=270, frames=[0, 48])
        if blender.available():
            blender.render_frames(spec, out_dir=root / f"blender-{label}", quality=q, textures=tex, **kw)
        PreviewBackend().render_frames(spec, out_dir=root / f"preview-{label}", supersample=2, textures=tex, **kw)
    # every other scene (moons, finale), textured, to review framing and the sky map
    for sid, spec in list(pipe._last_specs.items())[1:]:
        kw = dict(projection="perspective", eyes=(0,), width=480, height=270, frames=[0, 96])
        if blender.available():
            blender.render_frames(spec, out_dir=root / f"blender-{sid}", quality=q, textures=pipe.texture_paths, **kw)
    a = np.asarray(Image.open(root / "preview-textured" / "mono" / "00000.png"), float)
    b = np.asarray(Image.open(root / "preview-procedural" / "mono" / "00000.png"), float)
    assert np.abs(a - b).mean() > 1.0  # the reference maps visibly change the look


def test_shipped_mirrors_match_their_pins(tmp_path):
    """Every mirrored reference asset is present, licensed and matches its pinned sha256 (offline)."""
    from immersive_studio.core.plugins import PluginRegistry
    reg = PluginRegistry().discover()
    assets = [a for pid in reg.ids for a in reg.get(pid).reference_assets()]
    assert assets
    for a in assets:
        assert a.sha256 and Path(a.mirror_path).is_file(), a.id
        AssetFetcher(tmp_path / "c", allow_network=False).get(a)  # raises on mismatch


def test_downscale_on_download_is_pinned_to_the_result(tmp_path):
    from immersive_studio.core.external_assets import prepare
    big = _img(tmp_path / "big.png", 256, 128, lambda u: (int(255 * u), 0, 0, 255))
    a = _asset("big", big, max_width=64)
    out = prepare(a, big.read_bytes())
    import io
    assert Image.open(io.BytesIO(out)).size == (64, 32)
    assert prepare(_asset("big", big), big.read_bytes()) == big.read_bytes()  # no max_width: untouched
    path, digest = AssetFetcher(tmp_path / "cache").get(a)
    assert Image.open(path).size == (64, 32)
    assert AssetFetcher(tmp_path / "cache2").get(a.model_copy(update={"sha256": digest}))[1] == digest


def test_sky_texture_is_bound_and_rendered(tmp_path, monkeypatch, maps):
    _saturn_only(monkeypatch)
    sky = _asset("stars-milky-way", maps[0])
    monkeypatch.setattr(astro_plugin, "SKY", sky)
    res = Pipeline(make_config(tmp_path / "a", deliveries=["flat_2d"])).run(load_brief(SATURN))
    assert res.report.passed
    assert "stars-milky-way" in {c["asset"] for c in res.manifest["credits"]}
    spec = next(iter(res.specs.values()))
    assert spec.sky.texture is not None and len(spec.sky.texture.sha256) == 64
    assert "asset:stars-milky-way" in spec.provenance.source_ids


def test_raycast_sky_texture_convention(maps):
    from immersive_studio.core.uss import CameraSpec, SceneSpec, Sky
    from immersive_studio.render.raycast import PreviewRaycaster
    rc = PreviewRaycaster()
    rc._textures = {"s": str(maps[0])}
    spec = SceneSpec(id="t", duration_s=1.0, cameras=[CameraSpec(id="cam", position=(0, 0, 0), target=(0, 0, -1))],
                     sky=Sky(texture=TextureMap(asset_id="s", mapping="equirect"), texture_strength=1.0))
    # Blender environment convention: u = atan2(z, x)/2pi + 0.5 -> +Z at u=0.75 (blue), -Z at u=0.25 (red)
    col = rc._sky(spec, np.array([[0.0, 0.0, 1.0], [0.0, 0.0, -1.0]]))
    assert col[0, 2] > 0.9 and col[0, 0] < 0.1 and col[1, 0] > 0.9 and col[1, 2] < 0.1


def test_blender_job_keeps_the_sky_texture(maps):
    from immersive_studio.core.uss import CameraSpec, SceneSpec, Sky
    from immersive_studio.render.base import BlenderBackend
    spec = SceneSpec(id="t", duration_s=1.0, cameras=[CameraSpec(id="cam", position=(0, 0, 0), target=(0, 0, -1))],
                     sky=Sky(texture=TextureMap(asset_id="s", mapping="equirect")))
    job = BlenderBackend.job(spec, projection="perspective", eyes=(0,), width=8, height=8, frames=[0],
                             out_dir=Path("/tmp"), quality={}, textures={"s": str(maps[0]), "unused": str(maps[1])})
    assert set(job["textures"]) == {"s"}
