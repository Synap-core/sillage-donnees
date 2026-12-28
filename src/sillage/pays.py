"""`sillage pays`: « le pays en quelques chiffres » → out/pays/pays.json (contract/pays.ts).

Ten official Eurostat series for France, Germany, Italy, Spain, the Netherlands and the EU aggregate (EU27_2020), from
the first published period to the last, read from the snapshots of the `eurostat-pays-*` sources (`sillage collect pays`).
Values are kept as published: no rounding, no filling, no conversion, Eurostat's flags kept. A value Eurostat does not
publish stays missing (`null`). Sillage does not say which direction is good, ranks nothing, forecasts nothing.

The file is written only if every check passes (`verify`): values in the range declared per indicator, latest period
recent enough for its frequency, every country present, no period skipped, no flag without a meaning, size, contract.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import models_pays as m
from .check import FORBIDDEN_WORDS
from .collectors.eurostat import jsonstat_rows
from .config import OUT
from .manifest import load_sources
from .snapshot import now_iso, require

FILE = OUT / "pays" / "pays.json"
MAX_BYTES = 1_500_000
Result = tuple[str, bool, str]

COUNTRIES = {"FR": "France", "DE": "Allemagne", "IT": "Italie", "ES": "Espagne", "NL": "Pays-Bas",
             "EU27_2020": "Union européenne (27 pays)"}
EU = "EU27_2020"
FLAGS = {"p": "provisoire", "e": "estimé", "b": "rupture de série", "d": "définition différente",
         "f": "prévision", "u": "faible fiabilité", "c": "confidentiel", "s": "estimation d'Eurostat",
         "n": "non significatif", "r": "révisé", "i": "voir les notes d'Eurostat", "z": "sans objet"}
# Days between the end of a period and now beyond which the latest value of a series is too old for its frequency.
MAX_AGE_DAYS = {"mensuelle": 120, "trimestrielle": 330, "annuelle": 640}


@dataclass(frozen=True)
class Indicator:
    id: str
    source: str  # key of sources.yaml
    question: str
    definition: str
    unit: str
    frequency: str
    dims: dict  # the other dimensions of the dataset, fixed (geo and time excluded)
    lo: float  # plausible range of a value, declared here and checked on every run
    hi: float
    by_geo: dict = field(default_factory=dict)  # dimension values that differ for a country (geo → dims)


INDICATORS = [
    Indicator(
        "croissance", "eurostat-pays-croissance",
        "L'économie du pays produit-elle plus qu'il y a un an ?",
        "Variation du produit intérieur brut (PIB), en volume, d'un trimestre par rapport au même trimestre un an plus tôt.",
        "% sur un an", "trimestrielle", {"unit": "CLV_PCH_SM", "s_adj": "SCA", "na_item": "B1GQ"}, -25, 25),
    Indicator(
        "chomage", "eurostat-pays-chomage",
        "Quelle part des personnes qui veulent travailler n'a pas d'emploi ?",
        "Part des personnes sans emploi, disponibles et en recherche active (définition du Bureau international du travail) "
        "dans la population active, corrigée des variations saisonnières.",
        "% de la population active", "mensuelle", {"s_adj": "SA", "unit": "PC_ACT", "age": "TOTAL", "sex": "T"}, 0, 30),
    Indicator(
        "emploi", "eurostat-pays-emploi",
        "Quelle part des 20-64 ans a un emploi ?",
        "Part des personnes de 20 à 64 ans qui ont un emploi, dans l'ensemble des personnes de cet âge.",
        "% des 20-64 ans", "annuelle", {"unit": "PC", "citizen": "TOTAL", "sex": "T", "age": "Y20-64"}, 50, 90),
    Indicator(
        "inflation", "eurostat-pays-inflation",
        "De combien les prix ont-ils augmenté en un an ?",
        "Variation sur douze mois de l'indice des prix à la consommation harmonisé (IPCH), tous produits et services.",
        "% sur un an", "mensuelle", {"unit": "RCH_A", "coicop18": "TOTAL"}, -5, 25),
    Indicator(
        "revenu", "eurostat-pays-revenu",
        "Le revenu des ménages permet-il d'acheter plus qu'en 2008 ?",
        "Revenu disponible brut des ménages par habitant, corrigé de l'évolution des prix, en indice (base 100 en 2008).",
        "indice (2008 = 100)", "annuelle",
        {"unit": "CP_MNAC", "direct": "PAID", "na_item": "B6G_R_HAB_2008", "sector": "S14_S15"}, 70, 140),
    Indicator(
        "logement", "eurostat-pays-logement",
        "Les logements sont-ils devenus plus chers que les autres biens et services ?",
        "Prix des logements, neufs et anciens, rapporté à l'évolution générale des prix de la consommation, en indice (base 100 en 2015).",
        "indice (2015 = 100)", "trimestrielle", {"unit": "I15_Q"}, 50, 250),
    Indicator(
        "dette", "eurostat-pays-dette",
        "Combien les administrations publiques doivent-elles, par rapport à ce que le pays produit en un an ?",
        "Dette brute de l'ensemble des administrations publiques (État, collectivités locales, sécurité sociale), en part du PIB.",
        "% du PIB", "trimestrielle", {"na_item": "GD", "sector": "S13", "unit": "PC_GDP"}, 20, 200),
    Indicator(
        "deficit", "eurostat-pays-deficit",
        "Les administrations publiques dépensent-elles plus qu'elles ne reçoivent en un an ?",
        "Solde annuel de l'ensemble des administrations publiques (recettes moins dépenses), en part du PIB : "
        "négatif pour un déficit, positif pour un excédent.",
        "% du PIB", "annuelle", {"unit": "PC_GDP", "sector": "S13", "na_item": "B9"}, -20, 10),
    Indicator(
        "pauvrete", "eurostat-pays-pauvrete",
        "Combien de personnes vivent avec un faible revenu ou dans de fortes privations ?",
        "Part de la population qui a un revenu sous le seuil de pauvreté (60 % du revenu médian), ou subit une privation "
        "matérielle et sociale sévère, ou vit dans un ménage où les adultes travaillent très peu.",
        "% de la population", "annuelle", {"unit": "PC", "age": "TOTAL", "sex": "T"}, 5, 45),
    Indicator(
        "compte-courant", "eurostat-pays-compte-courant",
        "Le pays reçoit-il plus d'argent du reste du monde qu'il ne lui en verse ?",
        "Solde de toutes les transactions courantes avec le reste du monde (biens, services, revenus), en part du PIB : "
        "positif pour un excédent, négatif pour un déficit.",
        "% du PIB", "annuelle",
        {"unit": "PC_GDP", "bop_item": "CA", "sector10": "S1", "sectpart": "S1", "stk_flow": "BAL", "s_adj": "NSA",
         "partner": "WRL_REST"}, -15, 15, {EU: {"partner": "EXT_EU27_2020"}}),
]


# ─── Periods ───────────────────────────────────────────────────────────────────

_PERIOD = re.compile(r"^(\d{4})(?:-Q([1-4])|-(0[1-9]|1[0-2]))?$")


def frequency_of(period: str) -> str:
    hit = _PERIOD.match(period)
    if not hit:
        raise ValueError(f"unreadable period {period!r}")
    return "trimestrielle" if hit[2] else "mensuelle" if hit[3] else "annuelle"


def shift(period: str, n: int) -> str:
    """The period `n` steps later (earlier if negative), same frequency."""
    y, q, mo = _PERIOD.match(period).groups()
    if q:
        i = int(y) * 4 + int(q) - 1 + n
        return f"{i // 4}-Q{i % 4 + 1}"
    if mo:
        i = int(y) * 12 + int(mo) - 1 + n
        return f"{i // 12}-{i % 12 + 1:02d}"
    return str(int(y) + n)


def a_year_before(period: str) -> str:
    return shift(period, -{"mensuelle": 12, "trimestrielle": 4, "annuelle": 1}[frequency_of(period)])


def end_of(period: str) -> dt.date:
    y, q, mo = _PERIOD.match(period).groups()
    month = 3 * int(q) if q else int(mo) if mo else 12
    nxt = dt.date(int(y) + month // 12, month % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def periods(first: str, last: str) -> list[str]:
    out = [first]
    while out[-1] != last:
        out.append(shift(out[-1], 1))
        if len(out) > 5000:
            raise ValueError(f"{first}..{last}: not a range")
    return out


# ─── Derivation ────────────────────────────────────────────────────────────────

def _series(rows: list[dict], spec: Indicator) -> dict[str, dict[str, tuple[float, str | None]]]:
    """{geo: {period: (value, flag)}} of the rows that are this indicator's series."""
    out: dict[str, dict[str, tuple[float, str | None]]] = {g: {} for g in COUNTRIES}
    for r in rows:
        geo = r["geo"]
        want = spec.dims | spec.by_geo.get(geo, {})
        if geo not in out or any(r.get(k) != v for k, v in want.items()):
            continue
        if r["time"] in out[geo]:
            raise ValueError(f"{spec.id} {geo} {r['time']}: two values for the same period (a dimension is not fixed)")
        out[geo][r["time"]] = (r["value"], r["status"])
    return out


def _points(obs: dict[str, tuple[float, str | None]]) -> list[list]:
    """One point per period from the first to the last published value; an unpublished period stays null."""
    if not obs:
        return []
    return [[p, *(obs[p] if p in obs else (None, None))] for p in periods(min(obs), max(obs))]


def _value(obs: dict[str, tuple[float, str | None]], period: str) -> dict | None:
    if period not in obs:
        return None
    value, flag = obs[period]
    return {"period": period, "value": value, "flag": flag}


def indicator(spec: Indicator, rows: list[dict], manifest) -> dict:
    src = load_sources()[spec.source]
    by_geo = _series(rows, spec)
    latest, before, series = {}, {}, {}
    for geo in COUNTRIES:
        obs = by_geo[geo]
        last = max(obs) if obs else None
        latest[geo] = _value(obs, last) if last else None
        before[geo] = _value(obs, a_year_before(last)) if last else None
        series[geo] = _points(obs)
    starts = ", ".join(f"{g} {min(o)}" for g, o in by_geo.items() if o)
    flagged = {c: {g: n for g, o in by_geo.items() if (n := sum(c in (f or "") for _, f in o.values()))} for c in FLAGS}
    marked = "; ".join(f"{FLAGS[c]} : " + ", ".join(f"{g} {n}" for g, n in per.items()) for c, per in flagged.items() if per)
    return {
        "id": spec.id, "question": spec.question, "definition": spec.definition, "unit": spec.unit, "goodDirection": None,
        "frequency": spec.frequency, "latest": latest, "previousYear": before, "series": series,
        "source": {"dataset": src.fetch["dataset"], "label": src.name, "date": manifest.lastUpdated or manifest.fetchedAt[:10],
                   "licence": src.licence, "url": src.url},
        "limits": [*src.limits, f"Première période publiée par Eurostat : {starts}.",
                   *([f"Valeurs qu'Eurostat signale par un drapeau (nombre de valeurs) : {marked}."] if marked else [])],
    }


def _stamp(updated: str) -> str:
    """Eurostat's `2026-12-23T11:00:00+0100` as a UTC instant."""
    t = dt.datetime.strptime(updated, "%Y-%m-%dT%H:%M:%S%z").astimezone(dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def derive(rows_by_source: dict[str, list[dict]], manifests: dict, generated_at: str | None = None) -> dict:
    items = [indicator(s, rows_by_source[s.source], manifests[s.source]) for s in INDICATORS]
    stamps = [_stamp(manifests[s.source].extra["updated"]) for s in INDICATORS]
    series = [p for i in items for p in i["series"].values() if any(v is not None for _, v, _ in p)]
    return {
        "version": m.PAYS_VERSION,
        "generatedAt": generated_at or max(stamps),
        "countries": [{"code": c, "name": n} for c, n in COUNTRIES.items()],
        "flags": [{"code": c, "label": n} for c, n in FLAGS.items()],
        "coverage": {"indicators": len(items), "series": len(series),
                     "points": sum(v is not None for p in series for _, v, _ in p)},
        "indicators": items,
    }


def dump(doc: dict) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


# ─── Checks ────────────────────────────────────────────────────────────────────

def _texts(doc):
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k not in ("url", "series"):
                yield from _texts(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from _texts(v)
    elif isinstance(doc, str):
        yield doc


def verify(body: bytes, today: dt.date | None = None) -> list[Result]:
    """Every check on the bytes to be written or published: a failing one stops the run."""
    today = today or dt.date.today()
    out: list[Result] = [("pays:taille", len(body) <= MAX_BYTES, f"{len(body)} octets (maximum {MAX_BYTES})")]
    try:
        doc = json.loads(body)
        page = m.PaysFile.model_validate(doc)
    except ValueError as exc:
        return [*out, ("pays:contrat", False, str(exc)[:300])]
    out.append(("pays:contrat", page.version == m.PAYS_VERSION, f"contract/pays.ts v{m.PAYS_VERSION}"))
    bad = [t for t in _texts(doc) if FORBIDDEN_WORDS.search(t)]
    out.append(("pays:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    ids = [i.id for i in page.indicators]
    out.append(("pays:indicateurs", ids == [s.id for s in INDICATORS], f"{len(ids)} indicateurs : {', '.join(ids)}"))
    specs = {s.id: s for s in INDICATORS}
    for ind in page.indicators:
        spec, name = specs.get(ind.id), f"pays:{ind.id}"
        if spec is None:
            continue
        points = {g: ind.series.get(g, []) for g in COUNTRIES}
        absent = [g for g, p in points.items() if not any(v is not None for _, v, _ in p)]
        out.append((f"{name}:pays", not absent and "FR" in ind.series,
                    "France et les cinq autres séries présentes" if not absent else f"série(s) sans valeur : {absent}"))
        outside = [(g, p, v) for g, pts in points.items() for p, v, _ in pts if v is not None and not spec.lo <= v <= spec.hi]
        out.append((f"{name}:plage", not outside, f"valeurs dans [{spec.lo}, {spec.hi}]" if not outside
                    else f"{len(outside)} hors plage [{spec.lo}, {spec.hi}], p. ex. {outside[:3]}"))
        old = [(g, ind.latest[g].period) for g in COUNTRIES if ind.latest.get(g)
               and (today - end_of(ind.latest[g].period)).days > MAX_AGE_DAYS[ind.frequency]]
        late = {g: v.period for g, v in ind.latest.items() if v}
        out.append((f"{name}:fraicheur", not old, f"dernières périodes {late}" if not old
                    else f"trop anciennes pour une série {ind.frequency} (plus de {MAX_AGE_DAYS[ind.frequency]} jours) : {old}"))
        problems = _gaps(ind, points)
        out.append((f"{name}:trous", not problems, "aucune période sautée" if not problems else "; ".join(problems[:4])))
        unknown = sorted({c for pts in points.values() for _, _, f in pts if f for c in f if c not in FLAGS})
        out.append((f"{name}:drapeaux", not unknown, "drapeaux connus" if not unknown else f"drapeaux sans sens : {unknown}"))
        out.append((f"{name}:direction", ind.goodDirection is None and ind.frequency == spec.frequency, "aucun jugement"))
    return out


def _gaps(ind: m.PaysIndicator, points: dict[str, list]) -> list[str]:
    """A period skipped in a series, a first or last point that is null, a missing value in France: all refused.

    A value Eurostat does not publish may stay null inside another country's series (it is shown as missing), never
    in France's, and never silently: the period must be in the list.
    """
    out = []
    for g, pts in points.items():
        if not pts:
            continue
        names = [p for p, _, _ in pts]
        if names != periods(names[0], names[-1]):
            out.append(f"{g}: périodes sautées")
        if pts[0][1] is None or pts[-1][1] is None:
            out.append(f"{g}: série qui commence ou finit par une valeur absente")
        if g == "FR" and any(v is None for _, v, _ in pts):
            out.append(f"FR: {sum(v is None for _, v, _ in pts)} valeur(s) absente(s) dans la série")
        if {frequency_of(p) for p in names} != {ind.frequency}:
            out.append(f"{g}: périodes qui ne sont pas {ind.frequency}s")
    return out


def run(dest: Path | None = None) -> list[Result]:
    """Derive from the latest snapshots and write `dest`, only if every check passes."""
    rows, mans = {}, {}
    for spec in INDICATORS:
        path, mans[spec.source] = require(spec.source)
        doc = json.loads(path.read_bytes())
        raw = load_sources()[spec.source].raw
        missing = [d for d in raw["expected_dims"] if d not in doc["id"]] + [
            f"{d}={c}" for d, codes in raw["expected_codes"].items() for c in codes
            if c not in doc["dimension"].get(d, {}).get("category", {}).get("index", {})]
        if missing:
            return [(f"pays:schema:{spec.source}", False, f"manquants : {missing}")]
        rows[spec.source] = list(jsonstat_rows(doc))
    body = dump(derive(rows, mans))
    results = verify(body)
    if all(ok for _, ok, _ in results):
        (dest or FILE).parent.mkdir(parents=True, exist_ok=True)
        (dest or FILE).write_bytes(body)
    return results
