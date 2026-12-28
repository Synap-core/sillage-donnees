"""Company history (contract v3): per-year figures add up to the window, lists are capped, years have a home."""

from __future__ import annotations

import pyarrow as pa
import pytest

from sillage.aggregates import companies
from sillage.warehouse import HISTORY_FROM

from conftest import T1, T3


def _tables(con, sirens):
    con.register("_s", pa.table({"siren": sirens, "rank": list(range(len(sirens))), "agora": [False] * len(sirens)}))
    con.execute("CREATE OR REPLACE TABLE scope AS SELECT * FROM _s")
    con.register("_i", pa.table({"siren": sirens, "name": [f"Société {s}" for s in sirens], "city": ["Paris"] * len(sirens)}))
    con.execute("CREATE OR REPLACE TABLE identities AS SELECT * FROM _i")
    con.register("_a", pa.Table.from_pylist([
        {"kind": "ademe", "siren": T1[:9], "date": "2022-06-01", "amount": 30_000.0, "quality": "declared",
         "nature": "montant-attribue", "source_year": None},
        {"kind": "subvention-association", "siren": T1[:9], "date": None, "amount": 5_000.0, "quality": "declared",
         "nature": "montant-attribue", "source_year": 2023},
        {"kind": "ademe", "siren": T1[:9], "date": "2017-01-01", "amount": 1_000.0, "quality": "declared",
         "nature": "montant-attribue", "source_year": None},
    ]))
    con.execute("""CREATE OR REPLACE TABLE aids AS SELECT kind, siren, CAST(date AS DATE) AS date, amount, quality,
                   nature, CAST(source_year AS INTEGER) AS source_year FROM _a""")
    con.register("_o", pa.Table.from_pylist([{"id": T1[:9], "siren": T1[:9], "person": False}]))
    con.execute("CREATE OR REPLACE TABLE agora_orgs AS SELECT * FROM _o")
    con.register("_x", pa.Table.from_pylist([{"org_id": T1[:9], "year": y} for y in (2018, 2023, 2023, 2025)]))
    con.execute("CREATE OR REPLACE TABLE agora_activities AS SELECT * FROM _x")


def test_history_years(decp_con):
    con, _ = decp_con
    _tables(con, [T1[:9], T3[:9]])
    h = companies.histories(con)
    t1 = h[T1[:9]]
    assert (t1.from_, t1.to) == (HISTORY_FROM, 2025)
    by = {y.year: y for y in t1.years}
    assert sorted(by) == [2022, 2023, 2025]  # 2017 aid and 2018 activity are before the span
    # 2025 is the whole fixture window for T1: same total and count as index_rows
    row = next(r for r in companies.index_rows(con) if r.siren == T1[:9])
    assert by[2025].contracts.total == pytest.approx(row.total) == pytest.approx(170_000.0)
    assert by[2025].contracts.count == row.contracts
    # before the window: C11 (2023), the jaune subsidy is dated by its year (2023), ADEME by its date
    assert by[2023].contracts.total == pytest.approx(70_000.0)
    assert [(a.kind, a.count) for a in by[2023].aids] == [("subvention-association", 1)]
    assert [(a.kind, a.total) for a in by[2022].aids] == [("ademe", 30_000.0)]
    assert (by[2023].lobbying, by[2025].lobbying) == (2, 1)
    # top: capped, largest declared amounts first
    top = by[2025].contracts.top
    assert len(top) <= companies.YEAR_TOP_CAP
    assert [t.id for t in top[:2]] == ["C2", "C1"]
    # buyers keep every year's totals
    b3 = next(b for b in t1.buyers if b.siret.startswith("3333"))
    assert {y.year for y in b3.years} == {2023, 2025}
