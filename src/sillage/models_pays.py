"""Pydantic mirror of contract/pays.ts (PAYS_VERSION 1). `X | None` fields are written as null, never dropped."""

from __future__ import annotations

from typing import Literal

from .models import IsoDay, Model
from .models_pages import Stamp

PAYS_VERSION = 1

Frequency = Literal["mensuelle", "trimestrielle", "annuelle"]
PaysPoint = tuple[str, float | None, str | None]


class PaysCountry(Model):
    code: str
    name: str


class PaysFlag(Model):
    code: str
    label: str


class PaysValue(Model):
    period: str
    value: float
    flag: str | None


class PaysSource(Model):
    dataset: str
    label: str
    date: IsoDay
    licence: str
    url: str


class PaysIndicator(Model):
    id: str
    question: str
    definition: str
    unit: str
    goodDirection: None
    frequency: Frequency
    latest: dict[str, PaysValue | None]
    previousYear: dict[str, PaysValue | None]
    series: dict[str, list[PaysPoint]]
    source: PaysSource
    limits: list[str]


class PaysCoverage(Model):
    indicators: int
    series: int
    points: int


class PaysFile(Model):
    version: int
    generatedAt: Stamp
    countries: list[PaysCountry]
    flags: list[PaysFlag]
    coverage: PaysCoverage
    indicators: list[PaysIndicator]
