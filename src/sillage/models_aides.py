"""Pydantic mirror of contract/aides-presse.ts (AIDES_PRESSE_VERSION 1). `X | None` fields are written as null."""

from __future__ import annotations

from typing import Literal

from .models import Model
from .models_pages import Coverage, PageSource, Stamp

AIDES_PRESSE_VERSION = 1

AidKind = Literal["pluralism", "carried-copy", "posted-copy", "fsdp", "fseip", "distribution", "paper-exceptional",
                  "social-modernisation", "publishers-exceptional", "overseas-exceptional"]
GroupOrigin = Literal["groupes", "titres"]


class KindInfo(Model):
    kind: AidKind
    label: str
    direct: bool
    years: list[int]


class KindAmount(Model):
    kind: AidKind
    amount: float


class TitleYear(Model):
    year: int
    total: float
    kinds: list[KindAmount]
    group: str | None
    circulation: int | None
    perCopy: float | None


class Title(Model):
    id: str
    name: str | None
    otherNames: list[str]
    outletSlug: str | None
    years: list[TitleYear]


class GroupYear(Model):
    year: int
    total: float
    titles: int | None
    origin: GroupOrigin


class Group(Model):
    name: str
    years: list[GroupYear]


class NationalYear(Model):
    year: int
    titles: int
    total: float
    kindsSum: float
    difference: float


class StatedFigure(Model):
    year: int
    label: str
    stated: float
    rows: float
    difference: float


class OutletAlias(Model):
    slug: str
    title: str
    why: str


class OutletMatch(Model):
    panel: int
    matched: int
    unmatched: list[str]
    aliases: list[OutletAlias]


class AidesCounts(Model):
    titleRows: int
    titles: int
    groupRows: int
    groups: int
    withheldTitles: int
    withheldGroups: int


class AidesPresse(Model):
    version: int
    generatedAt: Stamp
    years: list[int]
    latestYear: int
    sources: list[PageSource]
    kinds: list[KindInfo]
    counts: AidesCounts
    national: list[NationalYear]
    stated: list[StatedFigure]
    outlets: OutletMatch
    perCopy: Coverage
    limits: list[str]
    titles: list[Title]
    groups: list[Group]
