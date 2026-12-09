"""Deploy options for the separate audio endpoint (ias-audio-worker); render defaults unchanged."""
from __future__ import annotations

import json

import pytest

from immersive_studio import cli
from immersive_studio.cloud import runpod_admin
from immersive_studio.cloud.runpod_admin import RunPodAdmin, RunPodAdminError

from test_runpod_admin import FakeAdmin

AUDIO = dict(name="ias-audio-worker", disk_gb=40, idle_timeout_s=5, timeout_ms=1_200_000, min_cuda="12.8")


def test_audio_endpoint_is_separate_and_configured():
    http = FakeAdmin()
    admin = RunPodAdmin("k", http=http)
    render = admin.deploy(image="ghcr.io/o/ias-gpu-worker:a", registry_user="o", registry_password="t")
    audio = admin.deploy(image="ghcr.io/o/ias-audio-worker:b", registry_user="o", registry_password="t", **AUDIO)
    assert audio["endpoint_id"] != render["endpoint_id"]
    tpl = {t["name"]: t for t in http.db["templates"]}
    assert tpl["ias-gpu-worker"]["disk"] == 20 and tpl["ias-audio-worker"]["disk"] == 40
    assert tpl["ias-audio-worker"]["image"].endswith("ias-audio-worker:b")
    eps = {e["name"].split(" ")[0]: e for e in http.db["serverless"]}
    assert eps["ias-gpu-worker"]["gpu"] == {"pools": ["ADA_24"], "count": 1}  # render body unchanged
    assert eps["ias-gpu-worker"]["timeout"] == 3_600_000
    a = eps["ias-audio-worker"]
    assert a["gpu"] == {"pools": ["ADA_24"], "count": 1, "minCudaVersion": "12.8"}
    assert a["timeout"] == 1_200_000 and a["workers"] == {"min": 0, "max": 1, "idleTimeout": 5}
    assert a["templateId"] == tpl["ias-audio-worker"]["id"]
    assert admin.endpoint_id("ias-audio-worker") == audio["endpoint_id"]
    assert admin.template_image("ias-audio-worker").endswith(":b")
    # redeploying the audio image patches only the audio template and endpoint
    n = len(http.calls)
    admin.deploy(image="ghcr.io/o/ias-audio-worker:c", registry_user="o", registry_password="t", **AUDIO)
    patched = [p for m, p, *_ in http.calls[n:] if m == "PATCH"]
    assert patched == [f"/templates/{tpl['ias-audio-worker']['id']}", f"/serverless/{audio['endpoint_id']}"]


@pytest.mark.parametrize("bad", [{"min_cuda": "12"}, {"min_cuda": "cuda12.8"}, {"disk_gb": 0},
                                 {"idle_timeout_s": 0}, {"timeout_ms": 100}, {"max_workers": 3}])
def test_invalid_audio_options_create_nothing(bad):
    http = FakeAdmin()
    with pytest.raises(RunPodAdminError):
        RunPodAdmin("k", http=http).deploy(image="x", registry_user=None, registry_password=None,
                                           **{**AUDIO, **bad})
    assert all(m == "GET" for m, *_ in http.calls)


class _Recorder:
    calls: list = []

    def __init__(self, *a, **k):
        pass

    def deploy(self, **kw):
        _Recorder.calls.append(kw)
        return {"endpoint_id": "e"}


def test_cli_deploy_passes_audio_options_and_keeps_render_defaults(monkeypatch, capsys):
    monkeypatch.setattr(runpod_admin, "RunPodAdmin", _Recorder)
    monkeypatch.setenv("IAS_REGISTRY_PASSWORD", "secret")
    _Recorder.calls = []
    assert cli.main(["runpod", "deploy", "--image", "i:1"]) == 0
    assert cli.main(["runpod", "deploy", "--image", "i:2", "--name", "ias-audio-worker", "--disk-gb", "40",
                     "--timeout-s", "1200", "--idle-timeout", "5", "--min-cuda", "12.8"]) == 0
    render, audio = _Recorder.calls
    assert {k: render[k] for k in ("name", "disk_gb", "idle_timeout_s", "timeout_ms", "min_cuda")} == {
        "name": "ias-gpu-worker", "disk_gb": 20, "idle_timeout_s": 5, "timeout_ms": 3_600_000, "min_cuda": None}
    assert {k: audio[k] for k in AUDIO} == AUDIO
    assert "secret" not in capsys.readouterr().out
    assert json.dumps(audio).count("secret") == 1  # only as the registry password argument
