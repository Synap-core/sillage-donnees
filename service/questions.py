"""The questions a visitor may ask: named filters turned into fixed SQL with bound values. Never a visitor's own SQL."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Mapping

PAGE = 20
MAX_PAGE = 100       # rows per page
MAX_OFFSET = 10_000  # deeper than that, a filter is the right tool
SORTS = {"date": "notified DESC, buyer_siret, id, holder_siren NULLS LAST",
         "montant": "amount DESC NULLS LAST, notified DESC, buyer_siret, id, holder_siren NULLS LAST"}
# What a declared amount is. « plafond » and « aberrant » are never in a total.
AMOUNTS = {"declare": "declared", "plafond": "ceiling", "aberrant": "aberrant"}
GROUPS = {
    "annee": ("year", "year"),
    "departement": ("buyer_dept", "buyer_dept"),
    "acheteur": ("buyer_siren", "mode(buyer_name)"),
    "titulaire": ("holder_siren", "mode(holder_name)"),
    "domaine": ("left(cpv, 2)", "left(cpv, 2)"),
    "procedure": ("procedure", "procedure"),
}
FILTERS = ("q", "acheteur", "titulaire", "departement", "domaine", "annee", "du", "au", "min", "max", "montant", "a_verifier", "offre_unique")
FIELDS = ("id, buyer_siret, buyer_siren, buyer_name, buyer_dept, holder_siren, holder_name, holder_status, object, object_withheld, "
          "amount, quality, reason, doubt, notice_id, cpv, procedure, nature, offers, notified")


class Bad(ValueError):
    """A question that cannot be read: said to the visitor, in French."""


def fold(text: str) -> list[str]:
    """The words of a text, cut exactly as data.FOLD cuts the file's: accents off, anything else than a-z 0-9 is a blank."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).lower()
    return re.findall(r"[a-z0-9]+", plain)


def _digits(value: str, sizes: tuple[int, ...], name: str) -> str:
    v = re.sub(r"\s", "", value)
    if not (v.isascii() and v.isdigit() and len(v) in sizes):
        raise Bad(f"{name} : {' ou '.join(map(str, sizes))} chiffres attendus")
    return v


def _number(value: str, name: str) -> float:
    v = re.sub(r"\s", "", value).replace(",", ".")
    if not re.fullmatch(r"\d{1,15}(\.\d{1,2})?", v):
        raise Bad(f"{name} : un montant en euros attendu")
    return float(v)


def _day(value: str, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise Bad(f"{name} : une date AAAA-MM-JJ attendue") from None


def _int(p: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = p.get(name)
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 6 and low <= int(raw) <= high):
        raise Bad(f"{name} : un nombre de {low} à {high} attendu")
    return int(raw)


def where(p: Mapping[str, str]) -> tuple[str, list]:
    """The filters as « AND »ed conditions and their values."""
    sql: list[str] = ["true"]
    values: list = []

    def add(condition: str, *v) -> None:
        sql.append(condition)
        values.extend(v)

    if q := p.get("q", "").strip():
        if len(q) > 200:
            raise Bad("q : 200 caractères au plus")
        words = list(dict.fromkeys(fold(q)))[:8]
        if not words or max(map(len, words)) < 2:
            raise Bad("q : au moins un mot de deux lettres")
        for w in words:  # each word starts a word of the title, of the buyer's or of the company's name
            add("contains(' ' || words, ?)", f" {w}")
    if v := p.get("acheteur"):
        d = _digits(v, (9, 14), "acheteur")
        add("buyer_siret = ?" if len(d) == 14 else "buyer_siren = ?", d)
    if v := p.get("titulaire"):
        add("holder_siren = ?", _digits(v, (9,), "titulaire"))
    if v := p.get("departement"):
        if not re.fullmatch(r"\d{2,3}|2[ABab]", v):
            raise Bad("departement : un code comme 33, 2A ou 974 attendu")
        add("buyer_dept = ?", v.upper())
    if v := p.get("domaine"):
        if not re.fullmatch(r"\d{2,8}", v):
            raise Bad("domaine : 2 à 8 chiffres d'un code CPV attendus")
        add("starts_with(cpv, ?)", v)
    if p.get("annee"):
        add("year = ?", _int(p, "annee", 0, 2000, 2100))
    if v := p.get("du"):
        add("notified >= ?", _day(v, "du"))
    if v := p.get("au"):
        add("notified <= ?", _day(v, "au"))
    if v := p.get("min"):
        add("amount >= ?", _number(v, "min"))
    if v := p.get("max"):
        add("amount <= ?", _number(v, "max"))
    if v := p.get("montant"):
        if v not in AMOUNTS:
            raise Bad(f"montant : {', '.join(AMOUNTS)}")
        add("quality = ?", AMOUNTS[v])
    for name, condition in (("a_verifier", "doubt IS NOT NULL"), ("offre_unique", "offers = 1")):
        if v := p.get(name):
            if v != "oui":
                raise Bad(f"{name} : oui, ou rien")
            add(condition)
    return " AND ".join(sql), values


def known(p: Mapping[str, str], *more: str) -> None:
    """A misspelt filter must not answer the whole file."""
    unknown = sorted(set(p) - set(FILTERS) - set(more))
    if unknown:
        raise Bad(f"paramètre inconnu : {', '.join(x[:30] for x in unknown[:5])}. Connus : {', '.join((*FILTERS, *more))}")


TOTALS = ("count(*) AS lignes, count(DISTINCT (id, buyer_siret)) AS contrats, "
          "coalesce(sum(amount) FILTER (quality = 'declared'), 0) AS total_declare")


def search(p: Mapping[str, str]) -> tuple[tuple[str, list], tuple[str, list], int, int]:
    known(p, "tri", "page", "taille")
    condition, values = where(p)
    sort = p.get("tri") or ("montant" if p.get("tri") is None and p.get("min") else "date")
    if sort not in SORTS:
        raise Bad(f"tri : {', '.join(SORTS)}")
    size = _int(p, "taille", PAGE, 1, MAX_PAGE)
    page = _int(p, "page", 1, 1, 100_000)
    if (page - 1) * size > MAX_OFFSET:
        raise Bad(f"page : au-delà de {MAX_OFFSET} lignes, ajoutez un filtre")
    rows = f"SELECT {FIELDS} FROM contrats WHERE {condition} ORDER BY {SORTS[sort]} LIMIT {size} OFFSET {(page - 1) * size}"
    return (rows, values), (f"SELECT {TOTALS} FROM contrats WHERE {condition}", values), page, size


def count(p: Mapping[str, str]) -> tuple[str, list, str]:
    known(p, "par", "taille")
    by = p.get("par", "annee")
    if by not in GROUPS:
        raise Bad(f"par : {', '.join(GROUPS)}")
    condition, values = where(p)
    key, name = GROUPS[by]
    order = "cle DESC" if by == "annee" else "total_declare DESC, cle"
    return (f"SELECT {key} AS cle, {name} AS nom, {TOTALS} FROM contrats WHERE {condition} AND {key} IS NOT NULL "
            f"GROUP BY {key} ORDER BY {order} LIMIT {_int(p, 'taille', PAGE, 1, MAX_PAGE)}", values, by)


def one(buyer: str, contract: str) -> tuple[str, list]:
    if len(contract) > 100:
        raise Bad("identifiant trop long")
    return (f"SELECT {FIELDS} FROM contrats WHERE id = ? AND buyer_siret = ? ORDER BY holder_siren NULLS LAST LIMIT 200",
            [contract, _digits(buyer, (14,), "acheteur")])
