"""Secret masking shared by the protocol channel and the per-run log files.

A secret is the value (8+ characters) of any environment variable whose name contains KEY,
TOKEN, SECRET or PASSWORD. Values are only ever masked, never written anywhere.
"""
from __future__ import annotations

import os
from typing import Any

SECRET_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def secrets() -> list[str]:
    return [v for k, v in os.environ.items() if any(h in k.upper() for h in SECRET_HINTS) and len(v) >= 8]


def redact(obj: Any, values: list[str] | None = None) -> Any:
    """Copy of ``obj`` with every secret environment value masked in its strings."""
    values = secrets() if values is None else values
    if isinstance(obj, str):
        for s in values:
            obj = obj.replace(s, "***")
        return obj
    if isinstance(obj, dict):
        return {k: redact(v, values) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v, values) for v in obj]
    return obj
