"""Pydantic mirror of contract/innovation-mesures.ts (INNOVATION_MESURES_VERSION 1). `X | None` fields are written as null."""

from __future__ import annotations

from .models import IsoDay, Model
from .models_pages import Stamp

INNOVATION_MESURES_VERSION = 1


class InnovationSeries(Model):
    id: str
    label: str
    values: list[float | None]
    flags: list[str | None]


class InnovationLatest(Model):
    year: int
    value: float
    seriesId: str


class InnovationSpeed(Model):
    fromYear: int
    toYear: int
    kind: str
    perYear: float


class InnovationComparison(Model):
    year: int
    france: float
    reference: float
    referenceLabel: str


class InnovationSource(Model):
    id: str
    label: str
    publisher: str
    url: str
    licence: str
    cadence: str
    date: IsoDay | None
    fetchedAt: IsoDay


class InnovationMeasure(Model):
    id: str
    title: str
    question: str
    unit: str
    unitLabel: str
    kind: str
    scope: str
    years: list[int]
    series: list[InnovationSeries]
    latest: InnovationLatest
    speed: InnovationSpeed | None
    comparison: InnovationComparison | None
    meaning: str
    limit: str
    source: InnovationSource


class InnovationDomain(Model):
    slug: str
    title: str
    measures: list[InnovationMeasure]
    missing: str | None
    tried: list[str]


class InnovationCoverage(Model):
    domains: int
    domainsWithMeasure: int
    measures: int
    points: int


class InnovationMesuresFile(Model):
    version: int
    generatedAt: Stamp
    domains: list[InnovationDomain]
    overall: InnovationDomain
    coverage: InnovationCoverage
    limits: list[str]
