"""Brief validation with positioned issues (for live validation in an editor).

Never raises: every problem becomes an issue with a JSON-pointer-like ``path``
into the brief and, when the YAML node can be located, a 1-based ``line`` and
``column``. Layers, cheapest first:

1. YAML syntax (marks from the parser);
2. per-section model validation (pydantic errors carry no list index when the brief
   loader builds models one by one, so sections are re-validated item by item here);
3. the brief loader itself (``BriefError`` such as unknown references);
4. the cheap part of the pipeline gate: plugin availability, template/generator
   resolution and claim/source traceability. The rest of the gate (USS schema,
   continuity, plugin validators) needs voices and a scene compile, so it runs
   with ``estimate``/``run.start`` instead.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

import yaml
from pydantic import BaseModel, ValidationError

from ..core.brief import BriefError, production_from_dict
from ..core.model import (Animation, ApprovalState, Character, ContinuityProfile, DeliveryFormat, Environment,
                          FactualClaim, Lighting, ProductionMode, ProductionType, Prop, ReferenceSource,
                          StyleProfile)
from ..core.plugins import PluginError, PluginRegistry
from . import compat

_SECTIONS: list[tuple[str, type[BaseModel]]] = [
    ("characters", Character), ("environments", Environment), ("props", Prop),
    ("sources", ReferenceSource), ("claims", FactualClaim)]


def _esc(part: Any) -> str:
    return str(part).replace("~", "~0").replace("/", "~1")


def pointer(*parts: Any) -> str:
    return "".join("/" + _esc(p) for p in parts)


class _Locator:
    def __init__(self, text: str):
        try:
            self.root = yaml.compose(text)
        except yaml.YAMLError:
            self.root = None

    def locate(self, path: str) -> tuple[int | None, int | None]:
        node = self.root
        if node is None:
            return None, None
        parts = [p.replace("~1", "/").replace("~0", "~") for p in path.split("/")[1:]] if path else []
        for part in parts:
            nxt = None
            if isinstance(node, yaml.MappingNode):
                nxt = next((v for k, v in node.value if getattr(k, "value", None) == part), None)
            elif isinstance(node, yaml.SequenceNode) and part.isdigit() and int(part) < len(node.value):
                nxt = node.value[int(part)]
            if nxt is None:
                break  # missing key: point at the closest existing parent
            node = nxt
        return node.start_mark.line + 1, node.start_mark.column + 1


class _Issues:
    def __init__(self, loc: _Locator):
        self.loc = loc
        self.items: list[dict[str, Any]] = []

    def add(self, code: str, message: str, path: str = "", severity: str = "error", origin: str = "brief",
            line: int | None = None, column: int | None = None) -> None:
        if line is None:
            line, column = self.loc.locate(path)
        self.items.append({"severity": severity, "code": code, "message": message, "path": path,
                           "line": line, "column": column, "origin": origin})

    def pydantic(self, exc: ValidationError, base: tuple) -> None:
        for err in exc.errors():
            path = pointer(*base, *err.get("loc", ()))
            self.add(f"brief.{err.get('type', 'invalid')}", err.get("msg", "invalid value"), path)

    @property
    def errors(self) -> int:
        return sum(1 for i in self.items if i["severity"] == "error")


def _check_model(iss: _Issues, model: type[BaseModel], data: Any, base: tuple, extra: dict | None = None) -> None:
    if not isinstance(data, dict):
        iss.add("brief.type", f"expected a mapping for {model.__name__}", pointer(*base))
        return
    try:
        model(**{**(extra or {}), **data})
    except ValidationError as exc:
        iss.pydantic(exc, base)
    except TypeError as exc:
        iss.add("brief.type", str(exc), pointer(*base))


def _check_enum(iss: _Issues, enum: Any, value: Any, base: tuple) -> None:
    try:
        enum(value)
    except ValueError:
        iss.add("brief.enum", f"{value!r} is not one of {[e.value for e in enum]}", pointer(*base))


def _as_list(iss: _Issues, d: dict, key: str, base: tuple = ()) -> list:
    v = d.get(key, [])
    if v is None:
        return []
    if not isinstance(v, list):
        iss.add("brief.type", f"{key!r} must be a list", pointer(*base, key))
        return []
    return v


def _structure(iss: _Issues, d: dict) -> None:
    for key in ("id", "type", "scenes"):
        if key not in d:
            iss.add("brief.missing", f"brief is missing required field {key!r}", pointer(key))
    if "type" in d:
        _check_model(iss, ProductionType, d["type"], ("type",))
    for section, model in _SECTIONS:
        for i, item in enumerate(_as_list(iss, d, section)):
            _check_model(iss, model, item, (section, i))
    if "style" in d:
        _check_model(iss, StyleProfile, d["style"], ("style",), {"id": "style"})
    if "continuity" in d:
        _check_model(iss, ContinuityProfile, d["continuity"], ("continuity",), {"id": "continuity"})
    if "mode" in d:
        _check_enum(iss, ProductionMode, d["mode"], ("mode",))
    if "approval" in d:
        _check_enum(iss, ApprovalState, d["approval"], ("approval",))
    for i, x in enumerate(_as_list(iss, d, "deliveries")):
        _check_enum(iss, DeliveryFormat, x, ("deliveries", i))
    for key, conv in (("budget_eur", float), ("fps", int)):
        if key in d:
            try:
                conv(d[key])
            except (TypeError, ValueError):
                iss.add("brief.type", f"{key!r} must be a number", pointer(key))
    for k, sc in enumerate(_as_list(iss, d, "scenes")):
        base = ("scenes", k)
        if not isinstance(sc, dict):
            iss.add("brief.type", "scene must be a mapping", pointer(*base))
            continue
        for key in ("id", "environment"):
            if key not in sc:
                iss.add("brief.missing", f"scene is missing required field {key!r}", pointer(*base, key))
        if "lighting" in sc:
            _check_model(iss, Lighting, sc["lighting"], (*base, "lighting"), {"id": "lighting"})
        for j, a in enumerate(_as_list(iss, sc, "animations", base)):
            _check_model(iss, Animation, a, (*base, "animations", j), {"id": "animation"})
        for j, n in enumerate(_as_list(iss, sc, "narration", base)):
            if not isinstance(n, dict) or "text" not in n:
                iss.add("brief.missing", "narration line needs 'text'", pointer(*base, "narration", j))
        for j, x in enumerate(_as_list(iss, sc, "dialogue", base)):
            for key in ("character", "text"):
                if not isinstance(x, dict) or key not in x:
                    iss.add("brief.missing", f"dialogue line needs {key!r}", pointer(*base, "dialogue", j, key))


def _index(items: Iterable, ident: str) -> int | None:
    return next((i for i, x in enumerate(items) if isinstance(x, dict) and x.get("id") == ident), None)


_REF_PATTERNS = [
    (re.compile(r"^scene (?P<sc>.+?): unknown environment (?P<x>.+)$"), "environment"),
    (re.compile(r"^scene (?P<sc>.+?): unknown character (?P<x>.+)$"), "characters"),
    (re.compile(r"^scene (?P<sc>.+?): unknown prop (?P<x>.+)$"), "props"),
    (re.compile(r"^scene (?P<sc>.+?): dialogue by character not in scene: (?P<x>.+)$"), "dialogue"),
]


def _brief_error_path(d: dict, msg: str) -> str:
    scenes = d.get("scenes") or []
    for rx, field in _REF_PATTERNS:
        m = rx.match(msg)
        if not m:
            continue
        k = _index(scenes, m["sc"])
        if k is None:
            return ""
        sc = scenes[k]
        if field == "environment":
            return pointer("scenes", k, "environment")
        if field == "dialogue":
            j = next((j for j, x in enumerate(sc.get("dialogue") or []) if x.get("character") == m["x"]), None)
            return pointer("scenes", k, "dialogue", j, "character") if j is not None else pointer("scenes", k)
        vals = sc.get(field) or []
        return pointer("scenes", k, field, vals.index(m["x"])) if m["x"] in vals else pointer("scenes", k, field)
    return ""


def _gate(iss: _Issues, d: dict, prod, plugins: list[str] | None) -> None:
    reg = PluginRegistry(plugins).discover()
    try:
        reg.require(prod)
    except PluginError as exc:
        iss.add("plugin.missing", str(exc), pointer("plugins"))
    for section in ("environments", "props", "characters"):
        for i, item in enumerate(d.get(section) or []):
            tpl = item.get("template")
            if tpl:
                try:
                    reg.template(tpl)
                except PluginError as exc:
                    iss.add("plugin.template", str(exc), pointer(section, i, "template"))
    for k, sc in enumerate(d.get("scenes") or []):
        for j, a in enumerate(sc.get("animations") or []):
            if a.get("generator"):
                try:
                    reg.generator(a["generator"])
                except PluginError as exc:
                    iss.add("plugin.generator", str(exc), pointer("scenes", k, "animations", j, "generator"))
    narration = {}
    for k, sc in enumerate(d.get("scenes") or []):
        for j, _ in enumerate(sc.get("narration") or []):
            narration[f"{sc['id']}-n{j}"] = pointer("scenes", k, "narration", j)
    for qi in compat.source_issues(reg, prod):
        cid = _index(d.get("claims") or [], qi.subject)
        path = narration.get(qi.subject) or (pointer("claims", cid) if cid is not None else "")
        iss.add(qi.code, qi.message, path, severity=qi.severity, origin=qi.origin)


def validate_text(text: str, plugins: list[str] | None = None) -> dict[str, Any]:
    loc = _Locator("")
    iss = _Issues(loc)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        problem = getattr(exc, "problem", None) or str(exc)
        iss.add("yaml.syntax", str(problem), "", line=mark.line + 1 if mark else None,
                column=mark.column + 1 if mark else None)
        return {"valid": False, "production_id": None, "issues": iss.items}
    iss.loc = _Locator(text)
    if not isinstance(data, dict):
        iss.add("brief.type", "the brief must be a YAML mapping", "")
        return {"valid": False, "production_id": None, "issues": iss.items}
    pid = data.get("id") if isinstance(data.get("id"), str) else None
    _structure(iss, data)
    prod = None
    if not iss.errors:
        try:
            prod = production_from_dict(data)
        except BriefError as exc:
            iss.add("brief.reference", str(exc), _brief_error_path(data, str(exc)))
        except ValidationError as exc:
            iss.pydantic(exc, ())
        except Exception as exc:  # never raise: report whatever the loader rejected
            iss.add("brief.invalid", f"{type(exc).__name__}: {exc}", "")
    if prod is not None:
        try:
            _gate(iss, data, prod, plugins)
        except Exception as exc:
            iss.add("gate.internal", f"{type(exc).__name__}: {exc}", "", severity="warning", origin="serve")
    return {"valid": iss.errors == 0, "production_id": pid, "issues": iss.items}
