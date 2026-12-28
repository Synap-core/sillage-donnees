"""`sillage check` for the eurostat-cofog source and public-spending.json.

Self-contained: it reads the latest snapshot into an in-memory DuckDB (no full warehouse needed), so the gate
runs in a checkout that only collected this source. tests/test_public_spending.py runs the same function.
"""

from __future__ import annotations

import json

from . import models_public_spending as ps
from .aggregates import public_spending as agg
from .check import FORBIDDEN_WORDS, MD, TOLERANCE_MD, Result
from .config import AGGREGATES, connect
from .manifest import load_sources
from .snapshot import latest

SOURCE = agg.SOURCE
# Eurostat publishes M€ with one decimal: ten functions can drift from the total by up to ~0.5 M€.
IDENTITY_TOLERANCE_EUR = 1e6


def _sillage_texts(model: ps.PublicSpending) -> list[str]:
    c = model.categories
    return [model.scope, *model.notes] + [x for cat in (*c.functions, *c.natures, *c.groups) for x in (cat.label, cat.note)]


def check_public_spending() -> list[Result]:
    src = load_sources()[SOURCE]
    found = latest(SOURCE)
    if found is None:
        return [Result(f"schema:{SOURCE}", False, f"no snapshot: run `uv run sillage collect {SOURCE}`")]
    path, manifest = found
    doc = json.loads(path.read_bytes())
    out: list[Result] = []

    # Schema drift: dimensions and the codes Sillage reads.
    raw = src.raw
    missing_dims = [d for d in raw["expected_dims"] if d not in doc.get("id", [])]
    missing_codes = {dim: [c for c in codes if c not in doc["dimension"].get(dim, {}).get("category", {}).get("index", {})]
                     for dim, codes in raw["expected_codes"].items()}
    missing_codes = {k: v for k, v in missing_codes.items() if v}
    out.append(Result(f"schema:{SOURCE}", not missing_dims and not missing_codes,
                      f"dimensions manquantes {missing_dims}, codes manquants {missing_codes}"
                      if missing_dims or missing_codes else
                      f"{len(doc['id'])} dimensions, {sum(len(v) for v in raw['expected_codes'].values())} codes attendus présents"))

    con = connect()
    agg.load(con, path)
    vals = {(u, c, n, y): v for u, c, n, y, v in con.execute(
        "SELECT unit, cofog, na_item, year, value FROM cofog").fetchall()}
    years = agg.complete_years(con)
    rec = raw["reconciliation"]
    out.append(Result("cofog:annees", bool(years) and years[0] == rec["first_year"] and years[-1] >= rec["year"]
                      and years == list(range(years[0], years[-1] + 1)),
                      f"{years[0] if years else '—'}–{years[-1] if years else '—'}, {len(years)} années complètes "
                      f"(attendu de {rec['first_year']} à au moins {rec['year']}, sans trou)"))

    # Accounting identities, every complete year (in M€ as published).
    worst = {"fonctions": 0.0, "natures": 0.0, "groupes": 0.0}
    group_codes = {f: agg._groups_of(con, f) for f in agg.FUNCTIONS}
    for y in years:
        te = vals[("MIO_EUR", "TOTAL", "TE", y)]
        worst["fonctions"] = max(worst["fonctions"], abs(sum(vals[("MIO_EUR", f, "TE", y)] for f in agg.FUNCTIONS) - te))
        worst["natures"] = max(worst["natures"], abs(sum(vals[("MIO_EUR", "TOTAL", p, y)] for p in agg.NATURE_PARTS) - te))
        for f in agg.FUNCTIONS:
            groups = [vals[k] for g in group_codes[f] if (k := ("MIO_EUR", g, "TE", y)) in vals]
            if groups:
                worst["groupes"] = max(worst["groupes"], abs(sum(groups) - vals[("MIO_EUR", f, "TE", y)]))
    for name, gap in worst.items():
        out.append(Result(f"cofog:identite-{name}", gap * 1e6 <= IDENTITY_TOLERANCE_EUR,
                          f"écart maximal {gap:.1f} M€ entre la somme des {name} et le total (tolérance 1 M€)"))

    # Reconciliation with the official figures recorded in sources.yaml.
    y = rec["year"]
    checks = [("total", ("MIO_EUR", "TOTAL", "TE", y), rec["total_md"])]
    checks += [(f"fonction:{c}", ("MIO_EUR", c, "TE", y), v) for c, v in rec["functions_md"].items()]
    checks += [(f"groupe:{c}", ("MIO_EUR", c, "TE", y), v) for c, v in rec["groups_md"].items()]
    checks += [(f"nature:{c}", ("MIO_EUR", "TOTAL", c, y), v) for c, v in rec["natures_md"].items()]
    for name, key, expected in checks:
        got = vals.get(key)
        ok = got is not None and abs(got / 1e3 - expected) <= TOLERANCE_MD
        out.append(Result(f"cofog:{y}:{name}", ok, f"{(got or 0) / 1e3:.2f} Md€ (attendu {expected})"))
    pct = vals.get(("PC_GDP", "TOTAL", "TE", y))
    out.append(Result(f"cofog:{y}:pib", pct == rec["total_pct_gdp"], f"{pct} % du PIB (attendu {rec['total_pct_gdp']})"))

    # The aggregate: valid, every receipt adds up to 1 000 €, and identical to a fresh build from this snapshot.
    p = AGGREGATES / "public-spending.json"
    if not p.exists():
        out.append(Result("json:public-spending.json", False, "absent : `sillage build` (ou write_standalone)"))
        return out
    try:
        shown = ps.PublicSpending.model_validate_json(p.read_text())
    except Exception as exc:  # noqa: BLE001
        out.append(Result("json:public-spending.json", False, str(exc)[:300]))
        return out
    out.append(Result("json:public-spending.json", True, "valide"))
    bad = []
    for s in shown.series:
        if sum(f.per1000 for f in s.functions) != 1000 or sum(n.per1000 for n in s.natures) != 1000:
            bad.append(f"{s.year} total")
        bad += [f"{s.year} {f.code}" for f in s.functions if f.groups and sum(g.per1000 for g in f.groups) != f.per1000]
    out.append(Result("json:public-spending-1000", not bad,
                      f"{len(shown.series)} années, chaque liste fait 1 000 € (fonctions, natures, groupes)"
                      if not bad else f"listes qui ne font pas 1 000 € : {bad[:5]}"))
    fresh = agg.build(con, manifest)
    same = fresh.model_dump(mode="json") == shown.model_dump(mode="json")
    out.append(Result("json:public-spending-instantane", same,
                      f"identique à l'instantané du {manifest.fetchedAt[:10]} (sha256 {manifest.sha256[:12]})"
                      if same else "diffère de l'instantané le plus récent : reconstruire"))
    last = shown.series[-1]
    out.append(Result("json:public-spending-total", abs(last.total - vals[("MIO_EUR", "TOTAL", "TE", last.year)] * 1e6) < 1,
                      f"{last.year} : {last.total / MD:.1f} Md€, {last.pctGdp} % du PIB"))
    hits = [t for t in _sillage_texts(shown) if FORBIDDEN_WORDS.search(t)]
    out.append(Result("json:public-spending-vocabulaire", not hits, f"mots interdits : {hits[:3]}" if hits else "aucun mot interdit"))
    con.close()
    return out
