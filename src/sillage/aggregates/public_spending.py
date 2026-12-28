"""public-spending.json: all general government expenditure (S13), by COFOG function, group and economic nature.

Source: Eurostat gov_10a_exp (the series INSEE transmits), snapshot `eurostat-cofog`. The warehouse table
`cofog` holds the published values; `build` turns each year into a receipt "pour 1 000 € de dépense publique".

Standalone (no full warehouse needed): `write_standalone()` loads the latest snapshot in memory and writes
out/aggregates/public-spending.json only (README, "Lancer").
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import duckdb
import pyarrow as pa

from .. import models_public_spending as ps
from ..collectors.eurostat import jsonstat_rows, labels
from ..manifest import load_sources
from ..snapshot import Manifest

SOURCE = "eurostat-cofog"
FUNCTIONS = [f"GF{i:02d}" for i in range(1, 11)]  # the 10 COFOG divisions as published (checks, identities)
# Debt interest (COFOG group GF0107) is shown as its own receipt line, taken out of « Services généraux » (GF01):
# paying past borrowing is not running the administration (a documented choice).
DEBT = "GF0107"
LINES = ["GF01", DEBT, *FUNCTIONS[1:]]  # receipt lines: GF01 here means GF01 minus GF0107
TOTAL = "TE"
MD = 1e9

# Short label and one plain sentence per COFOG division (CFAP). Sillage's wording: checked by `sillage check`.
FUNCTION_TEXT = {
    "GF01": ("Services généraux",
             "Fonctionnement des administrations, impôts, affaires étrangères, recherche fondamentale. "
             "Les intérêts de la dette sont comptés à part."),
    DEBT: ("Intérêts de la dette",
           "Intérêts versés par les administrations publiques à ceux qui leur prêtent (titres de la dette). "
           "Le remboursement du capital emprunté n'est pas une dépense et n'y figure pas."),
    "GF02": ("Défense", "Armées et équipements militaires."),
    "GF03": ("Ordre et sécurité", "Police, gendarmerie, pompiers, tribunaux et prisons."),
    "GF04": ("Affaires économiques", "Transports, aides aux entreprises et à l'emploi, agriculture, énergie."),
    "GF05": ("Environnement", "Déchets, eaux usées, lutte contre la pollution, biodiversité."),
    "GF06": ("Logement et équipements collectifs",
             "Construction de logements, aménagement des villes, eau potable, éclairage public. "
             "Les aides au logement versées aux ménages sont en protection sociale."),
    "GF07": ("Santé", "Soins et médicaments remboursés, hôpitaux publics, prévention."),
    "GF08": ("Loisirs, culture et culte", "Sport, culture, audiovisuel public."),
    "GF09": ("Enseignement", "Écoles, collèges, lycées et universités, dont les salaires des personnels."),
    "GF10": ("Protection sociale",
             "Retraites, aides aux familles, chômage, invalidité, aides au logement, revenu de solidarité active."),
}

# COFOG groups (level 2) with a plainer label and note; the others keep their official label.
GROUP_TEXT = {
    "GF1001": ("Maladie et invalidité", "Indemnités journalières, pensions d'invalidité, aides aux personnes handicapées."),
    "GF1002": ("Vieillesse (retraites)", "Pensions de retraite, minimum vieillesse, aide à l'autonomie des personnes âgées."),
    "GF1003": ("Survivants (réversion)", "Pensions de réversion versées aux veuves et aux veufs."),
    "GF1004": ("Famille et enfants", "Allocations familiales, aides à la garde des enfants, congés parentaux."),
    "GF1005": ("Chômage", "Allocations chômage."),
    "GF1006": ("Logement (aides au logement)", "Aides personnelles au logement versées aux ménages."),
    "GF1007": ("Exclusion sociale", "Revenu de solidarité active et autres aides aux personnes sans ressources suffisantes."),
    "GF1008": ("Recherche", "Recherche sur la protection sociale."),
    "GF1009": ("Autres", "Gestion des régimes et dépenses non classées ailleurs."),
    "GF0107": ("Intérêts de la dette publique", "Intérêts versés aux prêteurs des administrations publiques."),
}

# Economic natures (SEC 2010 transactions). Together they add up to TE: checked by `sillage check`.
NATURES = [
    ("D62_D632", ["D62", "D632"], "Prestations sociales",
     "Retraites, allocations et indemnités versées aux ménages, et soins achetés pour eux (consultations, "
     "médicaments remboursés)."),
    ("D1", ["D1"], "Rémunération des agents publics",
     "Salaires et cotisations des agents : enseignants, soignants des hôpitaux publics, militaires, policiers…"),
    ("P2", ["P2"], "Achats de fonctionnement",
     "Fournitures, énergie, loyers, entretien, services achetés aux entreprises."),
    ("D3_D7_D9", ["D3", "D7", "D9"], "Subventions et autres transferts",
     "Subventions aux entreprises, aides à l'investissement, contribution au budget européen, aide au "
     "développement, transferts aux associations."),
    ("OP5ANP", ["OP5ANP"], "Investissement",
     "Bâtiments, routes, équipements militaires, logiciels et recherche, achats de terrains."),
    ("D4", ["D4"], "Intérêts de la dette",
     "Revenus de la propriété versés, presque entièrement les intérêts de la dette publique."),
    ("D29_D5_D8", ["D29_D5_D8"], "Autres dépenses",
     "Impôts payés par les administrations elles-mêmes et ajustements comptables des droits à pension."),
]
NATURE_PARTS = sorted({p for _, parts, _, _ in NATURES for p in parts})

SCOPE = (
    "Toutes les administrations publiques : l'État et les organismes qu'il finance, la sécurité sociale "
    "(retraites, assurance maladie, allocations familiales, chômage) et les collectivités locales. "
    "Les versements d'une administration à une autre ne sont comptés qu'une fois."
)


# ─── Warehouse ─────────────────────────────────────────────────────────────────

def load(con: duckdb.DuckDBPyConnection, path: Path | str) -> dict:
    """Load the snapshot into `cofog` (unit, cofog, na_item, year, value in the unit, status) and
    `cofog_labels` (dimension, code, official label as published)."""
    doc = json.loads(Path(path).read_bytes())
    rows = [
        {"unit": r["unit"], "cofog": r["cofog99"], "na_item": r["na_item"], "year": int(r["time"]),
         "value": float(r["value"]), "status": r["status"]}
        for r in jsonstat_rows(doc)
        if r.get("geo") == "FR" and r.get("sector") == "S13" and r.get("freq") == "A" and r["value"] is not None
    ]
    schema = pa.schema([("unit", pa.string()), ("cofog", pa.string()), ("na_item", pa.string()),
                        ("year", pa.int32()), ("value", pa.float64()), ("status", pa.string())])
    con.register("_t", pa.Table.from_pylist(rows, schema=schema))
    con.execute("CREATE OR REPLACE TABLE cofog AS SELECT * FROM _t")
    con.unregister("_t")
    lab = [{"dim": d, "code": c, "label": lb.strip().strip('"')}
           for d in ("cofog99", "na_item") for c, lb in labels(doc, d).items()]
    con.register("_l", pa.Table.from_pylist(lab))
    con.execute("CREATE OR REPLACE TABLE cofog_labels AS SELECT * FROM _l")
    con.unregister("_l")
    years = con.execute("SELECT min(year), max(year) FROM cofog WHERE unit = 'MIO_EUR'").fetchall()[0]
    return {"rowsUsed": len(rows), "years": list(years), "updated": doc.get("updated")}


# ─── Rounding ──────────────────────────────────────────────────────────────────

def largest_remainder(values: list[float], total: int) -> list[int]:
    """Integers proportional to `values` that add up to exactly `total` (Hamilton / largest remainder).

    Ties on the remainder go to the larger value, then the earlier one, so the result is deterministic.
    """
    if any(v < 0 for v in values):
        raise ValueError(f"largest_remainder needs non-negative values, got {values}")
    s = sum(values)
    if total == 0 or s == 0:
        return [0] * len(values)
    quotas = [v * total / s for v in values]
    floors = [math.floor(q) for q in quotas]
    left = total - sum(floors)
    order = sorted(range(len(values)), key=lambda i: (-(quotas[i] - floors[i]), -values[i], i))
    for i in order[:left]:
        floors[i] += 1
    return floors


# ─── Aggregate ─────────────────────────────────────────────────────────────────

def _values(con: duckdb.DuckDBPyConnection) -> tuple[dict, dict]:
    vals, status = {}, {}
    for unit, cofog, na, year, value, st in con.execute(
            "SELECT unit, cofog, na_item, year, value, status FROM cofog").fetchall():
        vals[(unit, cofog, na, year)] = value
        status[(unit, cofog, na, year)] = st
    return vals, status


def _groups_of(con: duckdb.DuckDBPyConnection, function: str) -> list[str]:
    return [r[0] for r in con.execute(
        """SELECT DISTINCT cofog FROM cofog WHERE unit = 'MIO_EUR' AND na_item = 'TE'
           AND length(cofog) = 6 AND cofog LIKE ? ORDER BY 1""", [f"{function}%"]).fetchall()]


def complete_years(con: duckdb.DuckDBPyConnection) -> list[int]:
    """Years where the total, the 10 functions and every nature part are published (in M€)."""
    vals, _ = _values(con)
    years = sorted({y for (u, c, n, y) in vals if u == "MIO_EUR" and c == "TOTAL" and n == TOTAL})
    return [y for y in years
            if all(("MIO_EUR", f, TOTAL, y) in vals for f in [*FUNCTIONS, DEBT])
            and all(("MIO_EUR", "TOTAL", p, y) in vals for p in NATURE_PARTS)]


def build(con: duckdb.DuckDBPyConnection, manifest: Manifest) -> ps.PublicSpending:
    src = load_sources()[SOURCE]
    vals, status = _values(con)
    official = {(d, c): lb for d, c, lb in con.execute("SELECT dim, code, label FROM cofog_labels").fetchall()}
    eur = lambda c, n, y: vals[("MIO_EUR", c, n, y)] * 1e6  # noqa: E731
    pct = lambda c, n, y: vals.get(("PC_GDP", c, n, y))  # noqa: E731

    groups = {f: _groups_of(con, f) for f in FUNCTIONS}

    def line_amount(f: str, y: int) -> float:
        return eur("GF01", TOTAL, y) - eur(DEBT, TOTAL, y) if f == "GF01" else eur(f, TOTAL, y)

    def line_pct(f: str, y: int) -> float | None:
        if f != "GF01":
            return pct(f, TOTAL, y)
        a, b = pct("GF01", TOTAL, y), pct(DEBT, TOTAL, y)
        return round(a - b, 1) if a is not None and b is not None else None

    years = complete_years(con)
    if not years:
        raise RuntimeError("eurostat-cofog: no year with the total, the 10 functions and every nature")
    series = []
    for y in years:
        total = eur("TOTAL", TOTAL, y)
        f_amounts = [line_amount(f, y) for f in LINES]
        f_per = largest_remainder(f_amounts, 1000)
        functions = []
        for f, amount, per in zip(LINES, f_amounts, f_per):
            g_codes = [g for g in groups.get(f, []) if ("MIO_EUR", g, TOTAL, y) in vals and g != DEBT]
            g_amounts = [eur(g, TOTAL, y) for g in g_codes]
            g_lines = [ps.SpendingLine(code=g, amount=round(a), per1000=p, pctGdp=pct(g, TOTAL, y))
                       for g, a, p in zip(g_codes, g_amounts, largest_remainder(g_amounts, per))]
            functions.append(ps.SpendingLine(
                code=f, amount=round(amount), per1000=per, pctGdp=line_pct(f, y),
                groups=sorted(g_lines, key=lambda g: (-g.amount, g.code)) or None))
        n_amounts = [sum(eur("TOTAL", p, y) for p in parts) for _, parts, _, _ in NATURES]
        n_pct = [sum(pct("TOTAL", p, y) or 0 for p in parts)
                 if all(pct("TOTAL", p, y) is not None for p in parts) else None for _, parts, _, _ in NATURES]
        natures = [ps.SpendingLine(code=code, amount=round(a), per1000=p, pctGdp=round(g, 1) if g is not None else None)
                   for (code, *_), a, p, g in zip(NATURES, n_amounts, largest_remainder(n_amounts, 1000), n_pct)]
        series.append(ps.SpendingYear(
            year=y, total=round(total), pctGdp=pct("TOTAL", TOTAL, y),
            provisional=status.get(("MIO_EUR", "TOTAL", TOTAL, y)) == "p",
            functions=sorted(functions, key=lambda f: (-f.amount, f.code)),
            natures=sorted(natures, key=lambda n: (-n.amount, n.code)),
        ))

    categories = ps.SpendingCategories(
        functions=[ps.SpendingCategory(
            code=f, label=FUNCTION_TEXT[f][0],
            official=(f"{official.get(('cofog99', f), f)}, hors {official.get(('cofog99', DEBT), DEBT)}"
                      if f == "GF01" else official.get(("cofog99", f), f)),
            note=FUNCTION_TEXT[f][1], parts=[f]) for f in LINES],
        natures=[ps.SpendingCategory(
            code=code, label=label, note=note, parts=parts,
            official=" ; ".join(f"{official.get(('na_item', p), p)} ({p})" for p in parts)) for code, parts, label, note in NATURES],
        groups=[ps.SpendingCategory(
            code=g, label=GROUP_TEXT.get(g, (official.get(("cofog99", g), g), ""))[0],
            official=official.get(("cofog99", g), g), note=GROUP_TEXT.get(g, ("", ""))[1], parts=[g])
            for f in FUNCTIONS for g in groups[f] if g != DEBT],
    )
    return ps.PublicSpending(
        version=ps.PUBLIC_SPENDING_VERSION, scope=SCOPE, years=years, latest=years[-1], categories=categories,
        series=series, notes=list(src.limits),
        source=ps.SpendingSourceRef(
            source=SOURCE, label="Eurostat, dépenses des administrations publiques par fonction (gov_10a_exp)",
            publisher="Eurostat", date=manifest.lastUpdated or manifest.fetchedAt[:10], licence=src.licence,
            url=src.url),
    )


def write_standalone() -> tuple[Path, int]:
    """Build public-spending.json from the latest snapshot alone (in-memory DuckDB), into out/aggregates/."""
    from ..config import AGGREGATES, connect
    from ..snapshot import require
    from . import write_json

    path, manifest = require(SOURCE)
    con = connect()
    load(con, path)
    out = AGGREGATES / "public-spending.json"
    return out, write_json(out, build(con, manifest))

