"""Pydantic mirror of contract/possede.ts (POSSEDE_VERSION 1). `X | None` fields are written as null."""

from __future__ import annotations

from .models import Model
from .models_pages import Stamp

POSSEDE_VERSION = 1


class PossedeSource(Model):
    id: str
    label: str
    publisher: str
    url: str
    licence: str
    date: str | None
    fetchedAt: str


class PossedeInstruments(Model):
    total: float | None
    listed: float | None
    unlisted: float | None
    otherEquity: float | None
    fundUnits: float | None


class PossedeIssuedYear(Model):
    year: int
    provisional: bool
    issued: PossedeInstruments
    heldAbroad: PossedeInstruments
    issuedAbroad: PossedeInstruments
    shareAbroad: PossedeInstruments


class PossedeHolding(Model):
    year: int
    sector: str
    label: str
    amounts: PossedeInstruments


class PossedeDividendYear(Model):
    year: int
    provisional: bool
    paidByResidents: float | None
    receivedByResidents: float | None
    paidAbroad: float | None
    receivedFromAbroad: float | None
    households: float | None
    nonFinancial: float | None
    financial: float | None
    government: float | None
    shareAbroad: float | None
    net: float | None


class PossedeControlGroup(Model):
    code: str
    label: str
    enterprises: float | None
    employed: float | None
    valueAdded: float | None
    turnover: float | None


class PossedeControlYear(Model):
    year: int
    world: PossedeControlGroup
    domestic: PossedeControlGroup
    foreign: PossedeControlGroup
    intraEu: PossedeControlGroup
    extraEu: PossedeControlGroup
    shareEnterprises: float | None
    shareEmployed: float | None
    shareValueAdded: float | None
    shareTurnover: float | None


class PossedeControl(Model):
    years: list[PossedeControlYear]
    countries: list[PossedeControlGroup]
    countriesYear: int


class PossedeAbroadGroup(Model):
    code: str
    label: str
    enterprises: float | None
    employed: float | None
    turnover: float | None
    investment: float | None


class PossedeAbroadYear(Model):
    year: int
    world: PossedeAbroadGroup
    intraEu: PossedeAbroadGroup
    extraEu: PossedeAbroadGroup


class PossedeControlAbroad(Model):
    years: list[PossedeAbroadYear]
    countries: list[PossedeAbroadGroup]
    countriesYear: int


class PossedeReference(Model):
    id: str
    label: str
    value: float
    unit: str
    period: str
    publisher: str
    document: str
    url: str
    page: str
    published: str
    licence: str
    note: str


class PossedeSeriesPoint(Model):
    year: int
    value: float


class PossedeMissing(Model):
    id: str
    label: str
    reason: str


class PossedeCoverage(Model):
    sources: int
    years: int
    holdings: int
    references: int
    missing: int


class PossedeFile(Model):
    version: int
    generatedAt: Stamp
    sources: list[PossedeSource]
    issued: list[PossedeIssuedYear]
    holdings: list[PossedeHolding]
    issuers: list[PossedeHolding]
    dividends: list[PossedeDividendYear]
    control: PossedeControl
    controlAbroad: PossedeControlAbroad | None = None
    references: list[PossedeReference]
    cac40Series: list[PossedeSeriesPoint]
    missing: list[PossedeMissing]
    coverage: PossedeCoverage
    methods: list[str]
    limits: list[str]
