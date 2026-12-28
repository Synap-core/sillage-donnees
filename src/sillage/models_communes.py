"""Pydantic mirror of contract/communes.ts (COMMUNES_VERSION 1). `X | None` fields are written as null, never dropped."""

from __future__ import annotations

from .models import IsoDay, Model
from .models_pages import Stamp

COMMUNES_VERSION = 1


class CommunesIndicator(Model):
    id: str
    label: str
    definition: str
    sourceName: str


class CommunesStratum(Model):
    code: str
    label: str
    communes: int
    medians: dict[str, int | None]


class CommunesDepartment(Model):
    code: str
    name: str
    communes: int
    file: str


class CommunesSource(Model):
    label: str
    publisher: str
    date: IsoDay
    licence: str
    url: str


class CommunesCoverage(Model):
    communes: int
    values: int
    byYear: list[int]


class CommunesFile(Model):
    version: int
    generatedAt: Stamp
    years: list[int]
    indicators: list[CommunesIndicator]
    national: dict[str, list[int]]
    strata: list[CommunesStratum]
    departments: list[CommunesDepartment]
    index: str
    coverage: CommunesCoverage
    source: CommunesSource
    limits: list[str]


class CommuneGroup(Model):
    siren: str
    name: str


class Commune(Model):
    name: str
    siren: str
    group: CommuneGroup | None
    stratum: str
    population: list[int | None]
    values: dict[str, list[int | None]]
    mergedYears: list[int]


class CommunesShard(Model):
    department: str
    communes: dict[str, Commune]
