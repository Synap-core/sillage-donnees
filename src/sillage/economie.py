"""`sillage economie`: the two Eurostat sources of Sillage Économie → out/economie/economie.json.

Flows, series, recessions and data tests, each with a stable key the pod sync uses as its external id. Pure
functions over flat rows: no warehouse, no other source. The rules reproduce what was loaded by hand in
November and December 2026 (tests/test_economie.py holds that baseline):

- quarterly contribution of a component: its change over the previous quarter's GDP, in points;
- recession: at least two consecutive quarters of falling GDP in volume;
- a component's contribution to a recession: the sum of its quarterly contributions as published (2 decimals), so
  a reader can add up the series and find the episode's figure.
"""

from __future__ import annotations

import calendar
import json
from pathlib import Path

from .collectors.eurostat import jsonstat_rows
from .config import OUT
from .manifest import load_sources
from .snapshot import now_iso, require

METHOD_VERSION = 1
QUARTERLY, ANNUAL = "eurostat-namq-10-gdp", "eurostat-nasa-nf-tr"
FILE = OUT / "economie" / "economie.json"
FIRST_FLOW_YEAR = 2025  # the first year loaded in the pod; later years are added beside it, never over it

COUNTRIES = {"FR": "France", "DE": "Allemagne", "IT": "Italie", "ES": "Espagne", "NL": "Pays-Bas"}
MARKET = "marché"
ACTORS = {"S11": "Sociétés non fin.", "S12": "Sociétés fin.", "S13": "Administrations", "S14": "Ménages",
          "S15": "ISBLSM", "S2": "Reste du monde", MARKET: "Marché"}
DOMESTIC = ["S11", "S12", "S13", "S14", "S15"]

# (label in the series title, key in an episode's `contributions`, Eurostat item, sign)
COMPONENTS = [
    ("consommation des ménages", "P31_S14_S15", 1),
    ("consommation publique", "P3_S13", 1),
    ("investissement (FBCF)", "P51G", 1),
    ("exportations", "P6", 1),
    ("importations", "P7", -1),
]
INVESTMENT, NET_TRADE = "investissement (FBCF)", "commerce extérieur net"

# label, operation, family, allocation, [(from, to)], side whose account is read
_FLOWS = [
    ("Consommation finale", "P3", "dépense de consommation", "publiée", [(s, MARKET) for s in ("S13", "S14", "S15")], "PAID"),
    ("Formation brute de capital", "P5G", "investissement", "publiée", [(s, MARKET) for s in DOMESTIC], "PAID"),
    ("Exportations", "P6", "commerce extérieur", "publiée", [("S2", MARKET)], "PAID"),
    ("Importations", "P7", "commerce extérieur", "publiée", [(MARKET, "S2")], "RECV"),
    ("Valeur ajoutée brute créée", "B1G", "valeur ajoutée", "publiée", [(MARKET, s) for s in DOMESTIC], "RECV"),
    ("TVA", "D211", "impôts", "publiée", [(MARKET, "S13")], "RECV"),
    ("Autres impôts sur les produits", "D21_HORS_TVA", "impôts", "publiée", [(MARKET, "S13")], "RECV"),
    ("Impôts sur les produits versés à l'UE", "D21", "impôts", "publiée", [(MARKET, "S2")], "RECV"),
    ("Subventions sur les produits", "D31", "subventions", "publiée", [("S13", MARKET), ("S2", MARKET)], "PAID"),
    ("Rémunération des salariés", "D1", "revenus du travail", "déduite",
     [(s, "S14") for s in ("S11", "S12", "S13", "S15", "S2")], "PAID"),
    ("Autres impôts sur la production", "D29", "impôts", "déduite", [(s, "S13") for s in ("S11", "S12", "S14", "S15")], "PAID"),
    ("Autres subventions sur la production", "D39", "subventions", "estimée", [("S13", s) for s in ("S11", "S14", "S15")], "RECV"),
    ("Impôts sur le revenu et le patrimoine", "D5", "impôts", "déduite", [(s, "S13") for s in ("S11", "S12", "S14", "S2")], "PAID"),
    ("Cotisations sociales", "D61", "cotisations sociales", "déduite", [("S14", s) for s in ("S11", "S12", "S13", "S2")], "RECV"),
    ("Prestations sociales en espèces", "D62", "prestations sociales", "déduite",
     [(s, "S14") for s in ("S11", "S12", "S13", "S15", "S2")], "PAID"),
    ("Transferts sociaux en nature", "D63", "prestations sociales", "déduite", [("S13", "S14"), ("S15", "S14")], "PAID"),
]

# label, item, direction shown, account side, sectors
_ALL = [*DOMESTIC, "S2"]
_SERIES = [
    ("Autres transferts courants (reçu)", "D7", "reçu", "RECV", _ALL),
    ("Autres transferts courants (versé)", "D7", "versé", "PAID", _ALL),
    ("Dividendes et revenus distribués (reçu)", "D42", "reçu", "RECV", ["S11", "S12", "S13", "S14", "S2"]),
    ("Dividendes et revenus distribués (versé)", "D42", "versé", "PAID", ["S11", "S12", "S2"]),
    ("Intérêts (reçu)", "D41", "reçu", "RECV", _ALL),
    ("Intérêts (versé)", "D41", "versé", "PAID", _ALL),
    ("Investissement (FBCF)", "P51G", "versé", "PAID", DOMESTIC),
    ("Capacité (+) ou besoin (−) de financement", "B9", "solde", "PAID", _ALL),
    ("Épargne brute", "B8G", "solde", "PAID", DOMESTIC),
    ("Revenu disponible brut", "B6G", "solde", "PAID", DOMESTIC),
]

# Titles a plain "Récession de <years>" would lose. Key: country and first quarter.
_NAMED = {("FR", "2019-Q4"): "Récession du Covid (2019-2020)"}


def _r(x: float, n: int) -> float:
    return round(x, n) + 0.0  # + 0.0: never "-0.0"


def _quarters(first: str, last: str) -> list[str]:
    y, q = int(first[:4]), int(first[-1])
    out = [first]
    while out[-1] != last:
        y, q = (y, q + 1) if q < 4 else (y + 1, 1)
        out.append(f"{y}-Q{q}")
    return out


# ─── Annual sector accounts ────────────────────────────────────────────────────

class Accounts:
    """nasa_10_nf_tr rows of one country, in Md€."""

    def __init__(self, rows: list[dict], geo: str):
        self.geo = geo
        self._v = {(r["na_item"], r["sector"], r["direct"], r["time"]): (r["value"] / 1000, r["status"])
                   for r in rows if r["geo"] == geo}
        self.years = sorted({k[3] for k in self._v})

    def value(self, item: str, sector: str, side: str, year: str) -> float:
        try:
            if item == "D21_HORS_TVA":
                return self._v["D21", sector, side, year][0] - self._v["D211", sector, side, year][0]
            return self._v[item, sector, side, year][0]
        except KeyError:
            raise KeyError(f"nasa_10_nf_tr {self.geo} {year}: no value for {item} {sector} {side}") from None

    def provisional(self, year: str) -> bool:
        return self._v["B1GQ", "S1", "PAID", year][1] == "p"


def flows(acc: Accounts, first_year: int = FIRST_FLOW_YEAR) -> list[dict]:
    out = []
    for year in (y for y in acc.years if int(y) >= first_year):
        status = "provisoire" if acc.provisional(year) else "observé"
        for label, op, family, allocation, pairs, side in _FLOWS:
            for a, b in pairs:
                ref = (f"Eurostat nasa_10_nf_tr geo={acc.geo} time={year}, D21 reçu par S13 moins D211"
                       if op == "D21_HORS_TVA" else f"Eurostat nasa_10_nf_tr geo={acc.geo} time={year} na_item={op}")
                out.append({
                    "key": f"{acc.geo}:{year}:{op}:{a}:{b}", "country": acc.geo, "from": a, "to": b,
                    "title": f"{label} : {ACTORS[a]} → {ACTORS[b]}, {year}", "operationCode": op, "family": family,
                    "allocation": allocation, "period": year, "valueStatus": status, "sourceRef": ref,
                    "amount": _r(acc.value(op, a if side == "PAID" else b, side, year), 1),
                })
    return out


def annual_series(acc: Accounts) -> list[dict]:
    def one(label, item, direction, side, sector, actor):
        return {
            "key": f"{acc.geo}:nasa_10_nf_tr:{item}:{sector}:{side}", "source": ANNUAL, "country": acc.geo,
            "actor": actor, "title": f"{label} : {ACTORS[actor] if actor else COUNTRIES[acc.geo]}", "indicator": label,
            "direction": direction, "unit": "Md€ courants", "frequency": "annuelle", "lastPeriod": acc.years[-1],
            "sourceCode": f"nasa_10_nf_tr {item} {sector} {side}",
            "observations": {y: _r(acc.value(item, sector, side, y), 1) for y in acc.years},
        }

    return [one("PIB aux prix courants", "B1GQ", "solde", "PAID", "S1", None)] + [
        one(label, item, direction, side, s, s) for label, item, direction, side, sectors in _SERIES for s in sectors]


# ─── Quarterly growth, recessions, tests ───────────────────────────────────────

class Growth:
    """namq_10_gdp rows of one country: unrounded growth and contributions per quarter, in points."""

    def __init__(self, rows: list[dict], geo: str):
        self.geo = geo
        v = {(r["na_item"], r["time"]): r["value"] for r in rows if r["geo"] == geo}
        items = ["B1GQ", *(i for _, i, _ in COMPONENTS)]
        have = {t for _, t in v if all((i, t) in v for i in items)}
        if not have:
            raise ValueError(f"namq_10_gdp: no complete quarter for {geo}")
        self.quarters = _quarters(min(have), max(have))
        if missing := [t for t in self.quarters if t not in have]:
            raise ValueError(f"namq_10_gdp {geo}: quarters missing or incomplete {missing[:5]}")
        self._v = v
        pairs = list(zip(self.quarters, self.quarters[1:]))
        self.gdp = {t: 100 * (v["B1GQ", t] / v["B1GQ", p] - 1) for p, t in pairs}
        self.parts = {label: {t: sign * 100 * (v[i, t] - v[i, p]) / v["B1GQ", p] for p, t in pairs}
                      for label, i, sign in COMPONENTS}

    def change(self, start: str, end: str) -> float:
        """GDP from the quarter before `start` (the peak) to `end` (the trough), in %."""
        peak = self.quarters[self.quarters.index(start) - 1]
        return 100 * (self._v["B1GQ", end] / self._v["B1GQ", peak] - 1)

    def recessions(self) -> list[tuple[str, str]]:
        out, run = [], []
        for t in [*self.gdp, None]:
            if t is not None and self.gdp[t] < 0:
                run.append(t)
                continue
            if len(run) >= 2:
                out.append((run[0], run[-1]))
            run = []
        return out


def quarterly_series(g: Growth) -> list[dict]:
    name = COUNTRIES[g.geo]
    gap = {t: _r(g.gdp[t], 2) - sum(_r(p[t], 2) for p in g.parts.values()) for t in g.gdp}  # as published: adds up
    rows = [("Croissance du PIB en volume", "B1GQ", "% par trimestre", g.gdp)]
    rows += [(f"Contribution à la croissance, {label}", item, "points de PIB", g.parts[label]) for label, item, _ in COMPONENTS]
    rows.append(("Contribution à la croissance, stocks et écart de chaînage", "RESIDU", "points de PIB", gap))
    return [{
        "key": f"{g.geo}:namq_10_gdp:{item}", "source": QUARTERLY, "country": g.geo, "actor": None,
        "title": f"{label} : {name}", "indicator": label, "direction": "solde", "unit": unit, "frequency": "trimestrielle",
        "lastPeriod": g.quarters[-1], "sourceCode": "namq_10_gdp CLV10_MEUR SCA (calcul Sillage)",
        "observations": {t: _r(x, 2) for t, x in obs.items()},
    } for label, item, unit, obs in rows]


def _day(quarter: str, last: bool) -> str:
    y, m = int(quarter[:4]), 3 * int(quarter[-1])
    return f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}" if last else f"{y}-{m - 2:02d}-01"


def episodes(g: Growth) -> list[dict]:
    out = []
    for start, end in g.recessions():
        span = _quarters(start, end)
        parts = {label: sum(_r(p[t], 2) for t in span) for label, p in g.parts.items()}
        parts[NET_TRADE] = parts["exportations"] + parts["importations"]
        parts = {k: _r(x, 2) for k, x in parts.items()}
        change = _r(g.change(start, end), 2)
        years = start[:4] if start[:4] == end[:4] else f"{start[:4]}-{end[:4]}"
        title = _NAMED.get((g.geo, start), f"Récession de {years}") + ("" if g.geo == "FR" else f" : {COUNTRIES[g.geo]}")
        table = "\n".join(f"| {k} | {x:+.2f} |" for k, x in parts.items())
        out.append({
            "key": f"{g.geo}:{start}", "country": g.geo, "title": title, "startPeriod": start, "endPeriod": end,
            "startDate": _day(start, False), "endDate": _day(end, True), "gdpChange": change, "contributions": parts,
            "ongoing": end == g.quarters[-1],
            "content": (
                f"**{start} → {end}** ({len(span)} trimestres de baisse) · PIB {change:.2f} % du pic au creux.\n\n"
                f"| Composante | Contribution cumulée (pts) |\n|---|---|\n{table}\n\n"
                "Datation : règle technique (au moins deux trimestres consécutifs de baisse du PIB en volume), calculée sur "
                "Eurostat namq_10_gdp. Un comité de datation peut retenir d'autres dates. Les variations de stocks ne sont pas "
                "disponibles en volume : elles restent dans l'écart."),
        })
    return out


def investment_test(ep: dict) -> dict:
    """« La récession vient d'un manque d'investissement », confronted with one recession's decomposition.

    conforme: investment is the largest drag. partiellement: it is not, but it alone weighs at least half of the
    fall in GDP. contredit: less than half (or it did not fall).
    """
    c = ep["contributions"]
    drags = {k: x for k, x in c.items() if k not in ("exportations", "importations")}  # net trade stands for both
    worst = min(drags, key=drags.get)
    share = c[INVESTMENT] / ep["gdpChange"]
    verdict = ("conforme aux données" if worst == INVESTMENT and c[INVESTMENT] < 0
               else "partiellement conforme" if share >= 0.5 else "contredit par les données")
    fr = lambda x: f"{x:+.2f}".replace(".", ",").replace("-", "−")  # noqa: E731
    return {
        "key": f"{ep['key']}:investissement", "country": ep["country"], "episode": ep["key"],
        "title": f"{ep['title']} : la faute à l'investissement ?", "period": f"{ep['startPeriod']} → {ep['endPeriod']}",
        "method": "décomposition comptable", "verdict": verdict,
        "conclusion": (f"Investissement : {fr(c[INVESTMENT])} point pour un PIB à {fr(ep['gdpChange'])} %. "
                       f"Composante qui pèse le plus : {worst} ({fr(drags[worst])}). Règle : conforme si l'investissement "
                       f"pèse le plus ; partiellement conforme s'il pèse au moins la moitié du recul ; sinon contredit."),
    }


def derive(quarterly: list[dict], annual: list[dict]) -> dict:
    geos = [g for g in COUNTRIES if any(r["geo"] == g for r in quarterly)]
    growth = [Growth(quarterly, g) for g in geos]
    acc = Accounts(annual, "FR")
    eps = [e for g in growth for e in episodes(g)]
    return {
        "methodVersion": METHOD_VERSION,
        "countries": [{"code": g, "name": COUNTRIES[g]} for g in geos],
        "flows": flows(acc),
        "series": annual_series(acc) + [s for g in growth for s in quarterly_series(g)],
        "episodes": eps,
        "checks": [investment_test(e) for e in eps if e["country"] == "FR"],
    }


# ─── Gate and output ───────────────────────────────────────────────────────────

def verify(doc: dict) -> list[tuple[str, bool, str]]:
    """(name, ok, detail): a run that fails one of these writes nothing."""
    out = []
    gdp = next(s for s in doc["series"] if s["key"] == "FR:nasa_10_nf_tr:B1GQ:S1:PAID")["observations"]
    for year in sorted({f["period"] for f in doc["flows"]}):
        by = lambda op: sum(f["amount"] for f in doc["flows"] if f["operationCode"] == op and f["period"] == year)  # noqa: E731,B023
        total = by("P3") + by("P5G") + by("P6") - by("P7")
        out.append((f"economie:circuit:{year}", abs(total - gdp[year]) <= 1,
                    f"consommation + investissement + exportations − importations = {total:.1f} Md€, PIB publié {gdp[year]} Md€"))
    rec = load_sources()[QUARTERLY].reconciliation
    found = {e["startPeriod"]: e for e in doc["episodes"] if e["country"] == "FR"}
    for start, (end, change) in rec["episodes_fr"].items():
        e = found.get(start)
        ok = e is not None and e["endPeriod"] == end and abs(e["gdpChange"] - change) <= rec["tolerance"]
        out.append((f"economie:recession:{start}", ok,
                    f"{e['startPeriod']} → {e['endPeriod']}, {e['gdpChange']} % (attendu {end}, {change} %)" if e else "absente"))
    for kind in ("flows", "series", "episodes", "checks"):
        for field in ("key", "title"):
            vals = [x[field] for x in doc[kind]]
            out.append((f"economie:{kind}:{field}-unique", len(vals) == len(set(vals)), f"{len(vals)} lignes"))
    return out


def _schema(sid: str, doc: dict) -> tuple[str, bool, str]:
    raw = load_sources()[sid].raw
    missing = [d for d in raw["expected_dims"] if d not in doc["id"]] + [
        f"{d}={c}" for d, codes in raw["expected_codes"].items() for c in codes
        if c not in doc["dimension"].get(d, {}).get("category", {}).get("index", {})]
    return f"schema:{sid}", not missing, f"manquants : {missing}" if missing else "dimensions et codes attendus présents"


def run(dest: Path = FILE) -> list[tuple[str, bool, str]]:
    """Derive from the latest snapshots and write `dest`, only if every check passes."""
    docs, mans = {}, {}
    for sid in (QUARTERLY, ANNUAL):
        path, mans[sid] = require(sid)
        docs[sid] = json.loads(path.read_bytes())
    results = [_schema(sid, d) for sid, d in docs.items()]
    if not all(ok for _, ok, _ in results):
        return results
    doc = derive(list(jsonstat_rows(docs[QUARTERLY])), list(jsonstat_rows(docs[ANNUAL])))
    results += verify(doc)
    if all(ok for _, ok, _ in results):
        doc = {"generatedAt": now_iso(), "sources": {
            sid: {"label": (src := load_sources()[sid]).name, "publisher": src.publisher, "licence": src.licence, "url": src.url,
                  "limits": src.limits, "sha256": m.sha256, "lastUpdated": m.lastUpdated, "fetchedAt": m.fetchedAt}
            for sid, m in mans.items()}, **doc}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    return results
