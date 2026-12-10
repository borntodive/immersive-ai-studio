"""`ias serve` contract tests: the real server as a subprocess over pipes.

Every line the server writes on stdout is validated against the published schema
(results against ``$defs/results/<method>`` of the request with the same id).
"""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import jsonschema
import pytest

from immersive_studio.serve.schema import PROTOCOL_VERSION, build_schema, schema_filename

from conftest import FOREST, ROOT

SCHEMA_FILE = ROOT / "schemas" / schema_filename()
FAST_RUN = {"brief": str(FOREST), "scale": 0.1, "fps": 2, "aa": 1, "deliveries": ["flat_2d"]}
SLOW_RUN = {"brief": str(FOREST), "scale": 0.5, "fps": 6, "aa": 1, "deliveries": ["flat_2d"]}
PAID_RUN = {**FAST_RUN, "quality": "draft", "gpu": "runpod"}
NOISE = ("NOISE-PRINT", "NOISE-FD1", "NOISE-CHILD", "NOISE-SHELL")


def _ias() -> list[str]:
    script = Path(sys.executable).with_name("ias")
    return [str(script)] if script.exists() else [sys.executable, "-m", "immersive_studio.cli"]


def _validator(ref: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator({"$defs": build_schema()["$defs"], "$ref": f"#/$defs/{ref}"})


class Serve:
    """Drive `ias serve` over pipes; keeps every raw stdout line for the final contract check."""

    def __init__(self, tmp: Path, extra_env: dict | None = None, pythonpath: Path | None = None):
        env = {k: v for k, v in os.environ.items() if k not in ("RUNPOD_API_KEY", "IAS_RUNPOD_ENDPOINT")}
        env.update(IAS_DISABLE_QWEN_TTS="1", **(extra_env or {}))
        if pythonpath:
            env["PYTHONPATH"] = os.pathsep.join([str(pythonpath), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
        self.workdir = tmp / "studio"
        self.stderr_path = tmp / "serve.stderr"
        self._stderr = open(self.stderr_path, "wb")
        self.proc = subprocess.Popen([*_ias(), "serve", "--workdir", str(self.workdir)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=self._stderr, env=env, cwd=tmp)
        self.raw: list[bytes] = []
        self.sent: dict[int, str] = {}
        self.inbox: queue.Queue = queue.Queue()
        self.events: list[dict] = []
        self._next = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.raw.append(line)
            try:
                self.inbox.put(json.loads(line))
            except json.JSONDecodeError:
                self.inbox.put({"_corrupt": line})
        self.inbox.put(None)

    def send_raw(self, data: bytes):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _pump(self, timeout: float):
        msg = self.inbox.get(timeout=timeout)
        assert msg is not None, f"server closed stdout; stderr:\n{self.stderr()}"
        assert "_corrupt" not in msg, f"non-JSON line on the data channel: {msg['_corrupt']!r}"
        if "event" in msg:
            self.events.append(msg)
        return msg

    def call(self, method: str, params: dict | None = None, timeout: float = 120, valid: bool = True) -> dict:
        """Send a request (schema-checked unless deliberately invalid) and wait for its response."""
        self._next += 1
        rid = self._next
        req = {"id": rid, "method": method, "params": params or {}}
        if valid:
            _validator("request").validate(req)
        self.sent[rid] = method
        self.send_raw((json.dumps(req) + "\n").encode())
        return self.response(rid, timeout)

    def response(self, rid, timeout: float = 120) -> dict:
        end = time.monotonic() + timeout
        while True:
            msg = self._pump(max(0.1, end - time.monotonic()))
            if "id" in msg and msg["id"] == rid:
                return msg

    def wait_event(self, pred, timeout: float = 300) -> dict:
        for ev in self.events:
            if pred(ev):
                return ev
        end = time.monotonic() + timeout
        while True:
            msg = self._pump(max(0.1, end - time.monotonic()))
            if "event" in msg and pred(msg):
                return msg

    def stderr(self) -> str:
        if not self._stderr.closed:
            self._stderr.flush()
        return self.stderr_path.read_text(errors="replace")

    def close(self, timeout: float = 60) -> int:
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()  # EOF: clean shutdown
        rc = self.proc.wait(timeout)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:  # drain the reader
            try:
                if self._pump(0.5) is None:
                    break
            except (queue.Empty, AssertionError):
                break
        self._stderr.close()
        self.check_contract()
        return rc

    def check_contract(self):
        """Every stdout line is a protocol message; results match the schema of their method."""
        message, results = _validator("message"), {m: _validator(f"results/{m}") for m in set(self.sent.values())}
        for line in self.raw:
            assert line.endswith(b"\n")
            msg = json.loads(line)
            message.validate(msg)
            if "result" in msg and msg["id"] in self.sent:
                results[self.sent[msg["id"]]].validate(msg["result"])


@pytest.fixture
def serve(tmp_path):
    servers = []

    def make(**kw) -> Serve:
        s = Serve(_mk(tmp_path, len(servers)), **kw)
        servers.append(s)
        return s
    yield make
    for s in servers:
        if s.proc.poll() is None:
            s.proc.kill()
            s.proc.wait(10)


def _mk(tmp: Path, i: int) -> Path:
    d = tmp / f"s{i}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _noise_plugin(tmp: Path) -> Path:
    """A throwaway plugin (entry point via a .dist-info) that writes to stdout in every way on import."""
    root = tmp / "noise_site"
    dist = root / "ias_noise_plugin-0.0.1.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: ias-noise-plugin\nVersion: 0.0.1\n")
    (dist / "entry_points.txt").write_text("[immersive_studio.plugins]\nnoise = ias_noise_plugin:plugin\n")
    (root / "ias_noise_plugin.py").write_text(textwrap.dedent("""
        import os, subprocess, sys
        print("NOISE-PRINT from a plugin import", flush=True)
        os.write(1, b"NOISE-FD1 raw write on fd 1\\n")
        subprocess.run([sys.executable, "-c", "print('NOISE-CHILD from a child process')"])
        subprocess.run("echo NOISE-SHELL", shell=True)
        from immersive_studio.core.plugins import BasePlugin
        class Noise(BasePlugin):
            id = "noise"
            version = "0.0.1"
            description = "writes to stdout on import (test only)"
        plugin = Noise()
    """))
    return root


def _jobs(workdir: Path, run_id: str) -> list[tuple]:
    with sqlite3.connect(workdir / "studio.db") as db:
        return db.execute("SELECT id, status FROM jobs WHERE run_id=?", (run_id,)).fetchall()


def _group_gone(pid: int, timeout: float = 15) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.2)
    return False


# --------------------------------------------------------------------------- contract
def test_schema_file_is_up_to_date():
    assert SCHEMA_FILE.name == f"serve-{PROTOCOL_VERSION}.schema.json"
    checked_in = json.loads(SCHEMA_FILE.read_text())
    assert checked_in == build_schema(), "run: ias serve --write-schema schemas/" + SCHEMA_FILE.name
    jsonschema.Draft202012Validator.check_schema(checked_in)


def test_hello_errors_and_clean_eof(serve):
    s = serve(extra_env={"IAS_TEST_API_KEY": "sk-test-not-a-real-secret-123"})
    ready = s.wait_event(lambda e: e["event"] == "server.ready", timeout=60)
    assert ready["data"]["protocol"] == PROTOCOL_VERSION
    hello = s.call("hello")["result"]
    assert hello["protocol"] == PROTOCOL_VERSION and "run.start" in hello["methods"]

    s.send_raw(b"{this is not json\n")
    assert s.response(None)["error"]["code"] == "parse_error"
    s.send_raw(b'{"method": "hello"}\n')
    assert s.response(None)["error"]["code"] == "invalid_request"
    assert s.call("no.such.method", valid=False)["error"]["code"] == "method_not_found"
    err = s.call("run.status", {}, valid=False)["error"]
    assert err["code"] == "invalid_params" and "run_id" in err["message"]
    assert s.call("run.status", {"run_id": "nope"})["error"]["code"] == "run_not_found"
    leak = s.call("run.status", {"run_id": "sk-test-not-a-real-secret-123"})["error"]
    assert leak["code"] == "run_not_found" and "sk-test" not in leak["message"] and "***" in leak["message"]

    plugins = {p["id"]: p for p in s.call("plugins.list")["result"]["plugins"]}
    assert "generic.forest_clearing" in plugins["generic"]["templates"]
    assert s.call("hello")["result"]["protocol"] == PROTOCOL_VERSION  # still alive after the errors
    assert s.close() == 0


def test_brief_validation_is_positioned(serve):
    s = serve()
    r = s.call("brief.validate", {"brief_text": "id: x\nscenes: [\n  - id: a\n"})["result"]
    assert not r["valid"]
    (i,) = r["issues"]
    assert i["code"] == "yaml.syntax" and i["line"] >= 3 and i["column"] >= 1

    good = FOREST.read_text()
    r = s.call("brief.validate", {"brief": str(FOREST)})["result"]
    assert r["valid"], r["issues"]
    assert r["production_id"] == "enchanted-forest"

    # pydantic error inside a list item: indexed path + position of that item
    bad = good.replace("    continuity_id: char-lumo\n", "")
    r = s.call("brief.validate", {"brief_text": bad})["result"]
    issue = next(i for i in r["issues"] if i["path"] == "/characters/0/continuity_id")
    assert issue["code"] == "brief.missing" and issue["line"] == 21  # the item (key is missing)

    bad = good.replace("deliveries: [flat_2d, vr180, interactive]", "deliveries: [flat_2d, imax]")
    r = s.call("brief.validate", {"brief_text": bad})["result"]
    issue = next(i for i in r["issues"] if i["path"] == "/deliveries/1")
    assert issue["code"] == "brief.enum" and issue["line"] == 12 and issue["column"] == 23

    # loader reference error (BriefError) mapped back to the scene field
    bad = good.replace("    environment: env-forest\n    characters: [lumo]\n    props: [fireflies]\n    duration_s: 7",
                       "    environment: env-nowhere\n    characters: [lumo]\n    props: [fireflies]\n    duration_s: 7")
    r = s.call("brief.validate", {"brief_text": bad})["result"]
    (issue,) = [i for i in r["issues"] if i["severity"] == "error"]
    assert issue["path"] == "/scenes/0/environment" and issue["code"] == "brief.reference"
    assert issue["line"] == 36

    # cheap pipeline gate: template resolution
    bad = good.replace("template: generic.forest_clearing", "template: generic.no_such_template")
    r = s.call("brief.validate", {"brief_text": bad})["result"]
    issue = next(i for i in r["issues"] if i["code"] == "plugin.template")
    assert issue["path"] == "/environments/0/template" and issue["line"] == 18

    # estimate refuses an invalid brief with the same positioned issues
    err = s.call("estimate", {"brief_text": "id: x\n"})["error"]
    assert err["code"] == "brief_invalid" and err["data"]["issues"][0]["path"] in ("/type", "/scenes")
    assert s.close() == 0


def test_preview_run_progress_outputs_and_protected_channel(serve, tmp_path):
    s = serve(pythonpath=_noise_plugin(tmp_path))
    assert "noise" in [p["id"] for p in s.call("plugins.list")["result"]["plugins"]]  # noise in-process
    est = s.call("estimate", FAST_RUN)["result"]
    assert est["paid"] is False and est["total_eur"] == 0.0

    start = s.call("run.start", FAST_RUN)["result"]
    rid = start["run_id"]
    assert start["paid"] is False and start["estimate"] is None
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed", fin
    res = fin["result"]
    assert set(res) >= {"run_id", "passed", "exports", "costs", "report"} and res["run_id"] == rid
    assert res["costs"]["run_total_eur"] == 0.0

    stages = [e["data"] for e in s.events if e["event"] == "run.stage" and e["data"]["run_id"] == rid]
    names = {st["stage"] for st in stages}
    assert {"mix", "music"} <= names and any(n.startswith("tts:") for n in names)
    jobs = [e["data"] for e in s.events if e["event"] == "run.job" and e["data"]["run_id"] == rid]
    last = {}
    for j in jobs:
        last[j["job_id"]] = j
    assert last and all(j["status"] == "done" and j["frames_done"] == j["frames_total"] > 0 for j in last.values())
    finished_at = next(k for k, e in enumerate(s.events) if e["event"] == "run.finished")
    assert all(e["event"] != "run.stage" for e in s.events[finished_at:])  # progress precedes the outcome

    status = s.call("run.status", {"run_id": rid})["result"]
    assert status["state"] == "passed" and not status["active"] and status["store_status"] == "done"
    out = s.call("run.outputs", {"run_id": rid})["result"]
    assert Path(out["exports"]["flat_2d"]).is_file() and Path(out["report"]).is_file()
    assert Path(out["manifest"]).is_file()
    spend = s.call("spend.month", {})["result"]
    assert spend["runpod_status"] == "no_key" and spend["runpod_usd"] is None

    assert s.close() == 0
    err = s.stderr()
    for marker in NOISE:
        assert marker in err, f"{marker} never reached stderr: the noise test would be vacuous"
    assert err.count("NOISE-CHILD") >= 2  # server process and run child both imported the plugin
    assert not any(b"NOISE" in line for line in s.raw)


def test_paid_run_requires_fresh_approval(serve):
    s = serve()
    err = s.call("run.start", PAID_RUN)["error"]
    assert err["code"] == "approval_required" and err["data"]["backend"] == "runpod"
    assert not (s.workdir / "runs").exists()  # refused before estimating, rendering or calling anything

    err = s.call("run.start", {**PAID_RUN, "approval": {"approved_total_eur": 0.0}})["error"]
    assert err["code"] == "approval_exceeded"
    fresh = err["data"]["estimate"]["total_eur"]
    assert fresh > 0 and err["data"]["estimate"]["paid"] is True

    # approved at the fresh estimate: accepted; without RunPod credentials the backend is
    # unavailable, so the pipeline blocks before any job is submitted (nothing is spent)
    start = s.call("run.start", {**PAID_RUN, "approval": {"approved_total_eur": fresh}})["result"]
    assert start["paid"] is True and start["estimate"]["total_eur"] == fresh
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == start["run_id"])["data"]
    assert fin["outcome"] == "blocked" and "not available" in fin["message"]
    with sqlite3.connect(s.workdir / "studio.db") as db:
        spent = db.execute("SELECT COALESCE(SUM(actual),0) FROM costs").fetchone()[0]
    assert spent == 0
    assert s.close() == 0


def test_cancel_stops_the_run_and_rerun_passes(serve):
    s = serve()
    start = s.call("run.start", SLOW_RUN)["result"]
    rid, pid = start["run_id"], start["pid"]
    s.wait_event(lambda e: e["event"] == "run.job" and e["data"]["status"] == "running", timeout=300)
    assert s.call("run.start", SLOW_RUN)["error"]["code"] == "run_active"
    c = s.call("run.cancel", {"run_id": rid})["result"]
    assert c["cancelled"] is True
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "cancelled"
    assert _group_gone(pid), "run process group still alive after cancel"
    assert not [j for j in _jobs(s.workdir, rid) if j[1] in ("running", "queued")]
    status = s.call("run.status", {"run_id": rid})["result"]
    assert status["state"] == "cancelled"
    assert not [st for st in status["stages"] if st["status"] == "running"]  # 1.2.0: none left "running"
    assert fin["remote"] is None  # free run: nothing remote
    assert [r["state"] for r in s.call("runs.list", {})["result"]["runs"] if r["run_id"] == rid] == ["cancelled"]
    assert s.call("run.cancel", {"run_id": rid})["result"]["cancelled"] is False

    s.events.clear()
    again = s.call("run.start", SLOW_RUN)["result"]
    assert again["run_id"] == rid  # deterministic run id: same config, same run
    fin = s.wait_event(lambda e: e["event"] == "run.finished" and e["data"]["run_id"] == rid)["data"]
    assert fin["outcome"] == "passed", fin
    cached = [e["data"]["stage"] for e in s.events if e["event"] == "run.stage" and e["data"]["status"] == "cached"]
    assert any(st.startswith("tts:") for st in cached)  # voices made before the cancel are reused
    assert s.close() == 0


def test_eof_cancels_active_runs(serve):
    s = serve()
    start = s.call("run.start", SLOW_RUN)["result"]
    s.proc.stdin.close()
    fin = s.wait_event(lambda e: e["event"] == "run.finished", timeout=120)["data"]
    assert fin["outcome"] == "cancelled"
    assert s.close() == 0
    assert _group_gone(start["pid"])


def test_child_cannot_read_protocol_stdin(tmp_path):
    """fd 0 of the server is /dev/null for everyone but the protocol reader."""
    probe = tmp_path / "probe.py"
    probe.write_text(textwrap.dedent("""
        import subprocess, sys
        from immersive_studio.serve.channel import Channel
        ch = Channel.protect_stdio()
        got = subprocess.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
                             capture_output=True, text=True).stdout.strip()
        print("child saw", got)
        ch.send({"event": "probe", "data": {"child_stdin": got, "line": ch.read_line().decode()}})
    """))
    out = subprocess.run([sys.executable, str(probe)], input=b'{"id":1}\n', capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr
    (line,) = out.stdout.splitlines()
    data = json.loads(line)["data"]
    assert data["child_stdin"] == "''" and data["line"] == '{"id":1}\n'
    assert b"child saw" in out.stderr


def test_shutdown_method(serve):
    s = serve()
    assert s.call("shutdown")["result"] == {"ok": True}
    assert s.proc.wait(30) == 0
    s.close()
