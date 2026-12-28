"""Plain French categories for the feeds' messy `section` values (fiche of an outlet).

Explicit and closed: a value is looked up in KEYS (or starts with one of PREFIXES) after lower-casing, accent removal
and hyphenation. Only the raw feed section and the first segment of the article URL are read, in that order: never the
title, never a model. Anything else is "Non classé" and counted. No category « Régions »: a local section is a place
name (a department, a city), and listing them would never end.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from ..personnes import plain

UNCLASSIFIED = "Non classé"
CATEGORIES = ("Politique", "Monde", "Économie", "Société", "Sport", "Culture", "Sciences et santé", "Environnement")
MIN_SHARE = 0.5  # below it the breakdown of an outlet is not shown

_WORDS = {
    "Politique": "politique elections presidentielle vox-politique tf1-2027-election-presidentielle",
    "Monde": "monde international europe afrique ameriques asie-pacifique moyen-orient proche-orient etranger "
             "vu-de-l-etranger etats-unis",
    "Économie": "economie entreprise entreprises argent argent-et-placements finances-perso immobilier emploi "
                "economie-et-social commerce-et-services commerce-et-distribution telecoms",
    "Société": "societe sujets-de-societe vox-societe faits-divers faits-divers-justice police-justice "
               "justice-faits-divers justice police religion education campus solidarite famille",
    "Sport": "sport sports football rugby tennis basket cyclisme",
    "Culture": "culture cinema musique livres serie series divertissement arts-stars culture-loisirs culture-et-savoir "
               "culture-et-idees culture-medias-et-divertissement",
    "Sciences et santé": "sciences science sante sciences-sante sciences-et-sante magazine-sante "
                         "sciences-et-technologie medecine",
    "Environnement": "environnement planete climat meteorologie-climat questions-d-environnement ecologie biodiversite",
}
KEYS = {w: label for label, words in _WORDS.items() for w in words.split()}
PREFIXES = {"election": "Politique", "presidentielle": "Politique"}


def _key(text: str) -> str:
    return plain(text).replace(" ", "-")


def _lookup(value: str) -> str | None:
    k = _key(value)
    if k in KEYS:
        return KEYS[k]
    return next((label for p, label in PREFIXES.items() if k.startswith(p)), None)


def category(section: str, url: str) -> str:
    """The category of an article from its feed section, else the first segment of its URL, else « Non classé »."""
    first = [s for s in urlsplit(url).path.split("/") if s]
    for value in (section, first[0] if len(first) > 1 else ""):
        if value and (label := _lookup(value)):
            return label
    return UNCLASSIFIED
