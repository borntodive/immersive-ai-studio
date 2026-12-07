"""Production brief (YAML) -> Production model.

The brief is the human-authored entry point. It references plugin templates by
qualified name (``plugin.template``); the Core never interprets their params.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .model import (Animation, ApprovalState, Character, ContinuityProfile, DeliveryFormat, Dialogue, DomainPlugin,
                    Environment, Episode, Lighting, Narration, Production, ProductionMode, ProductionType, Prop,
                    ReferenceSource, Scene, Sequence, StyleProfile, FactualClaim)


class BriefError(ValueError):
    pass


def load_brief(path: str | Path) -> Production:
    data = yaml.safe_load(Path(path).read_text())
    return production_from_dict(data)


def production_from_dict(d: dict[str, Any]) -> Production:
    try:
        ptype = ProductionType(**d["type"])
        scenes = []
        for s in d["scenes"]:
            scenes.append(Scene(
                id=s["id"], name=s.get("name", s["id"]), description=s.get("description", ""),
                environment_id=s["environment"],
                character_ids=s.get("characters", []), prop_ids=s.get("props", []),
                lighting=Lighting(id=f"{s['id']}-light", **s.get("lighting", {})),
                animations=[Animation(id=f"{s['id']}-anim{i}", **a) for i, a in enumerate(s.get("animations", []))],
                narration=[Narration(id=f"{s['id']}-n{i}", text=n["text"], voice_id=n.get("voice", "narrator"),
                                     claim_ids=n.get("claims", []))
                           for i, n in enumerate(s.get("narration", []))],
                dialogue=[Dialogue(id=f"{s['id']}-d{i}", character_id=x["character"], text=x["text"],
                                   start_s=float(x.get("start_s", 0.0)))
                          for i, x in enumerate(s.get("dialogue", []))],
                metadata={"duration_s": s.get("duration_s", 6.0), "shots": s.get("shots", []),
                          "music": s.get("music")},
            ))
        prod = Production(
            id=d["id"], name=d.get("name", d["id"]), project_id=d.get("project", "default"),
            production_type=ptype, mode=ProductionMode(d.get("mode", "hybrid")),
            plugins=[DomainPlugin(id=p) if isinstance(p, str) else DomainPlugin(**p) for p in d.get("plugins", [])],
            style=StyleProfile(id=f"{d['id']}-style", **d.get("style", {})),
            continuity=ContinuityProfile(id=f"{d['id']}-continuity", **d.get("continuity", {})),
            characters=[Character(**c) for c in d.get("characters", [])],
            environments=[Environment(**e) for e in d.get("environments", [])],
            props=[Prop(**p) for p in d.get("props", [])],
            sources=[ReferenceSource(**s) for s in d.get("sources", [])],
            claims=[FactualClaim(**c) for c in d.get("claims", [])],
            deliveries=[DeliveryFormat(x) for x in d.get("deliveries", ["flat_2d"])],
            budget_eur=float(d.get("budget_eur", 10.0)), fps=int(d.get("fps", 24)),
            approval=ApprovalState(d.get("approval", "draft")),
            episodes=[Episode(id=f"{d['id']}-ep1", sequences=[Sequence(id=f"{d['id']}-seq1", scenes=scenes)])],
            metadata={"music": d.get("music", {}), "language": d.get("language", "en"),
                      "voices": d.get("voices", {})},
        )
    except KeyError as exc:
        raise BriefError(f"brief is missing required field {exc}") from exc
    _check_refs(prod)
    return prod


def _check_refs(p: Production) -> None:
    envs = {e.id for e in p.environments}
    chars = {c.id for c in p.characters}
    props = {x.id for x in p.props}
    for sc in p.iter_scenes():
        if sc.environment_id not in envs:
            raise BriefError(f"scene {sc.id}: unknown environment {sc.environment_id}")
        for c in sc.character_ids:
            if c not in chars:
                raise BriefError(f"scene {sc.id}: unknown character {c}")
        for dl in sc.dialogue:
            if dl.character_id not in sc.character_ids:
                raise BriefError(f"scene {sc.id}: dialogue by character not in scene: {dl.character_id}")
        for x in sc.prop_ids:
            if x not in props:
                raise BriefError(f"scene {sc.id}: unknown prop {x}")
