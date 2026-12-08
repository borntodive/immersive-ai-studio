"""Render worker: a separate process (or thread) that consumes jobs from the store.

Run standalone with ``ias worker --store <db>``; the pipeline can also drain the
queue in-process (``worker_mode='inline'``) for local, single-machine runs.
"""
from __future__ import annotations

import logging
import os
import socket
import time
from pathlib import Path

from ..core.store import Store
from ..core.uss import SceneSpec
from ..render.base import backends

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, store: Store, name: str | None = None, render_backends: dict | None = None):
        self.store = store
        self.name = name or f"{socket.gethostname()}:{os.getpid()}"
        self.backends = render_backends or backends()

    def run_once(self) -> bool:
        job = self.store.claim_job(self.name, kinds=["render"])
        if not job:
            return False
        p = job["payload"]
        try:
            spec = SceneSpec.from_json(Path(p["uss_path"]).read_text())
            if p.get("fps"):
                spec = spec.model_copy(update={"fps": int(p["fps"])})
            be = self.backends[p.get("backend", "preview_raycast")]
            if not be.available():
                raise RuntimeError(f"backend {be.id} not available on worker {self.name}")
            res = be.render_frames(spec, projection=p["projection"], eyes=tuple(p["eyes"]), width=p["width"],
                                   height=p["height"], frames=p["frames"], out_dir=Path(p["out_dir"]),
                                   supersample=int(p.get("supersample", 1)), quality=p.get("quality"),
                                   textures=p.get("textures") or {})
            self.store.finish_job(job["id"], result=res)
        except Exception as exc:  # recorded, retried up to max_attempts
            log.exception("job %s failed", job["id"])
            self.store.finish_job(job["id"], error=f"{type(exc).__name__}: {exc}")
        return True

    def drain(self) -> int:
        n = 0
        while self.run_once():
            n += 1
        return n

    def serve(self, poll_s: float = 1.0, stop_after_idle_s: float | None = None) -> None:
        idle_since = time.time()
        while True:
            if self.run_once():
                idle_since = time.time()
                continue
            if stop_after_idle_s is not None and time.time() - idle_since > stop_after_idle_s:
                return
            time.sleep(poll_s)
