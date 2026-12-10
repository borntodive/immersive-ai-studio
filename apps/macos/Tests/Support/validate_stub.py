#!/usr/bin/env python3
"""Checks every line the stub engine writes against the bridge schema (serve-1.3.0).

Usage:  validate_stub.py SCHEMA_JSON STUB_ENGINE

Run it with the engine's interpreter (it needs `jsonschema`, a dependency of the engine). It drives
`stub_engine.py` through every scripted scenario, pairs each reply with the method of its request
(by id) and validates:
  * a result against `$defs/results/<method>`,
  * an error against `$defs/error_response`,
  * an event against `$defs/event` (which dispatches on the event name),
  * every line against `$defs/message`.
The schema cannot see inside `error.data`, so the facts of the real engine that the app relies on are
checked explicitly: the `not_configured` and `brief_not_approved` data, the refusal order and the
`runpod.status` "missing VAR, VAR" text.

Prints one JSON object: {"lines", "results", "errors", "events", "failures"}; exits 1 on any failure.
Never touches the network: the stub has no RunPod client. Keys are obviously fake.
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time

import jsonschema

FAKE_KEY = "sk-FAKE-SCHEMA-CHECK-0000000000"
KEYED = {"RUNPOD_API_KEY": FAKE_KEY, "IAS_RUNPOD_ENDPOINT": "fake-render-ep",
         "IAS_RUNPOD_AUDIO_ENDPOINT": "fake-audio-ep"}
BRIEF = "id: schema-check\ntitle: Schema check\n"
CINEMATIC_DRAFT = BRIEF + "approval: draft\n"
CINEMATIC_APPROVED = BRIEF + "approval: approved\n"


class Checker:
    def __init__(self, schema_path: str):
        with open(schema_path, encoding="utf-8") as f:
            self.schema = json.load(f)
        defs = self.schema["$defs"]
        self.defs = defs

        def validator(ref: str):
            return jsonschema.Draft202012Validator({"$ref": ref, "$defs": defs})

        self.message = validator("#/$defs/message")
        self.error = validator("#/$defs/error_response")
        self.event = validator("#/$defs/event")
        self.results = {m: validator(f"#/$defs/results/{m}") for m in defs["results"]}
        self.failures = []
        self.lines = 0
        self.seen_results, self.seen_errors, self.seen_events = set(), set(), set()

    def fail(self, where: str, text: str) -> None:
        self.failures.append(f"{where}: {text}")

    def check(self, where: str, method_of: dict, obj: dict) -> None:
        self.lines += 1
        for e in self.message.iter_errors(obj):
            self.fail(where, f"not a protocol message: {e.message}")
        if "event" in obj:
            self.seen_events.add(obj["event"])
            for e in self.event.iter_errors(obj):
                self.fail(where, f"event {obj['event']}: {e.json_path}: {e.message}")
            return
        method = method_of.get(obj.get("id"))
        if "error" in obj:
            self.seen_errors.add(f"{method}:{obj['error'].get('code')}")
            for e in self.error.iter_errors(obj):
                self.fail(where, f"error of {method}: {e.json_path}: {e.message}")
            return
        if method is None:
            self.fail(where, f"reply to an unknown id {obj.get('id')!r}")
            return
        self.seen_results.add(method)
        v = self.results.get(method)
        if v is None:
            self.fail(where, f"no schema for the result of {method}")
            return
        for e in v.iter_errors(obj["result"]):
            self.fail(where, f"result of {method}: {e.json_path}: {e.message}")


class Stub:
    """One stub process: sends requests, collects (and validates) every line it writes."""

    def __init__(self, checker: Checker, stub: str, name: str, env: dict):
        self.checker, self.name = checker, name
        self.workdir = tempfile.mkdtemp(prefix="ias-stub-schema-")
        full_env = {k: v for k, v in os.environ.items()
                    if k != "RUNPOD_API_KEY" and not k.startswith("IAS_RUNPOD_") and not k.startswith("IAS_STUB_")}
        full_env.update({"IAS_STUB_STEP_S": "0.02"})
        full_env.update(env)
        self.proc = subprocess.Popen([sys.executable, stub, "serve", "--workdir", self.workdir],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=full_env)
        self.method_of, self.next_id = {}, 1
        self.replies, self.events = {}, queue.Queue()
        self.cond = threading.Condition()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                self.checker.fail(self.name, f"not JSON: {line[:120]}")
                continue
            with self.cond:
                self.checker.check(self.name, self.method_of, obj)
                if "event" in obj:
                    self.events.put(obj)
                else:
                    self.replies[obj.get("id")] = obj
                    self.cond.notify_all()

    def call(self, method: str, params=None) -> dict:
        with self.cond:
            rid = self.next_id
            self.next_id += 1
            self.method_of[rid] = method
        req = {"id": rid, "method": method}
        if params is not None:
            req["params"] = params
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        with self.cond:
            if not self.cond.wait_for(lambda: rid in self.replies, timeout=20):
                raise RuntimeError(f"{self.name}: no reply to {method}")
            return self.replies[rid]

    def wait_finished(self, run_id: str, timeout: float = 20) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                ev = self.events.get(timeout=max(0.01, deadline - time.time()))
            except queue.Empty:
                break
            if ev["event"] == "run.finished" and ev["data"].get("run_id") == run_id:
                return ev
        raise RuntimeError(f"{self.name}: no run.finished for {run_id}")

    def close(self) -> None:
        self.call("shutdown")
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        self.reader.join(timeout=5)
        if self.proc.returncode != 0:
            self.checker.fail(self.name, f"exit status {self.proc.returncode}")


def paid_options(quality="draft", audio="runpod", gpu="runpod", text=BRIEF) -> dict:
    return {"brief_text": text, "quality": quality, "gpu": gpu, "audio": audio, "deliveries": ["flat_2d"],
            "monthly_cap": 100.0}


def expect_error(c: Checker, where: str, reply: dict, code: str) -> dict:
    err = reply.get("error")
    if not err or err.get("code") != code:
        c.fail(where, f"expected error {code}, got {json.dumps(reply)[:200]}")
        return {}
    return err


def common(s: Stub) -> None:
    """Every read-only method, once per process."""
    s.call("hello")
    s.call("plugins.list")
    s.call("brief.validate", {"brief_text": BRIEF})
    s.call("spend.month", {"monthly_cap": 80.0})
    s.call("spend.month")
    s.call("runs.list", {"limit": 5})
    s.call("run.status", {"run_id": "nope"})
    s.call("run.cancel", {"run_id": "nope"})
    s.call("run.outputs", {"run_id": "nope"})
    s.call("no.such.method")


def scenario_paid(c: Checker, stub: str, scen: str) -> None:
    s = Stub(c, stub, scen, {**KEYED, "IAS_STUB_SCENARIO": scen})
    common(s)
    s.call("runpod.status", {})
    est = s.call("estimate", paid_options())["result"]
    expect_error(c, scen, s.call("run.start", paid_options()), "not_configured" if scen == "not_configured"
                 else "approval_required")
    start = s.call("run.start", {**paid_options(), "approval": {"approved_total_eur": est["total_eur"]}})
    expected = {"not_configured": "not_configured", "over_budget": "over_budget", "over_caps": "over_budget",
                "billing_unavailable": "billing_unavailable", "approval_exceeded": "approval_exceeded"}.get(scen)
    if expected:
        expect_error(c, scen, start, expected)
    elif "result" in start:
        run_id = start["result"]["run_id"]
        s.call("run.status", {"run_id": run_id})
        s.call("runs.list", {})
        if scen == "cancel":
            s.call("run.cancel", {"run_id": run_id})
            fin = s.wait_finished(run_id)
            remote = fin["data"].get("remote")
            if not remote or not remote.get("cancelled"):
                c.fail(scen, "a cancelled paid run carries no remote outcome")
        else:
            s.wait_finished(run_id)
        s.call("run.status", {"run_id": run_id})
        s.call("run.cancel", {"run_id": run_id})  # already over
        s.call("run.outputs", {"run_id": run_id})
        s.call("run.archive", {"run_id": run_id})
    else:
        c.fail(scen, f"paid start refused: {json.dumps(start)[:200]}")
    s.close()


def scenario_refusals(c: Checker, stub: str) -> None:
    """Facts of the real engine the app depends on (serve/server.py, serve/runpod_status.py)."""
    # No key: runpod.status says which variables are missing; not_configured lists them per component.
    s = Stub(c, stub, "no_key", {"IAS_RUNPOD_ENDPOINT": "fake-render-ep"})
    st = s.call("runpod.status", {})["result"]
    if st["render"]["health"]["error"] != "missing RUNPOD_API_KEY":
        c.fail("no_key", f"render health.error {st['render']['health']['error']!r}")
    if st["audio"]["health"]["error"] != "missing RUNPOD_API_KEY, IAS_RUNPOD_AUDIO_ENDPOINT":
        c.fail("no_key", f"audio health.error {st['audio']['health']['error']!r}")
    # not_configured wins over brief_not_approved and approval_required (cinematic, draft, no approval).
    err = expect_error(c, "no_key", s.call("run.start", paid_options("cinematic", text=CINEMATIC_DRAFT)),
                       "not_configured")
    want = {"components": ["music", "render", "voice"],
            "missing": {"render": ["RUNPOD_API_KEY"], "voice": ["RUNPOD_API_KEY", "IAS_RUNPOD_AUDIO_ENDPOINT"],
                        "music": ["RUNPOD_API_KEY", "IAS_RUNPOD_AUDIO_ENDPOINT"]}}
    if err and err.get("data") != want:
        c.fail("no_key", f"not_configured data {err.get('data')!r}")
    if err and FAKE_KEY in json.dumps(err):
        c.fail("no_key", "a key value in an error")
    # A free run is never refused early.
    free = s.call("run.start", {"brief_text": BRIEF, "quality": "preview", "gpu": "local", "audio": "local"})
    if "result" in free:
        s.wait_finished(free["result"]["run_id"])
    else:
        c.fail("no_key", f"free run refused: {json.dumps(free)[:200]}")
    s.close()

    # Configured: brief_not_approved before approval_required; its data is {quality, approval}.
    s = Stub(c, stub, "cinematic", KEYED)
    err = expect_error(c, "cinematic", s.call("run.start", paid_options("cinematic", text=CINEMATIC_DRAFT)),
                       "brief_not_approved")
    if err and err.get("data") != {"quality": "cinematic", "approval": "draft"}:
        c.fail("cinematic", f"brief_not_approved data {err.get('data')!r}")
    err = expect_error(c, "cinematic", s.call("run.start", paid_options("cinematic", text=BRIEF)),
                       "brief_not_approved")
    # Approved: on to the approval check.
    expect_error(c, "cinematic", s.call("run.start", paid_options("cinematic", text=CINEMATIC_APPROVED)),
                 "approval_required")
    # approval_exceeded comes before the budget checks.
    s.call("estimate", paid_options())
    expect_error(c, "cinematic", s.call("run.start", {**paid_options(), "approval": {"approved_total_eur": 0.0}}),
                 "approval_exceeded")
    s.close()


def scenario_protocol_12(c: Checker, stub: str) -> None:
    s = Stub(c, stub, "protocol_1.2.0", {**KEYED, "IAS_STUB_PROTOCOL": "1.2.0"})
    common(s)
    s.call("runpod.status", {})  # method_not_found on 1.2.0
    free = s.call("run.start", {"brief_text": BRIEF, "quality": "preview"})
    if "result" in free:
        s.wait_finished(free["result"]["run_id"])
    s.close()


def scenario_shutdown_settles(c: Checker, stub: str) -> None:
    """EOF during a paid run: the stub waits for its run.finished (slow settle) and exits with 0."""
    s = Stub(c, stub, "settle", {**KEYED, "IAS_STUB_SCENARIO": "cancel", "IAS_STUB_SETTLE_S": "0.5"})
    est = s.call("estimate", paid_options())["result"]
    start = s.call("run.start", {**paid_options(), "approval": {"approved_total_eur": est["total_eur"]}})
    run_id = start["result"]["run_id"]
    s.proc.stdin.close()  # EOF, no shutdown request
    s.proc.wait(timeout=30)
    s.reader.join(timeout=5)
    s.wait_finished(run_id, timeout=1)
    if s.proc.returncode != 0:
        c.fail("settle", f"exit status {s.proc.returncode}")


def main() -> int:
    schema_path, stub = sys.argv[1], sys.argv[2]
    c = Checker(schema_path)
    try:
        for scen in ["paid_ok", "not_configured", "over_budget", "billing_unavailable", "approval_exceeded",
                     "over_caps", "billing_error", "cancel"]:
            scenario_paid(c, stub, scen)
        scenario_refusals(c, stub)
        scenario_protocol_12(c, stub)
        scenario_shutdown_settles(c, stub)
    except Exception as exc:  # a hang or a missing reply is a failure too
        c.fail("driver", f"{type(exc).__name__}: {exc}")
    print(json.dumps({"lines": c.lines, "results": sorted(c.seen_results), "errors": sorted(c.seen_errors),
                      "events": sorted(c.seen_events), "failures": c.failures}))
    return 1 if c.failures else 0


if __name__ == "__main__":
    sys.exit(main())
