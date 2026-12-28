"""Does a text name a natural person? For public files that must name none (`sillage pages`).

Built to err on the side of « yes »: civility and family words, the full name of a known elected official, or a
common first name next to a capitalised word outside a place name (« rue Joseph Le Brix » is a street). A surname
alone, or a rare first name, is not seen: that is the known limit.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable

CIVILITY = re.compile(
    r"\b(?:Monsieur|Messieurs|Madame|Mesdames|Mademoiselle|monsieur|madame|MONSIEUR|MADAME|Mme|MME|Mmes|Mlle|MM\.|"
    r"Docteur|Ma[iî]tre)\b|\b(?:M\.|Mr\.)\s*(?=[A-ZÉÈ])|\b(?:Mr|Me|Dr\.?)\s+(?=[A-ZÉÈ])|(?<![.\w])M\s+(?=[A-ZÉÈ][A-Za-zÉÈéè'-]{2,})|"
    r"\b(?:[EÉeé]poux|[Cc]onsorts|[Hh][eé]ritiers|[Ss]uccession|[Ii]ndivision|[Ff]amille)\s+(?:de\s+)?[A-ZÉÈ]")
_PLACE = re.compile(
    r"\b(?:rues?|avenues?|av|all[eé]es?|boulevards?|bd|cours|places?|quais?|chemins?|routes?|squares?|impasses?|"
    r"parvis|esplanade|passage|cit[eé]|stade|salles?|parcs?|gymnases?|piscine|[eé]coles?|groupe scolaire|coll[eè]ge|"
    r"lyc[eé]e|cr[eè]che|r[eé]sidences?|biblioth[eè]que|m[eé]diath[eè]que|zac|[iî]lot|pont|barri[eè]re|espace|"
    r"maison|centre|complexe|halles?|hangars?|domaine|pelouses?|cimeti[eè]re|mus[eé]e|th[eé][aâ]tre)\b", re.I)
# A person who receives or signs: the place word before it no longer explains the name.
_TO_SOMEONE = re.compile(r"(?:\bà|\bau profit d[e']|\bau b[eé]n[eé]fice d[e']|\bpar|\bentre|\bavec|\bchez|\bpour)\s", re.I)
_SEGMENT = re.compile(r"\s[-–—]\s|[.;:()]\s")
# A property company is often a family's, under a name that can point to it.
_PROPERTY_COMPANY = re.compile(r"\bS\.?C\.?I\.?(?![\w.])|\bSCCV\b|\b(?i:soci[eé]t[eé]s? civiles?)\b")
_TOKEN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ'’-]+")
MIN_FIRST_NAME_COUNT = 20


def plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", s))


def first_names(values: Iterable[str]) -> set[str]:
    """First names borne often enough (from the national list of municipal councillors) to be read as one."""
    return {n for n, c in Counter(plain(v) for v in values).items() if c >= MIN_FIRST_NAME_COUNT and len(n) > 2} - {"france"}  # « CELLNEX France »


def _capital(token: str) -> bool:
    return len(token) > 1 and token[0].isupper()


class Detector:
    def __init__(self, officials: Iterable[tuple[str, str]] = (), firsts: set[str] = frozenset()):
        """`officials`: (first name, surname) pairs."""
        self.full = {f for p, n in officials if plain(p) and plain(n)
                     for f in (f"{plain(p)} {plain(n)}", f"{plain(n)} {plain(p)}")}
        self.firsts = firsts

    def reason(self, text: str) -> str | None:
        """« civility », « official », « first-name », « property-company » (in doubt) or None."""
        if CIVILITY.search(text):
            return "civility"
        padded = f" {plain(text)} "
        if any(f" {f} " in padded for f in self.full):
            return "official"
        for segment in _SEGMENT.split(text):
            tokens = list(_TOKEN.finditer(segment))
            for i, m in enumerate(tokens):
                word = m.group()
                if not _capital(word) or plain(word) not in self.firsts:
                    continue
                after = i + 1 < len(tokens) and _capital(tokens[i + 1].group())
                before = i > 0 and tokens[i - 1].group().isupper() and len(tokens[i - 1].group()) > 2
                if not (after or before):
                    continue
                head = segment[: m.start()]
                places = list(_PLACE.finditer(head))
                if not places or _TO_SOMEONE.search(head[places[-1].end():]):
                    return "first-name"
        return "property-company" if _PROPERTY_COMPANY.search(text) else None
