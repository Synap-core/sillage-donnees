"""`sillage contrats`: the open contracts file keeps every row and every total, and names no natural person."""

from __future__ import annotations

import json

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sillage import contrats, publish, warehouse
from sillage.config import connect
from sillage.personnes import Detector

from conftest import B1, DECP_ROWS, T1, T2, T3, _row
from test_publish import TOKEN, store  # noqa: F401  (the fake Blob store)

PERSON, PROTECTED, UNKNOWN = "40000000400044", "50000000500055", "60000000600066"
EXTRA = [
    _row("P1", B1, PERSON, 1_000.0), _row("P2", B1, PROTECTED, 2_000.0), _row("P3", B1, UNKNOWN, 3_000.0),
    _row("P4", B1, T1, 4_000.0) | {"objet": "Prestation de Monsieur Jean Dupont"},
    _row("P5", B1, T1, 5_000.0) | {"objet": "Réfection de la rue Joseph Le Brix"},
    _row("P6", B1, T1, 6_000.0) | {"acheteur_nom": "nullnull"},
]


def _register(path, rows):
    pq.write_table(pa.Table.from_pylist([
        {"siren": s[:9], "categorieJuridiqueUniteLegale": c, "statutDiffusionUniteLegale": d} for s, c, d in rows]), path)
    return str(path)


@pytest.fixture
def made(tmp_path, monkeypatch):
    raw = tmp_path / "decp.parquet"
    pq.write_table(pa.Table.from_pylist(DECP_ROWS + EXTRA), raw)
    db = tmp_path / "w.duckdb"
    con = connect(db)
    warehouse.load_decp(con, raw, "2026-12-25")
    con.close()
    monkeypatch.setattr(contrats, "FILE", tmp_path / "contrats.parquet")
    monkeypatch.setattr(contrats, "INFO", tmp_path / "contrats.json")
    monkeypatch.setattr(contrats, "MIN_KNOWN", 0.5)
    reg = _register(tmp_path / "sirene.parquet",
                    [(T1, 5710, "O"), (T2, 5499, "O"), (T3, 5710, "O"), (PERSON, 1000, "O"), (PROTECTED, 5710, "P")])
    return db, reg, Detector([], {"jean", "joseph"})


def _rows(q):
    return duckdb.sql(q.format(f=f"read_parquet('{contrats.FILE}')")).fetchall()


def test_every_check_passes_and_only_public_companies_are_named(made):
    results = contrats.run(*made)
    assert [r for r in results if not r[1]] == []
    got = dict((i, (n, s, st)) for i, n, s, st in _rows("SELECT id, holder_name, holder_siren, holder_status FROM {f}"))
    assert got["P1"] == (None, None, "nom-protege")
    assert got["P2"] == (None, None, "nom-protege")
    assert got["P3"] == (None, None, "non-verifie")
    assert got["C12"] == (None, None, "non-verifie")  # a foreign VAT number
    assert got["P5"] == (f"Titulaire {T1}", T1[:9], "entreprise")


def test_a_title_that_names_someone_is_withheld_a_street_is_not(made):
    contrats.run(*made)
    got = dict((i, (o, w)) for i, o, w in _rows("SELECT id, object, object_withheld FROM {f}"))
    assert got["P4"] == (None, True)
    assert got["P5"] == ("Réfection de la rue Joseph Le Brix", False)
    assert _rows("SELECT buyer_name FROM {f} WHERE id = 'P6'") == [(None,)]


def test_a_register_half_read_leaves_no_file(made, tmp_path, monkeypatch):
    monkeypatch.setattr(contrats, "MIN_KNOWN", 0.85)
    db, _, det = made
    results = contrats.run(db, _register(tmp_path / "half.parquet", [(T2, 5710, "O")]), det)
    assert any(not ok for _, ok, _ in results)
    assert not contrats.FILE.exists() and not contrats.INFO.exists()


def test_publish_keeps_the_previous_file_and_refuses_a_loss(made, store, capsys):  # noqa: F811
    contrats.run(*made)
    contrats.publish(dry_run=True)
    assert "contrats.json" not in store.blobs
    store.blobs["contrats/0000000000000000.parquet"] = b"old"
    store.uploaded["contrats/0000000000000000.parquet"] = "2026-01-01T00:00:00+00:00"
    contrats.publish()
    doc = json.loads(store.blobs["contrats.json"])
    assert store.blobs[doc["file"]] == contrats.FILE.read_bytes()
    assert doc["previous"] is None and "contrats/0000000000000000.parquet" not in store.blobs
    contrats.publish()
    assert "unchanged" in capsys.readouterr().out
    store.blobs["contrats.json"] = json.dumps(doc | {"rows": 10_000, "file": "contrats/1111111111111111.parquet"}).encode()
    with pytest.raises(publish.PublishError, match="would go from 10000"):
        contrats.publish()


def test_a_file_changed_after_its_checks_is_not_published(made):
    contrats.run(*made)
    contrats.FILE.write_bytes(contrats.FILE.read_bytes() + b"x")
    with pytest.raises(publish.PublishError, match="is not the file"):
        contrats.publish(dry_run=True)


assert TOKEN  # imported for the store fixture's environment
