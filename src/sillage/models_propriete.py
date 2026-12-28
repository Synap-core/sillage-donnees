"""Pydantic mirror of contract/propriete.ts (PROPRIETE_VERSION 2). `X | None` fields are written as null."""

from __future__ import annotations

from .models import IsoDay, Model
from .models_pages import Stamp

PROPRIETE_VERSION = 2


class ProprieteSource(Model):
    id: str
    label: str
    publisher: str
    url: str
    licence: str
    date: IsoDay
    fetchedAt: IsoDay


class ProprieteNode(Model):
    lei: str
    name: str | None
    country: str | None
    siren: str | None
    category: str | None
    since: IsoDay | None
    accountsTo: IsoDay | None


class ProprieteReason(Model):
    code: str
    label: str


class ProprieteLeader(Model):
    siren: str
    name: str
    quality: str
    role: str


class ProprieteLeaderStep(Model):
    siren: str
    name: str
    quality: str
    role: str
    level: int


class ProprieteDirection(Model):
    status: str
    leaders: list[ProprieteLeader]
    chain: list[ProprieteLeaderStep]
    top: ProprieteLeaderStep | None


class ProprieteStep(Model):
    source: str
    relation: str
    level: int
    siren: str | None
    lei: str | None
    name: str | None
    country: str | None
    quality: str | None


class ProprieteCompany(Model):
    siren: str
    name: str
    total: float
    lei: str | None
    category: str | None
    status: str
    direct: ProprieteNode | None
    ultimate: ProprieteNode | None
    chain: list[ProprieteNode]
    reasonDirect: ProprieteReason | None
    reasonUltimate: ProprieteReason | None
    direction: ProprieteDirection
    combined: list[ProprieteStep]
    agreement: str


class ProprieteAmounts(Model):
    total: float
    linked: float
    withoutLink: float
    withoutLei: float
    foreignTop: float
    frenchTop: float


class ProprieteReasonCount(Model):
    code: str
    label: str
    companies: int
    amount: float


class ProprieteCountry(Model):
    country: str
    companies: int
    amount: float


class ProprietePerimeter(Model):
    frEntities: int
    frLinks: int
    frDirectLinks: int
    frWithReason: int


class ProprieteSourcesAmounts(Model):
    gleif: float
    direction: float
    both: float
    either: float
    none: float


class ProprieteSourcesCoverage(Model):
    gleif: int
    direction: int
    both: int
    either: int
    none: int
    amount: ProprieteSourcesAmounts
    sameMother: int
    sameGroup: int
    different: int
    onlyGleif: int
    onlyDirection: int
    neither: int


class ProprieteCoverage(Model):
    tracked: int
    withLei: int
    linked: int
    linkedDirect: int
    linkedUltimate: int
    withoutLei: int
    withoutLink: int
    foreignTop: int
    frenchTop: int
    amount: ProprieteAmounts
    byReason: list[ProprieteReasonCount]
    byCountry: list[ProprieteCountry]
    perimeter: ProprietePerimeter
    sources: ProprieteSourcesCoverage


class ProprieteReasonText(Model):
    code: str
    label: str


class ProprieteFile(Model):
    version: int
    generatedAt: Stamp
    source: ProprieteSource
    directionSource: ProprieteSource
    coverage: ProprieteCoverage
    reasons: list[ProprieteReasonText]
    companies: list[ProprieteCompany]
    limits: list[str]
