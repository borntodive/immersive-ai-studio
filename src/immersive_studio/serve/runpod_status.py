"""``runpod.status``: configuration, health, image and freshness of the render and audio endpoints.

Only free reads: ``GET /health`` of each configured endpoint (runs no job) and, through the admin
client, the endpoint and template lists to find the image the endpoint runs. Every HTTP call has a
short timeout and nothing here raises: a failure ends up in ``health.error`` (secrets masked).

``fresh`` follows ``.github/workflows/gpu-render.yml``: the image tag must be a commit that contains
the last commit touching the worker code (``.github/worker-code-paths.txt`` for render,
``.github/audio-worker-code-paths.txt`` for audio). It is computed only when the engine runs from a
git checkout of its own sources and the tag is a commit; otherwise it is ``null`` with
``fresh_detail`` saying why. It is never ``true`` by default.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from ..cloud.runpod_jobs import API, Http
from .redaction import redact, secrets
from .remote import short_http

KEY_VAR = "RUNPOD_API_KEY"
ENDPOINTS = {"render": ("IAS_RUNPOD_ENDPOINT", "worker-code-paths.txt"),
             "audio": ("IAS_RUNPOD_AUDIO_ENDPOINT", "audio-worker-code-paths.txt")}
GIT_TIMEOUT_S = 5.0
_COMMIT = re.compile(r"^[0-9a-f]{7,40}$")
Git = Callable[..., subprocess.CompletedProcess]


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=GIT_TIMEOUT_S)


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _mask(text: str, key: str) -> str:
    return redact(text, [key, *secrets()] if key else secrets())


def engine_checkout(git: Git = _git) -> Path | None:
    """Root of the git checkout the engine runs from, or None (installed package, no git, other repo)."""
    pkg = Path(__file__).resolve().parents[1]  # .../src/immersive_studio
    try:
        r = git("rev-parse", "--show-toplevel", cwd=pkg)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    root = Path(r.stdout.strip()).resolve()
    return root if (root / "src" / "immersive_studio").resolve() == pkg else None


def freshness(image: str | None, paths_file: str, root: Path | None, git: Git = _git) -> tuple[bool | None, str]:
    """``(fresh, detail)`` of ``image`` against the worker code listed in ``.github/<paths_file>``."""
    if not image:
        return None, "image unknown: freshness not computed"
    last = image.rsplit("/", 1)[-1]
    tag = last.rsplit(":", 1)[1] if ":" in last else ""
    if not _COMMIT.match(tag):
        return None, f"image tag {tag or '(none)'!r} is not a commit: freshness not computed"
    if root is None:
        return None, "engine not running from a git checkout of its sources: freshness not computed"
    listing = root / ".github" / paths_file
    try:
        paths = [ln.strip() for ln in listing.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    except OSError:
        return None, f".github/{paths_file} not found: freshness not computed"
    try:
        need = git("log", "-1", "--format=%H", "--", *paths, cwd=root)
        if need.returncode != 0 or not need.stdout.strip():
            return None, "last commit of the worker code not found in the checkout: freshness not computed"
        need_sha = need.stdout.strip()
        r = git("merge-base", "--is-ancestor", need_sha, tag, cwd=root)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"git failed ({type(exc).__name__}): freshness not computed"
    if r.returncode == 0:
        return True, f"image commit {tag} contains the last worker code commit {need_sha[:12]}"
    if r.returncode == 1:
        return False, (f"image commit {tag} predates the last worker code commit {need_sha[:12]}: "
                       f"rebuild and deploy the worker image before a paid job")
    return None, f"image commit {tag} is not in the local history (git fetch?): freshness not computed"


def _health(http: Http, endpoint: str, key: str) -> dict[str, Any]:
    try:
        r = http("GET", f"{API}/{endpoint}/health",
                 {"authorization": f"Bearer {key}", "content-type": "application/json"}, None)
        if not isinstance(r, dict):
            raise ValueError(f"unexpected /health response type {type(r).__name__}")
        w, j = r.get("workers") or {}, r.get("jobs") or {}
        return {"status": "ok",
                "workers": {"idle": _int(w.get("idle")), "running": _int(w.get("running")),
                            "throttled": _int(w.get("throttled"))},
                "jobs": {"in_queue": _int(j.get("inQueue")), "in_progress": _int(j.get("inProgress"))},
                "error": None}
    except Exception as exc:
        return {"status": "error", "workers": None, "jobs": None,
                "error": _mask(f"{type(exc).__name__}: {exc}", key)}


def _cached(http: Http) -> Http:
    """Same GET within one status call answered once (the admin lists serve both endpoints)."""
    memo: dict[str, Any] = {}

    def call(method: str, url: str, headers: dict, body: bytes | None):
        if method != "GET":
            raise RuntimeError(f"runpod.status makes read-only calls, refused {method}")
        if url not in memo:
            try:
                memo[url] = ("ok", http(method, url, headers, body))
            except Exception as exc:
                memo[url] = ("err", exc)
        kind, val = memo[url]
        if kind == "err":
            raise val
        return val
    return call


def runpod_status(env: dict[str, str] | None = None, http: Http | None = None, git: Git = _git,
                  root: Path | None | bool = True) -> dict[str, Any]:
    """The ``runpod.status`` result. ``http`` is the (injectable) transport for every RunPod call;
    ``root`` the engine checkout (``True``: detect it). Never raises."""
    env = os.environ if env is None else env
    key = env.get(KEY_VAR, "")
    http = _cached(http or short_http())
    if root is True:
        root = engine_checkout(git)
    out: dict[str, Any] = {"key": bool(key)}
    admin = None
    admin_error = None
    if key:
        try:
            from ..cloud.runpod_admin import RunPodAdmin
            admin = RunPodAdmin(api_key=key, http=http)
        except Exception as exc:
            admin_error = _mask(f"{type(exc).__name__}: {exc}", key)
    for name, (var, paths_file) in ENDPOINTS.items():
        endpoint = env.get(var) or None
        e: dict[str, Any] = {"configured": bool(key and endpoint), "endpoint": endpoint, "image": None,
                             "fresh": None, "fresh_detail": None}
        if not e["configured"]:
            missing = [v for v, ok in ((KEY_VAR, key), (var, endpoint)) if not ok]
            e["health"] = {"status": "not_configured", "workers": None, "jobs": None,
                           "error": f"missing {', '.join(missing)}"}
            e["fresh_detail"] = "not configured: freshness not computed"
            out[name] = e
            continue
        e["health"] = _health(http, endpoint, key)
        detail = None
        try:
            if admin is None:
                raise RuntimeError(admin_error or "admin client unavailable")
            e["image"] = admin.endpoint_image(endpoint) or None
        except Exception as exc:
            detail = _mask(f"image unknown ({type(exc).__name__}: {exc}): freshness not computed", key)
        try:
            fresh, fd = freshness(e["image"], paths_file, root if isinstance(root, Path) else None, git)
        except Exception as exc:  # never raise, never green by default
            fresh, fd = None, f"freshness failed ({type(exc).__name__}): not computed"
        e["fresh"], e["fresh_detail"] = fresh, detail or _mask(fd, key)
        out[name] = e
    return out
