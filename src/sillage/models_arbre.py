"""Pydantic mirror of contract/arbre.ts (ARBRE_VERSION 3). `X | None` fields are written as null."""

from __future__ import annotations

from .models import IsoDay, Model
from .models_pages import Stamp

ARBRE_VERSION = 3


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
    repere: float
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
    tete: str | None
    points: list[str]


class ArbreWikipedia(Model):
    titre: str
    url: str
    licence: str


class ArbreExplanation(Model):
    texte: str
    source: str
    url: str
    licence: str


class ArbreImage(Model):
    fichier: str
    auteur: str | None
    licence: str | None
    page: str


class ArbreFrance(Model):
    etudes: int | None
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


class ArbreSeries(Model):
    de: int
    valeurs: list[int]


class ArbrePoint(Model):
    id: str
    nom: str
    nomVerifie: bool
    nomAnglais: str
    aussiAppele: list[str]
    wikidata: str | None
    wikipedia: ArbreWikipedia
    explication: ArbreExplanation | None
    image: ArbreImage | None
    famille: str
    travailPlancher: int
    travail: int | None
    avant: int | None
    elan: float | None
    portee: float | None
    france: ArbreFrance
    age: int | None
    annees: ArbreSeries | None
    domaines: list[str]
    argent: ArbreMoney
    stade: ArbreStage
    aMesurer: bool
    mesuresManquantes: list[str]


class ArbreLink(Model):
    a: str
    b: str
    ensemble: int
    rapport: float


class ArbreNextCall(Model):
    points: int
    appels: int
    coutUsd: float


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
    prochainAppel: ArbreNextCall | None
    calculeLe: str | None
    absent: str | None


class ArbreCoverage(Model):
    themes: int
    themesRemplis: int
    points: int
    liens: int
    familles: int
    nomsFrancais: int
    aMesurer: int


class ArbreFile(Model):
    version: int
    generatedAt: Stamp
    fenetres: ArbreWindows
    themes: list[ArbreTheme]
    sources: list[ArbreSource]
    couverture: ArbreCoverage
    limites: list[str]
