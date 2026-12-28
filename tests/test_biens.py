"""Sillage Biens: public premises of Bordeaux, derived from a small committed extract (19 synthetic premises)."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from sillage import biens
from sillage.snapshot import Manifest

FIX = Path(__file__).parent / "fixtures" / "biens" / "locaux_33063.parquet"
URL = "https://example.test/dataset"


@pytest.fixture(scope="module")
def rows() -> list[dict]:
    columns, found = biens.read_rows(FIX)
    assert biens.check_columns(columns)[1]
    return found


@pytest.fixture
def snapshot(monkeypatch):
    monkeypatch.setattr(biens, "require", lambda sid: (FIX, Manifest(
        source=sid, url=URL, file=FIX.name, fetchedAt="2026-12-23T10:00:00Z", sha256="ab" * 32, bytes=1, lastUpdated="2026-11-17")))


def test_every_rule_has_its_counts(rows):
    _, stats = biens.select(rows)
    assert stats == {"rows": 18, "droppedNoSiren": 4, "droppedIndividual": 4, "outOfScopeNotPublic": 2,
                     "outOfScopeRight": 1, "premisesKept": 7}  # the 19th fixture row belongs to another city


def test_groups_premises_of_one_address_and_owner(rows):
    records, stats = biens.derive(rows, URL)
    assert stats["records"] == len(records) == 5
    palais = next(r for r in records if r["properties"]["adresse"].startswith("12 RUE DU PALAIS"))
    assert palais["title"] == "12 RUE DU PALAIS GALLIEN, Bordeaux (3 locaux)"
    assert palais["properties"]["reference-cadastrale"] == "33063000AB0008"
    assert palais["links"] == {"proprietaire": "insee-siren:213300635"}
    assert any(r["properties"]["adresse"].startswith("14 bis RUE") for r in records)  # indice B → bis


def test_ids_are_stable_and_unique(rows):
    records, _ = biens.derive(rows, URL)
    ids = [r["externalId"] for r in records]
    assert len(ids) == len(set(ids))
    assert "sillage-bien:33063:33063000AB0008:213300635:1234-12" in ids
    assert all(i.startswith("sillage-bien:33063:") for i in ids)
    assert records == biens.derive(list(reversed(rows)), URL)[0]  # the input order never matters


def test_no_natural_person_gets_through(rows):
    records, _ = biens.derive(rows, URL)
    text = json.dumps(records, ensure_ascii=False).upper()
    for name in ("DUPONT", "MARTIN", "DURAND", "SUCCESSION", "MONSIEUR", "EPOUX"):
        assert name not in text
    assert not any("552100554" in r["links"]["proprietaire"] for r in records)
    assert all(biens.valid_siren(r["links"]["proprietaire"][-9:]) for r in records)
    assert "U23691569" not in text  # fictitious number: dropped, not published


def test_the_scope_is_public_owners_only(rows):
    kept, _ = biens.select(rows)
    assert {r["numero_siren"] for r in kept} == {"213300635", "243300316", "263300626", "521747444"}
    assert {r["code_droit"] for r in kept} == {"P"}


def test_pod_fields_and_the_gate(rows):
    records, _ = biens.derive(rows, URL)
    doc = {"records": records}
    assert all(ok for _, ok, _ in biens.verify(doc))
    assert {r["profileSlug"] for r in records} == {"property"} and {r["space"] for r in records} == {"main"}
    assert all(set(r["properties"]) == {"adresse", "reference-cadastrale", "type", "source-url"} for r in records)
    bad = {"records": records + [dict(records[0])]}
    assert not dict((n, ok) for n, ok, _ in biens.verify(bad))["biens:externalId-unique"]
    bad = {"records": [{**records[0], "links": {"proprietaire": "insee-siren:U23691569"}}]}
    assert not dict((n, ok) for n, ok, _ in biens.verify(bad))["biens:proprietaire"]


def test_second_run_is_identical(snapshot, tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    assert all(ok for _, ok, _ in biens.run(a)) and all(ok for _, ok, _ in biens.run(b))
    da, db = json.loads(a.read_text()), json.loads(b.read_text())
    assert da["records"] == db["records"]
    assert sum(r["profileSlug"] == "property" for r in da["records"]) == 5
    assert da["methodVersion"] == 1
    assert da["sources"] == {"biens-personnes-morales": {"sha256": "ab" * 32, "lastUpdated": "2026-11-17",
                                                         "fetchedAt": "2026-12-23T10:00:00Z"}}


def test_a_column_change_is_caught_and_nothing_is_written(monkeypatch, tmp_path):
    changed = tmp_path / "locaux_33063.parquet"
    duckdb.connect().execute(  # the SIREN column is renamed upstream
        f"COPY (SELECT * EXCLUDE (numero_siren), numero_siren AS siren FROM read_parquet('{FIX}')) TO '{changed}' (FORMAT parquet)")
    monkeypatch.setattr(biens, "require", lambda sid: (changed, Manifest(
        source=sid, url=URL, file=changed.name, fetchedAt="x", sha256="y", bytes=1)))
    dest = tmp_path / "out" / "radar-biens.json"
    results = biens.run(dest)
    assert [(n, ok) for n, ok, _ in results] == [("schema:biens-personnes-morales", False)]
    assert "numero_siren" in results[0][2] and not dest.exists()


def test_the_collector_stops_without_httpfs(monkeypatch):
    from sillage.collectors import majic_pm

    class Con:
        def execute(self, sql, *a):
            raise OSError("no extension")

    monkeypatch.setattr(majic_pm, "connect", lambda: Con())
    with pytest.raises(RuntimeError, match="not downloaded"):
        majic_pm.remote_connection()


def test_every_owner_has_a_bare_record(rows):
    records, _ = biens.derive(rows, URL)
    named = biens.owners(rows)
    assert {o["externalId"] for o in named} == {r["links"]["proprietaire"] for r in records}
    assert all(o["title"] and not o["properties"] and not o["links"] for o in named)  # nothing that could overwrite
