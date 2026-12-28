"""Pydantic mirror of contract/arbre.ts (ARBRE_VERSION 1). `X | None` fields are written as null."""

from __future__ import annotations

from .models import IsoDay, Model
from .models_pages import Stamp

ARBRE_VERSION = 1


class ArbreWindow(Model):
    de: int
    a: int


class ArbreWindows(Model):
    travail: ArbreWindow
    avant: ArbreWindow


class ArbreSource(Model):
    id: str
    label: str
    publisher: str
    url: str
    licence: str
    date: IsoDay | None
    fetchedAt: IsoDay


class ArbreSubfield(Model):
    id: str
    nom: str


class ArbreStudies(Model):
    travail: int
    avant: int
    france: int
    partFrance: float
    top10: float


class ArbreWords(Model):
    candidats: int
    choses: int
    points: int


class ArbreRule(Model):
    id: str
    texte: str
    ecartes: int
    exemples: list[str]


class ArbreFamily(Model):
    id: str
    nom: str
    nomVerifie: bool
    tete: str | None
    points: list[str]


class ArbreFrance(Model):
    etudes: int
    part: float | None


class ArbreMoney(Model):
    euros: int
    projets: int


class ArbreStage(Model):
    valeur: str | None
    idee: int
    essai: int
    terrain: int
    projets: int
    ecartes: int


class ArbrePoint(Model):
    id: str
    nom: str
    nomVerifie: bool
    nomAnglais: str
    aussiAppele: list[str]
    wikidata: str | None
    famille: str
    travail: int
    avant: int
    elan: float | None
    portee: float | None
    france: ArbreFrance
    argent: ArbreMoney
    stade: ArbreStage


class ArbreLink(Model):
    a: str
    b: str
    ensemble: int
    rapport: float


class ArbreFamilyScore(Model):
    familles: int
    petites: int
    plusGrande: int
    partDesPointsEnFamille: float
    partDesLiensDedans: float


class ArbreFamilyTest(Model):
    gardee: str
    liens: ArbreFamilyScore
    sujets: ArbreFamilyScore


class ArbreTheme(Model):
    slug: str
    titre: str
    question: str | None
    rempli: bool
    sousDomaines: list[ArbreSubfield]
    sujets: int
    etudes: ArbreStudies | None
    mots: ArbreWords
    regles: list[ArbreRule]
    familles: list[ArbreFamily]
    points: list[ArbrePoint]
    liens: list[ArbreLink]
    essaiFamilles: ArbreFamilyTest | None
    absent: str | None


class ArbreCoverage(Model):
    themes: int
    themesRemplis: int
    points: int
    liens: int
    familles: int
    nomsFrancais: int


class ArbreFile(Model):
    version: int
    generatedAt: Stamp
    fenetres: ArbreWindows
    themes: list[ArbreTheme]
    sources: list[ArbreSource]
    couverture: ArbreCoverage
    limites: list[str]
