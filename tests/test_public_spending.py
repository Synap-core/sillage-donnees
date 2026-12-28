"""eurostat-cofog / public-spending.json: JSON-stat decoding, receipt rounding, build, contract mirror, real data."""

from __future__ import annotations

import itertools
import json
import re

import pytest

from sillage import models_public_spending as ps
from sillage.aggregates import public_spending as agg
from sillage.collectors.eurostat import jsonstat_rows, query
from sillage.config import ROOT, connect
from sillage.snapshot import Manifest, latest
from test_contract import _compare, _fields, _strip_comments

CONTRACT = ROOT / "contract" / "public-spending.ts"


# ─── JSON-stat ─────────────────────────────────────────────────────────────────

def jsonstat(values: dict[tuple, float], dims: dict[str, list[str]], status: dict[tuple, str] | None = None) -> dict:
    """A JSON-stat 2.0 document as Eurostat serves it: row-major flat index over `id` / `size`."""
    ids, sizes = list(dims), [len(v) for v in dims.values()]

    def flat(coords: tuple) -> str:
        i = 0
        for d, c, n in zip(ids, coords, sizes):
            i = i * n + dims[d].index(c)
        return str(i)

    return {
        "id": ids, "size": sizes, "updated": "2026-10-21T23:00:00+0200", "label": "fixture",
        "dimension": {d: {"category": {"index": {c: k for k, c in enumerate(v)}, "label": {c: f"« {c} »" for c in v}}}
                      for d, v in dims.items()},
        "value": {flat(k): v for k, v in values.items()},
        "status": {flat(k): s for k, s in (status or {}).items()},
    }


def test_jsonstat_rows_decodes_the_flat_index():
    dims = {"a": ["x", "y"], "b": ["1", "2", "3"], "time": ["2023", "2024"]}
    values = {(a, b, t): float(i) for i, (a, b, t) in enumerate(itertools.product(*dims.values())) if i % 3}
    doc = jsonstat(values, dims, status={("y", "3", "2024"): "p"})
    rows = list(jsonstat_rows(doc))
    assert len(rows) == len(values)
    assert {(r["a"], r["b"], r["time"]): r["value"] for r in rows} == values
    assert [r["status"] for r in rows if (r["a"], r["b"], r["time"]) == ("y", "3", "2024")] == ["p"]


def test_query_repeats_list_filters():
    q = query({"params": {"geo": "FR", "unit": ["MIO_EUR", "PC_GDP"]}})
    assert q == {"format": "JSON", "geo": "FR", "unit": ["MIO_EUR", "PC_GDP"]}


# ─── Rounding ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("values, total", [
    ([693.0, 261.2, 181.1, 166.1, 148.6, 54.2, 52.1, 43.1, 42.1, 30.3], 1000),
    ([1, 1, 1], 1000),
    ([0.0, 5.0, 0.0], 7),
    ([3.3, 3.3, 3.4], 10),
])
def test_largest_remainder_adds_up(values, total):
    out = agg.largest_remainder(values, total)
    assert sum(out) == total and all(o >= 0 for o in out)
    s = sum(values)
    assert all(abs(o - v * total / s) < 1 for o, v in zip(out, values))


def test_largest_remainder_edge_cases():
    assert agg.largest_remainder([0.0, 0.0], 10) == [0, 0]
    assert agg.largest_remainder([5.0, 5.0], 0) == [0, 0]
    assert agg.largest_remainder([1.0, 1.0, 1.0], 1000) == [334, 333, 333]  # tie: earlier wins
    with pytest.raises(ValueError):
        agg.largest_remainder([1.0, -1.0], 10)


# ─── Build on a fixture ────────────────────────────────────────────────────────

GROUPS_GF10 = ["GF1001", "GF1002"]


def fixture_doc() -> dict:
    cofog = ["TOTAL", *agg.FUNCTIONS, agg.DEBT, *GROUPS_GF10]
    na = ["TE", *agg.NATURE_PARTS]
    dims = {"freq": ["A"], "unit": ["MIO_EUR", "PC_GDP"], "sector": ["S13"], "cofog99": cofog, "na_item": na,
            "geo": ["FR"], "time": ["1994", "2023", "2024"]}
    values, status = {}, {}
    for year, scale in (("2023", 1.0), ("2024", 1.1)):
        fn = {f: (10 - i) * 10.0 * scale for i, f in enumerate(agg.FUNCTIONS)}  # GF01 biggest
        total = sum(fn.values())
        for f, v in fn.items():
            values[("A", "MIO_EUR", "S13", f, "TE", "FR", year)] = v
            values[("A", "PC_GDP", "S13", f, "TE", "FR", year)] = round(v / 10, 1)
        values[("A", "MIO_EUR", "S13", agg.DEBT, "TE", "FR", year)] = fn["GF01"] * 0.4  # debt interest inside GF01
        values[("A", "PC_GDP", "S13", agg.DEBT, "TE", "FR", year)] = round(fn["GF01"] * 0.4 / 10, 1)
        values[("A", "MIO_EUR", "S13", "GF1001", "TE", "FR", year)] = fn["GF10"] * 0.25
        values[("A", "MIO_EUR", "S13", "GF1002", "TE", "FR", year)] = fn["GF10"] * 0.75
        values[("A", "MIO_EUR", "S13", "TOTAL", "TE", "FR", year)] = total
        values[("A", "PC_GDP", "S13", "TOTAL", "TE", "FR", year)] = 55.0
        share = total / len(agg.NATURE_PARTS)
        for p in agg.NATURE_PARTS:
            values[("A", "MIO_EUR", "S13", "TOTAL", p, "FR", year)] = share
    values[("A", "MIO_EUR", "S13", "TOTAL", "TE", "FR", "1994")] = 1.0  # total only: not a complete year
    status[("A", "MIO_EUR", "S13", "TOTAL", "TE", "FR", "2024")] = "p"
    return jsonstat(values, dims, status)


@pytest.fixture
def built(tmp_path):
    path = tmp_path / "gov_10a_exp.json"
    path.write_text(json.dumps(fixture_doc()))
    con = connect()
    stats = agg.load(con, path)
    m = Manifest(source="eurostat-cofog", url="u", file=path.name, fetchedAt="2026-11-03T00:00:00Z",
                 sha256="0" * 64, bytes=1, rows=1, lastUpdated="2026-10-21")
    return stats, agg.build(con, m)


def test_build_receipt(built):
    stats, model = built
    assert stats["rowsUsed"] > 0
    assert model.years == [2023, 2024] and model.latest == 2024  # 1994 has the total only
    y = model.series[-1]
    assert y.provisional and not model.series[0].provisional
    assert y.total == round(sum((10 - i) * 10.0 * 1.1 for i in range(10)) * 1e6) and y.pctGdp == 55.0
    by = {f.code: f for f in y.functions}
    assert len(y.functions) == 11 and agg.DEBT in by  # debt interest is its own line
    assert by["GF01"].amount == round(100 * 1.1 * 0.6 * 1e6) and by[agg.DEBT].amount == round(100 * 1.1 * 0.4 * 1e6)
    assert by["GF01"].amount + by[agg.DEBT].amount == round(100 * 1.1 * 1e6)  # nothing lost in the split
    assert by["GF01"].pctGdp == round(11.0 - 4.4, 1)
    assert [f.code for f in y.functions][:2] == ["GF02", "GF03"]  # sorted by amount desc
    assert sum(f.per1000 for f in y.functions) == 1000 and sum(n.per1000 for n in y.natures) == 1000
    gf10 = next(f for f in y.functions if f.code == "GF10")
    assert [g.code for g in gf10.groups] == ["GF1002", "GF1001"] and sum(g.per1000 for g in gf10.groups) == gf10.per1000
    assert next(f for f in y.functions if f.code == "GF01").groups is None
    assert {n.code for n in y.natures} == {code for code, *_ in agg.NATURES}
    assert model.source.date == "2026-10-21" and model.source.source == "eurostat-cofog"
    assert [c.code for c in model.categories.groups] == GROUPS_GF10  # GF0107 is a line, not a group
    cats = {c.code: c for c in model.categories.functions}
    assert cats["GF01"].label == "Services généraux" and cats[agg.DEBT].label == "Intérêts de la dette"
    assert model.categories.groups[1].label == "Vieillesse (retraites)"


def test_build_serialises_null_pct(built):
    _, model = built
    data = model.model_dump(mode="json", by_alias=True, exclude_none=True)
    gf10 = next(f for f in data["series"][-1]["functions"] if f["code"] == "GF10")
    assert "pctGdp" in gf10["groups"][0] and gf10["groups"][0]["pctGdp"] is None
    assert "groups" not in next(f for f in data["series"][-1]["functions"] if f["code"] == "GF01")
    ps.PublicSpending.model_validate(data)


# ─── Contract mirror (contract/public-spending.ts <-> models_public_spending.py) ──

def _interfaces() -> dict:
    ts = _strip_comments(CONTRACT.read_text())
    out = {}
    for m in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = m.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[m.group(1)] = _fields(ts[m.end(): i - 1])
    return out


def test_public_spending_version_matches():
    m = re.search(r"PUBLIC_SPENDING_VERSION = (\d+)", CONTRACT.read_text())
    assert int(m.group(1)) == ps.PUBLIC_SPENDING_VERSION


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_public_spending_interface_mirrored(name):
    model = getattr(ps, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


# ─── Real snapshot (skipped when not collected) ────────────────────────────────

@pytest.mark.real
@pytest.mark.skipif(latest("eurostat-cofog") is None, reason="no snapshot: `uv run sillage collect eurostat-cofog`")
def test_real_snapshot_reconciles():
    from sillage.check_public_spending import check_public_spending

    results = [r for r in check_public_spending() if "absent" not in r.detail]  # aggregate not built: fine
    failed = [f"{r.name}: {r.detail}" for r in results if not r.ok]
    assert results and not failed, "\n".join(failed)
