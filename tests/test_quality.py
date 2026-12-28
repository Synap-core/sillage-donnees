"""The quality layer on known bad rows: these tests fail if a placeholder, a >= 1 bn amount,
a duplicate or an accord-cadre ceiling ever reaches a total."""

from __future__ import annotations

import pyarrow as pa
import pytest

from sillage.aggregates import companies
from conftest import B1, B2, B3, T1, T2, T3


def q(con, sql, params=None):
    return con.execute(sql, params or []).fetchall()


def flag(con, id, tit=None):
    rows = q(con, "SELECT quality, reason FROM decp WHERE id = ? AND (? IS NULL OR titulaire_id = ?)", [id, tit, tit])
    assert len(rows) == 1, rows
    return rows[0]


@pytest.mark.parametrize("contract, quality, reason", [
    ("C3", "aberrant", "superieur-1-md"),     # 99 999 999 999 999 placeholder
    ("C4", "aberrant", "superieur-1-md"),
    ("C7", "aberrant", "motif-9"),
    ("C8", "aberrant", "negatif-ou-nul"),
    ("C13", "aberrant", "anomalie-consolidation"),
    ("C5", "ceiling", "accord-cadre"),
    ("C6", "ceiling", "accord-cadre"),
    ("C14", "declared", None),
    ("C15", "ceiling", "accord-cadre"),
    ("C1", "declared", None),
])
def test_flags(decp_con, contract, quality, reason):
    con, _ = decp_con
    assert flag(con, contract) == (quality, reason)


def test_duplicates_collapsed_and_latest_modification_kept(decp_con):
    con, stats = decp_con
    assert q(con, "SELECT count(*) FROM decp WHERE id = 'C1'")[0][0] == 1
    assert q(con, "SELECT montant, modification_id FROM decp WHERE id = 'C2'") == [(120_000.0, 1)]
    assert q(con, "SELECT count(*) FROM (SELECT id, buyer_siret, titulaire_id FROM decp GROUP BY ALL HAVING count(*) > 1)")[0][0] == 0
    assert stats["rows"] == 20 and stats["rowsUsed"] == 18


def test_duplicate_kept_is_the_same_whatever_the_file_order(tmp_path):
    """Two rows of one contract x titulaire tied on publication, source and amount but differing in object
    and CPV: the row kept must not depend on the order DuckDB reads them (a rebuild changed 6 published
    objects and the national total by 12.6 M EUR before the full tie-break)."""
    import pyarrow.parquet as pq

    from conftest import _row
    from sillage import warehouse as w
    from sillage.config import connect

    a = {**_row("D1", B1, T1, 80_000.0), "objet": "Lot A", "codeCPV": "45000000"}
    b = {**_row("D1", B1, T1, 80_000.0), "objet": "Lot B", "codeCPV": "71000000"}
    kept = []
    for i, rows in enumerate([[a, b], [b, a]]):
        path = tmp_path / f"decp{i}.parquet"
        pq.write_table(pa.Table.from_pylist(rows), path)
        con = connect()
        w.load_decp(con, path, "2026-10-30")
        kept.append(q(con, "SELECT objet, cpv FROM decp WHERE id = 'D1'"))
    assert kept[0] == kept[1] and len(kept[0]) == 1, kept


def test_contract_dated_by_first_notification_not_by_its_avenant(tmp_path):
    """DECP writes an avenant's date into dateNotification: a contract notified in 2023 and amended in 2024
    must keep its 2023 date (out of the 2024+ window) and its latest amount (measured on the real file:
    89,822 contracts and 56.3 Md EUR of the 2024+ total were pre-2024 contracts dated by an avenant)."""
    import datetime as dt

    import pyarrow.parquet as pq

    from conftest import _row
    from sillage import warehouse as w
    from sillage.config import connect

    rows = [
        _row("A1", B1, T1, 100_000.0, mod=0, notified=dt.date(2023, 6, 1)),
        _row("A1", B1, T1, 120_000.0, mod=1, notified=dt.date(2024, 3, 1)),
        _row("A2", B1, T1, 50_000.0, mod=0, notified=dt.date(1, 1, 1)),        # impossible first date
        _row("A2", B1, T1, 55_000.0, mod=1, notified=dt.date(2024, 5, 1)),     # the only valid date wins
    ]
    path = tmp_path / "decp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    con = connect()
    w.load_decp(con, path, "2026-10-30")
    assert q(con, "SELECT notified, modified_on, montant FROM decp WHERE id = 'A1'") == [
        (dt.date(2023, 6, 1), dt.date(2024, 3, 1), 120_000.0)]
    assert q(con, "SELECT notified, montant FROM decp WHERE id = 'A2'") == [(dt.date(2024, 5, 1), 55_000.0)]
    assert q(con, "SELECT id FROM decp_window ORDER BY id") == [("A2",)]


def test_window_and_impossible_dates(decp_con):
    con, stats = decp_con
    assert stats["window"] == {"from": "2024-01-01", "to": "2025-03-01"}
    assert flag(con, "C10")[0] == "declared"
    assert q(con, "SELECT date_valid FROM decp WHERE id = 'C10'") == [(False,)]
    ids = {r[0] for r in q(con, "SELECT id FROM decp_window")}
    assert "C10" not in ids and "C11" not in ids


def test_national_total_excludes_flagged_rows(decp_con):
    con, _ = decp_con
    total = q(con, "SELECT sum(montant) FILTER (WHERE quality = 'declared') FROM decp_window")[0][0]
    # C1 50k + C2 120k (latest) + C12 10k + C14 20k; C9 (two winners) is a shared maximum
    assert total == pytest.approx(200_000.0)
    assert total < 1e9


def test_multi_winner_contract_is_a_ceiling_never_in_a_total(decp_con):
    con, _ = decp_con
    rows = q(con, "SELECT titulaire_id, montant, quality, reason FROM decp WHERE id = 'C9' ORDER BY 1")
    assert rows == [(T1, 200_000.0, "ceiling", "plusieurs-titulaires"),
                    (T2, 200_000.0, "ceiling", "plusieurs-titulaires")]
    assert q(con, "SELECT count(*) FROM decp WHERE n_titulaires > 1 AND quality = 'declared'")[0][0] == 0
    # the excluded ceiling counts the shared amount once at contract level
    assert q(con, "SELECT sum(contract_amount) FROM decp WHERE id = 'C9'")[0][0] == pytest.approx(200_000.0)
    # a multi-winner contract that is also aberrant stays aberrant
    assert flag(con, "C16", T1) == ("aberrant", "superieur-1-md")


def test_siren_rollup(decp_con):
    con, _ = decp_con
    assert q(con, "SELECT siren FROM decp WHERE id = 'C1'") == [(T1[:9],)]
    assert q(con, "SELECT siren FROM decp WHERE id = 'C12'") == [(None,)]


def _scope(con, sirens):
    con.register("_s", pa.table({"siren": sirens, "rank": list(range(len(sirens))), "agora": [False] * len(sirens)}))
    con.execute("CREATE OR REPLACE TABLE scope AS SELECT * FROM _s")
    con.register("_i", pa.table({"siren": sirens, "name": [f"Société {s}" for s in sirens], "city": ["Paris"] * len(sirens)}))
    con.execute("CREATE OR REPLACE TABLE identities AS SELECT * FROM _i")
    con.execute("CREATE OR REPLACE TABLE aids AS SELECT '' AS siren, 0 AS n WHERE false")


def test_company_total_excludes_ceiling_and_aberrant(decp_con):
    con, _ = decp_con
    _scope(con, [T1[:9], T2[:9], T3[:9]])
    rows = {r.siren: r for r in companies.index_rows(con)}
    # T1: C1 50k + C2 120k; accords-cadres C5/C6/C15 and multi-winner C9 excluded
    assert rows[T1[:9]].total == pytest.approx(170_000.0)
    assert rows[T1[:9]].contracts == 7
    # T2: C3 placeholder, C4 >= 1 bn and its C9 share of a multi-winner contract: nothing counts
    assert rows[T2[:9]].total == pytest.approx(0.0)
    # T3: 999 999, negative and consolidation-aberrant excluded; the marché subséquent counts
    assert rows[T3[:9]].total == pytest.approx(20_000.0)
    assert [r.siren for r in companies.index_rows(con)] == [T1[:9], T3[:9], T2[:9]]


def test_aids_flags(tmp_path):
    import pyarrow.parquet as pq

    from sillage import warehouse as w
    from sillage.config import connect

    dm = tmp_path / "dm.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"identifiant_beneficiaire": "552081317", "nom_beneficiaire": "X", "autorite": "DGE", "operateur": None,
         "instrument_aide": "Subvention", "secteur_aide": "Industrie", "date_octroi": "2026-02-01", "montant_esb": 1000.0},
        {"identifiant_beneficiaire": "552081317", "nom_beneficiaire": "X", "autorite": "DGE", "operateur": None,
         "instrument_aide": "Subvention", "secteur_aide": "Industrie", "date_octroi": "2026-02-01", "montant_esb": 0.0},
    ]), dm)
    ademe = tmp_path / "ademe.csv"
    ademe.write_text("Nom de l attribuant,idBeneficiaire,dateConvention,objet,montant,nomBeneficiaire\n"
                     "ADEME,55208131700011,2025-01-02,Étude,99999,X\n")
    jaune = tmp_path / "j.parquet"
    pq.write_table(pa.Table.from_pylist([{"siren": "552081317", "denomination": "X", "programme": "176",
                                          "objet_2023": "Fonctionnement", "montant": 2_000_000_000.0}]), jaune)
    con = connect()
    w.load_aids(con, dm, ademe, jaune)
    got = sorted(q(con, "SELECT kind, quality, reason FROM aids"))
    assert got == [("ademe", "aberrant", "motif-9"), ("de-minimis", "aberrant", "negatif-ou-nul"),
                   ("de-minimis", "declared", None), ("subvention-association", "aberrant", "superieur-1-md")]
    assert q(con, "SELECT count(DISTINCT siren) FROM aids")[0][0] == 1
