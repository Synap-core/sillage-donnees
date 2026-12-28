"""`sillage maison`: the common tables keep every row and every total, carry valid keys, and stop on a loss."""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sillage import contrats, maison, publish

ROOT = Path(__file__).resolve().parents[1]
BUYER, HOLDER, OTHER, COMMUNE = "200000001", "300000001", "300000002", "213300635"


def _contract(id, holder, amount, quality, *, status="entreprise", name=None, year=2025, cpv="45000000"):
    return {"id": id, "buyer_siret": BUYER + "00011", "buyer_siren": BUYER, "buyer_name": "Ville de Liège-sur-Mer", "buyer_dept": "33",
            "holder_siren": holder, "holder_name": name, "holder_status": status, "object": f"Objet {id}", "object_withheld": False,
            "amount": amount, "quality": quality, "reason": None if quality == "declared" else "accord-cadre", "doubt": None,
            "notice_id": None, "cpv": cpv, "procedure": "Appel d'offres ouvert", "nature": "Marché", "offers": 2, "notified": None, "year": year,
            "contract_amount": amount}


# A frozen extract: three declared amounts (1 000 + 500 + 200), one ceiling that is shown and never added, a holder that is not a public company.
ROWS = [_contract("c1", HOLDER, 1000.0, "declared", name="Alpha SAS"), _contract("c2", HOLDER, 500.0, "declared", name="Alpha SAS"),
        _contract("c3", HOLDER, 9_000_000.0, "ceiling", name="Alpha SAS"), _contract("c4", None, 200.0, "declared", status="nom-protege"),
        _contract("c5", OTHER, 50.0, "declared", name="Beta SARL", year=2026)]
LIEUX = [{"code": "33063", "nom": "Bordeaux", "departement": "33", "annee": 2025, "population": 260000, "depenses": 10, "fonctionnement": 8, "equipement": 2,
          "personnel": 5, "dette": 1, "strate": "10", "siren": COMMUNE, "epci_siren": "243300316", "epci_nom": "Bordeaux Métropole", "fusion": False}]
DECISIONS = [{"date": "2026-12-14", "type": "deliberation-sale", "siren": COMMUNE, "lieu": "33063", "titre": "Cession d'un terrain", "resultat": "unanimous",
              "source": "bordeaux-deliberations", "adresse": "https://www.bordeaux.fr/x", "ref": None},
             {"date": "2026-01-02", "type": "scrutin-text", "siren": None, "lieu": None, "titre": "Le projet de loi", "resultat": "adopted",
              "source": "an-scrutins", "adresse": "https://www.assemblee-nationale.fr/y", "ref": "12"}]


@pytest.fixture
def house(tmp_path):
    f = tmp_path / "contrats.parquet"
    pq.write_table(pa.Table.from_pylist(ROWS, schema=pa.schema([(c, t) for c, t in _types()])), f)
    con = duckdb.connect()
    maison.build_tables(con, f, LIEUX, DECISIONS, aides=False, agora=False, propriete=None, register=None, detector=None)
    yield con, f
    con.close()


def _types():
    s, b, n = pa.string(), pa.bool_(), pa.float64()
    return [("id", s), ("buyer_siret", s), ("buyer_siren", s), ("buyer_name", s), ("buyer_dept", s), ("holder_siren", s), ("holder_name", s),
            ("holder_status", s), ("object", s), ("object_withheld", b), ("amount", n), ("quality", s), ("reason", s), ("doubt", s),
            ("notice_id", s), ("cpv", s), ("procedure", s), ("nature", s), ("offers", pa.int32()), ("notified", pa.date32()), ("year", pa.int16()),
            ("contract_amount", n)]


def test_the_columns_of_the_contracts_file_are_the_ones_read():
    assert tuple(c for c, _ in _types()) == contrats.COLUMNS


def test_money_is_added_only_when_declared_and_the_ceiling_is_shown_not_added(house):
    con, _ = house
    rows = con.execute("SELECT receveur_siren, annee, lignes, montant_fiable, lignes_non_additionnees, montant_montre_max FROM t_argent "
                       "WHERE titre = 'contrat' ORDER BY annee, receveur_siren NULLS LAST").fetchall()
    assert rows == [(HOLDER, 2025, 3, 1500.0, 1, 9_000_000.0), (None, 2025, 1, 200.0, 0, None), (OTHER, 2026, 1, 50.0, 0, None)]


def test_every_check_passes_on_the_extract(house):
    con, f = house
    results, measured = maison.verify(con, f, aides=False, prop=False, previous=None)
    assert [r for r in results if not r[1]] == []
    assert measured["rows"]["argent"] == 3 and measured["rows"]["lieux"] == 1 and measured["rows"]["decisions"] == 2
    # the share without a key is measured: 1 of 5 contract lines has no receiving SIREN
    assert measured["sansCle"]["argent.receveur_siren"] == pytest.approx(0.2)
    assert measured["sansCle"]["argent.payeur_siren"] == 0
    assert measured["sansCle"]["decisions.siren"] == pytest.approx(0.5)


def test_a_name_is_kept_only_for_a_verified_siren(house):
    con, _ = house
    names = dict(con.execute("SELECT siren, nom FROM t_organisations").fetchall())
    assert names[BUYER] == "Ville de Liège-sur-Mer" and names[HOLDER] == "Alpha SAS" and names[COMMUNE] == "Bordeaux"
    assert "243300316" in names  # the intercommunality of the commune file
    flags = con.execute(f"SELECT acheteur, titulaire, commune FROM t_organisations WHERE siren = '{HOLDER}'").fetchall()
    assert flags == [(False, True, False)]
    assert con.execute("SELECT count(*) FROM t_organisations WHERE nom IS NOT NULL AND siren NOT IN (SELECT siren FROM verifiees)").fetchall() == [(0,)]


def test_the_search_column_is_the_one_the_service_reads(house):
    con, _ = house
    assert con.execute(f"SELECT mots FROM t_organisations WHERE siren = '{BUYER}'").fetchall() == [("ville de liege sur mer",)]
    service = (ROOT / "service" / "data.py").read_text()
    assert re.search(r'^FOLD = "(.*)"$', service, re.M).group(1) == maison.FOLD  # the question is cut like the column


def test_a_decision_has_a_stable_unique_id(house):
    con, _ = house
    ids = [i for (i,) in con.execute("SELECT id FROM t_decisions").fetchall()]
    assert len(set(ids)) == 2 and all(re.fullmatch(r"[0-9a-f]{16}", i) for i in ids)


def test_an_invalid_key_stops_the_run(house):
    con, f = house
    con.execute("INSERT INTO t_decisions VALUES ('2026-01-01', 'x', '12AB', NULL, 't', NULL, 's', 'a', 'dup1', 't')")
    results, _ = maison.verify(con, f, aides=False, prop=False, previous=None)
    assert ("maison: valid keys, one row per SIREN", False, "1 invalid, 0 duplicated") in results


def test_a_total_that_differs_from_its_source_stops_the_run(house):
    con, f = house
    con.execute("UPDATE t_argent SET montant_fiable = montant_fiable + 100 WHERE receveur_siren = '300000001'")
    results, _ = maison.verify(con, f, aides=False, prop=False, previous=None)
    assert [r[0] for r in results if not r[1]] == ["maison: contracts total and rows = the file"]


def test_a_table_that_loses_over_five_percent_of_its_rows_stops_the_run(house):
    con, f = house
    live = {"tables": {"argent": {"rows": 3}, "lieux": {"rows": 1}, "decisions": {"rows": 2}}}
    assert all(ok for _, ok, _ in maison.verify(con, f, aides=False, prop=False, previous=live)[0])
    live["tables"]["argent"]["rows"] = 4  # 3 of 4 rows: 25 % lost
    failed = [r for r in maison.verify(con, f, aides=False, prop=False, previous=live)[0] if not r[1]]
    assert failed == [("maison: argent keeps its rows", False, "4 -> 3")]
    live["tables"]["argent"]["rows"] = 20  # 3 of 20 is worse, and 19 of 20 (5 %) would pass
    assert [r for r in maison.verify(con, f, aides=False, prop=False, previous=live)[0] if not r[1]]


def test_the_ownership_table_is_read_if_it_is_there_and_passed_without_error_if_not(tmp_path):
    con = duckdb.connect()
    assert maison.read_propriete(con, None) is None
    assert maison.read_propriete(con, tmp_path / "absent.parquet") is None
    good = tmp_path / "propriete.parquet"
    pq.write_table(pa.Table.from_pylist([{c: None for c in maison.PROPRIETE_COLUMNS} | {"siren": HOLDER, "mere_siren": "900000001", "relation": "directe", "source": "gleif"}],
                                        schema=pa.schema([(c, pa.string()) for c in maison.PROPRIETE_COLUMNS])), good)
    assert maison.read_propriete(con, good) == good
    assert con.execute("SELECT siren FROM t_propriete").fetchall() == [(HOLDER,)]
    # the ownership job's own file: more columns, two dates; the house keeps the last accounts, else the start of the link
    from sillage import propriete as job

    raw = tmp_path / "raw.parquet"
    pq.write_table(pa.Table.from_pylist([{c: None for c in job.COLUMNS} | {"siren": HOLDER, "relation": "ultime", "source": "gleif", "date_relation": "2020-01-01", "date_comptes": d} for d in ("2025-12-31", None)],
                                        schema=pa.schema([(c, pa.string()) for c in job.COLUMNS])), raw)
    assert maison.read_propriete(con, raw) == raw
    assert tuple(c for c, *_ in con.execute("DESCRIBE t_propriete").fetchall()) == maison.PROPRIETE_COLUMNS
    assert con.execute("SELECT date FROM t_propriete ORDER BY date").fetchall() == [("2020-01-01",), ("2025-12-31",)]
    # control and direction are never mixed: a row whose relation and source do not go together stops the run
    mixed = tmp_path / "mixed.parquet"
    pq.write_table(pa.Table.from_pylist([{c: None for c in job.COLUMNS} | {"siren": HOLDER, "relation": "dirigee-par", "source": "gleif"}],
                                        schema=pa.schema([(c, pa.string()) for c in job.COLUMNS])), mixed)
    with pytest.raises(ValueError, match="mix control"):
        maison.read_propriete(con, mixed)
    direction = tmp_path / "direction.parquet"
    pq.write_table(pa.Table.from_pylist([{c: None for c in job.COLUMNS} | {"siren": HOLDER, "relation": "administree-par", "source": "annuaire", "qualite": "Administrateur"}],
                                        schema=pa.schema([(c, pa.string()) for c in job.COLUMNS])), direction)
    assert maison.read_propriete(con, direction) == direction
    assert con.execute("SELECT relation, qualite, source FROM t_propriete").fetchall() == [("administree-par", "Administrateur", "annuaire")]
    wrong = tmp_path / "wrong.parquet"
    pq.write_table(pa.table({"siren": ["1"]}), wrong)
    with pytest.raises(ValueError, match="columns"):
        maison.read_propriete(con, wrong)


def test_the_places_come_from_the_accounts_of_the_communes():
    main = {"years": [2024, 2025]}
    shard = {"department": "33", "communes": {"33063": {"name": "Bordeaux", "siren": COMMUNE, "group": {"siren": "243300316", "name": "Bordeaux Métropole"},
                                                       "stratum": "10", "population": [250000, 260000], "mergedYears": [2024],
                                                       "values": {k: [1, 2] for k in ("depenses", "fonctionnement", "equipement", "personnel", "dette")}}}}
    rows = maison.lieux_rows(main, {"communes/33.json": json.dumps(shard).encode(), "communes/index.json": b"[]"})
    assert [(r["code"], r["annee"], r["population"], r["fusion"]) for r in rows] == [("33063", 2024, 250000, True), ("33063", 2025, 260000, False)]


def test_decisions_name_nobody_and_carry_their_official_address():
    radar = {"decisions": {"rows": [{"date": "2026-12-14", "object": "Cession", "kind": "sale", "body": "ville", "result": "unanimous", "url": "https://b.test/1"},
                                    {"date": "2026-12-04", "object": "Bail", "kind": "lease", "body": "metropole", "result": "unanimous", "url": "https://b.test/2"}]}}
    ballots = [{"number": 3, "date": "2026-01-02", "title": "Le texte", "kind": "text", "result": "adopted", "url": "https://an.test/3"}]
    rows = maison.decision_rows(radar, ballots, {maison.BORDEAUX: (COMMUNE, "243300316")})
    assert [(r["siren"], r["adresse"]) for r in rows] == [(COMMUNE, "https://b.test/1"), ("243300316", "https://b.test/2"), (None, "https://an.test/3")]
    assert all(r["adresse"].startswith("https://") for r in rows)


def test_the_house_publishes_its_tables_and_never_the_leads():
    assert "pistes" not in maison.TABLES and not any("piste" in t for t in maison.TABLES)
    source = (ROOT / "src" / "sillage" / "maison.py").read_text()
    assert "leads" not in source.split("def publish")[1] and "pistes.run" not in source.split("def publish")[1]
    assert maison.OBJECT.fullmatch("maison/argent-0123456789abcdef.parquet") and not maison.OBJECT.fullmatch("maison/pistes-0123456789abcdef.parquet")


def test_the_pointer_of_the_house_is_refused_when_older():
    with pytest.raises(publish.PublishError):
        publish.refuse_older({"generatedAt": "2026-12-28T00:00:00Z"}, {"generatedAt": "2026-12-20T00:00:00Z"}, maison.POINTER)
