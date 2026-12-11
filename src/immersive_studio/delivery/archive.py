"""Versioned archive of a run's deliverables.

``run_id`` is deterministic (re-running resumes instead of re-paying), so a run directory is
rewritten in place. Every export is therefore also copied into a new, timestamped version folder
``<dest_root>/<run_id>/<YYYYMMDD-HHMMSS>[-N]/`` that is never overwritten.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

EXTRA_FILES = ("manifest.json", "quality_report.md", "CREDITS.txt")


def _claim_version_dir(parent: Path, stamp: str) -> Path:
    """Create a fresh version dir; mkdir(exist_ok=False) makes the claim race-free."""
    parent.mkdir(parents=True, exist_ok=True)
    n = 0
    while True:
        d = parent / (stamp if n == 0 else f"{stamp}-{n}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            n += 1


def _export_source(run_dir: Path, fmt: str, exp) -> Path:
    """Locate an export: the recorded path may be relative to the cwd of the run that wrote it, so
    the file under this run dir (``deliveries/<format>/<name>``) is preferred when it exists."""
    recorded = Path(exp["path"] if isinstance(exp, dict) else exp)
    for cand in (run_dir / "deliveries" / fmt / recorded.name, recorded):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"export {fmt!r} not found ({recorded})")


def archive_exports(run_dir: str | Path, dest_root: str | Path, now: datetime | None = None) -> Path:
    """Copy the run's exports (per format), ``manifest.json`` and ``quality_report.md`` into a new
    version folder and return it. Exports come from ``manifest.json`` (``exports.<format>.path``);
    an export that is a package manifest (``manifest.json``) is copied with its whole folder."""
    run_dir = Path(run_dir)
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"{manifest_path} not found: archive a completed run")
    manifest = json.loads(manifest_path.read_text())
    run_id = manifest.get("run_id") or run_dir.name
    sources = {fmt: _export_source(run_dir, fmt, exp) for fmt, exp in sorted((manifest.get("exports") or {}).items())}
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = _claim_version_dir(Path(dest_root) / run_id, stamp)
    try:
        for fmt, src in sources.items():
            target = dest / fmt  # per-format folder: package manifests would collide with the run manifest
            if src.name == "manifest.json":
                shutil.copytree(src.parent, target)
            else:
                target.mkdir()
                shutil.copy2(src, target / src.name)
        for name in EXTRA_FILES:
            if (run_dir / name).is_file():
                shutil.copy2(run_dir / name, dest / name)
    except BaseException:  # failure or interruption (cancel): never leave a half-copied version behind
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest
