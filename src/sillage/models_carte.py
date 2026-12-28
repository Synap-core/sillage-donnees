"""Pydantic mirror of contract/carte.ts (CARTE_VERSION 1). `X | None` fields are written as null, never dropped.

`Coord` is [longitude, latitude] with 4 decimals, or null when the address is not published. `Split` is
[works, supplies, services, contracts]: three amounts in euros, then a count. `Buyer.commune` is the commune's name.
"""

from __future__ import annotations

from typing import Literal

from .models import IsoDay, Model
from .models_pages import Stamp

CARTE_VERSION = 1

BuyerKind = Literal["mairie", "collectivite", "sante", "ecole", "logement", "etat", "autre"]
Coord = tuple[float, float] | None
Split = tuple[int, int, int, int]


class Holder(Model):
    siren: str
    name: str
    amount: int
    contracts: int
    at: Coord
    department: str | None
    page: bool


class Buyer(Model):
    siret: str
    name: str
    kind: BuyerKind
    commune: str | None
    at: Coord
    years: dict[str, Split]
    top: list[Holder]


class DepartmentFile(Model):
    version: int
    department: str
    buyers: list[Buyer]


class DepartmentRow(Model):
    code: str
    name: str
    population: list[int]
    depenses: list[int]
    equipement: list[int]
    dette: list[int]
    contracts: dict[str, Split]
    top: list[Holder]


class NationalYear(Model):
    retraites: int
    sante: int
    solidarite: int
    interets: int
    defense: int
    total: int


class Excluded(Model):
    rule: str
    buyers: int
    amount: int


class CarteSource(Model):
    label: str
    publisher: str
    date: IsoDay
    licence: str
    url: str


class CarteFile(Model):
    version: int
    generatedAt: Stamp
    years: list[int]
    contractYears: list[int]
    partialYear: int | None
    departments: list[DepartmentRow]
    medians: dict[str, dict[Literal["depenses", "equipement", "dette"], list[int]]]
    strata: dict[str, str]
    national: dict[str, NationalYear]
    excluded: list[Excluded]
    sources: list[CarteSource]
    limits: list[str]
