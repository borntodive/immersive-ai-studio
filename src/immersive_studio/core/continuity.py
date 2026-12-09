"""Audiovisual continuity checks across scenes, shots, eyes and frames.

Continuity is structural, not an afterthought: every character / environment /
prop node carries a ``continuity_id`` and an appearance signature; voices carry
a stable identity; stereo and frame coherence are measured on rendered output.
"""
from __future__ import annotations

import json
from collections import defaultdict

import numpy as np

from .model import Production, QualityIssue
from .store import stable_hash
from .uss import SceneSpec


def appearance_signature(spec: SceneSpec, continuity_id: str) -> str:
    parts = []
    for n in spec.nodes:
        if n.continuity_id == continuity_id:
            # node ids are "<entity>/<part>"; the entity root itself is compared as "<root>", so two
            # environment entries sharing a continuity id (same place, other framing/params) match
            local = n.id.split("/", 1)[1] if "/" in n.id else "<root>"
            parts.append((local, n.geometry.model_dump(mode="json"), n.material.model_dump(mode="json"),
                          n.transform.scale))
    return stable_hash(sorted(parts, key=lambda p: json.dumps(p, sort_keys=True)))


def check_identity(prod: Production, specs: dict[str, SceneSpec]) -> list[QualityIssue]:
    """Same continuity id => same look in every scene (characters, props, environments)."""
    issues = []
    groups: dict[str, dict[str, str]] = defaultdict(dict)
    kinds = {}
    for c in prod.characters:
        kinds[c.continuity_id] = ("character", prod.continuity.character_identity)
    for e in prod.environments:
        kinds[e.continuity_id] = ("environment", prod.continuity.environment_consistency)
    for p in prod.props:
        kinds[p.continuity_id] = ("prop", prod.continuity.prop_continuity)
    for sid, spec in specs.items():
        for cid in {n.continuity_id for n in spec.nodes if n.continuity_id}:
            groups[cid][sid] = appearance_signature(spec, cid)
    for cid, by_scene in groups.items():
        kind, enforced = kinds.get(cid, ("entity", True))
        if enforced and len(set(by_scene.values())) > 1:
            issues.append(QualityIssue(severity="error", code=f"continuity.{kind}_identity",
                                       subject=cid,
                                       message=f"{kind} '{cid}' changes appearance across scenes {sorted(by_scene)}"))
    return issues


def check_lighting(prod: Production, specs: dict[str, SceneSpec]) -> list[QualityIssue]:
    if not prod.continuity.lighting_continuity:
        return []
    issues = []
    by_env: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for sc in prod.iter_scenes():
        spec = specs.get(sc.id)
        if spec is None:
            continue
        env = prod.environment(sc.environment_id).continuity_id
        key = sum(L.intensity for L in spec.lights if L.type == "directional")
        by_env[env].append((sc.id, key))
    tol = prod.continuity.lighting_tolerance
    for env, vals in by_env.items():
        ref = vals[0][1]
        for sid, v in vals[1:]:
            if ref and abs(v - ref) / ref > tol:
                issues.append(QualityIssue(severity="warning", code="continuity.lighting", subject=sid,
                                           message=f"key light drifts {abs(v - ref) / ref:.0%} vs first scene in "
                                                   f"environment '{env}' (tolerance {tol:.0%})"))
    return issues


def check_temporal(prod: Production, specs: dict[str, SceneSpec]) -> list[QualityIssue]:
    issues = []
    for sc in prod.iter_scenes():
        total = sum(s.duration_s for s in sc.shots)
        spec = specs.get(sc.id)
        if spec and abs(total - spec.duration_s) > 1e-3:
            issues.append(QualityIssue(severity="error", code="continuity.temporal", subject=sc.id,
                                       message=f"shots cover {total:.3f}s but scene lasts {spec.duration_s:.3f}s"))
        for n in sc.narration:
            end = n.start_s + float(n.metadata.get("duration_s", 0))
            if spec and end > spec.duration_s + 1e-3:
                issues.append(QualityIssue(severity="error", code="continuity.narration_overrun", subject=n.id,
                                           message=f"narration ends at {end:.2f}s after scene end {spec.duration_s:.2f}s"))
    return issues


def check_voices(provider_log: list[dict]) -> list[QualityIssue]:
    """Every clip of a voice identity must come from the same provider (stable timbre)."""
    by_voice: dict[str, set[str]] = defaultdict(set)
    for e in provider_log:
        if e["capability"] == "tts":
            by_voice[e["identity"]].add(e["provider"])
    return [QualityIssue(severity="error", code="continuity.voice", subject=v,
                         message=f"voice '{v}' synthesised by several providers {sorted(p)}")
            for v, p in by_voice.items() if len(p) > 1]


def check_stereo_pair(left: np.ndarray, right: np.ndarray, subject: str, max_mean_diff: float = 40.0) -> list[QualityIssue]:
    """Eyes must differ (parallax exists) but stay coherent (no content mismatch)."""
    diff = float(np.abs(left.astype(np.int16) - right.astype(np.int16)).mean())
    if diff == 0.0:
        return [QualityIssue(severity="warning", code="stereo.no_parallax", subject=subject,
                             message="left and right eyes are identical (zero parallax)")]
    if diff > max_mean_diff:
        return [QualityIssue(severity="error", code="stereo.eye_mismatch", subject=subject,
                             message=f"eyes differ too much (mean abs diff {diff:.1f})")]
    return []


def check_frame_coherence(frames: list[np.ndarray], subject: str, cut_frames: set[int],
                          max_jump: float = 60.0) -> list[QualityIssue]:
    issues = []
    for i in range(1, len(frames)):
        if i in cut_frames:
            continue
        d = float(np.abs(frames[i].astype(np.int16) - frames[i - 1].astype(np.int16)).mean())
        if d > max_jump:
            issues.append(QualityIssue(severity="warning", code="continuity.frame_pop", subject=f"{subject}#{i}",
                                       message=f"abrupt change between frames {i - 1} and {i} (mean diff {d:.1f})"))
    return issues
