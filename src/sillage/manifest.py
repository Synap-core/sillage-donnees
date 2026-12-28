"""sources.yaml loader."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache

import yaml

from .config import SOURCES_YAML


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    publisher: str
    url: str
    licence: str
    cadence: str
    fetch: dict
    limits: list[str]
    expected_columns: list[str] = field(default_factory=list)
    expected_keys: list[str] = field(default_factory=list)
    reconciliation: dict = field(default_factory=dict)
    contract_source: str | None = None
    optional: bool = False  # no snapshot: the build goes on without this source (its rows are simply absent)
    raw: dict = field(default_factory=dict, compare=False, hash=False)


@cache
def load_sources() -> dict[str, Source]:
    doc = yaml.safe_load(SOURCES_YAML.read_text())
    out = {}
    for sid, d in doc["sources"].items():
        out[sid] = Source(
            id=sid, name=d["name"], publisher=d["publisher"], url=d["url"], licence=d["licence"],
            cadence=d["cadence"], fetch=d["fetch"], limits=d["limits"],
            expected_columns=d.get("expected_columns", []), expected_keys=d.get("expected_keys", []),
            reconciliation=d.get("reconciliation", {}), contract_source=d.get("contract_source"),
            optional=bool(d.get("optional", False)), raw=d,
        )
    return out
