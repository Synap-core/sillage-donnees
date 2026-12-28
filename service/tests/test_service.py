from __future__ import annotations

import datetime as dt
import hashlib

import duckdb
import pytest
from starlette.testclient import TestClient

import app as service
import questions
from data import FOLD, Data, TooSlow

ROWS = """
 ('A1','11111111100011','111111111','Ville de Liège-sur-Mer','33','100000001','DURAND BÂTIMENT','entreprise','Réfection de l''école Jules Ferry',false,1000.0,'declared',NULL,NULL,NULL,'45000000','MAPA','Marché',1,DATE '2025-03-01',2025,1000.0),
 ('A2','11111111100011','111111111','Ville de Liège-sur-Mer','33','200000002','GAZ SA','entreprise','Fourniture de gaz',false,900000.0,'declared',NULL,'montant-eleve','25-1','09100000','AO','Marché',4,DATE '2026-01-05',2026,900000.0),
 ('A3','22222222200022','222222222','Département X','2A','200000002','GAZ SA','entreprise','Accord-cadre de gaz',false,5000000.0,'ceiling','accord-cadre',NULL,NULL,'09100000','AO','Accord-cadre',2,DATE '2026-02-05',2026,5000000.0),
 ('A4/b','22222222200022','222222222',NULL,'2A',NULL,NULL,'nom-protege',NULL,true,50.0,'declared',NULL,NULL,NULL,NULL,NULL,NULL,NULL,DATE '2024-02-05',2024,50.0)
"""
COLS = ("id,buyer_siret,buyer_siren,buyer_name,buyer_dept,holder_siren,holder_name,holder_status,object,object_withheld,amount,"
        "quality,reason,doubt,notice_id,cpv,procedure,nature,offers,notified,year,contract_amount")


@pytest.fixture
def data(tmp_path):
    f = tmp_path / "c.parquet"
    duckdb.execute(f"COPY (SELECT * FROM (VALUES {ROWS}) t({COLS})) TO '{f}' (FORMAT parquet)")
    d = Data("http://unused", tmp_path / "db")
    d.folder.mkdir()
    d.load(f, {"version": 1, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "rows": 4, "window": {"from": "2024-02-05", "to": "2026-02-05"},
               "generatedAt": "2026-12-25T00:00:00Z", "source": {"label": "DECP"}})
    return d


@pytest.fixture
def web(data):
    with TestClient(service.make_app(data, follow=False, per_minute=1000)) as c:
        yield c


def ids(r):
    assert r.status_code == 200, r.text
    return [c["id"] for c in r.json()["contrats"]]


@pytest.mark.parametrize("query, expected", [
    ("", ["A3", "A2", "A1", "A4/b"]), ("tri=montant", ["A3", "A2", "A1", "A4/b"]),
    ("q=ECOLE liege", ["A1"]), ("q=école bâtiment", ["A1"]), ("q=coles", []), ("q=gaz", ["A3", "A2"]),
    ("acheteur=111 111 111", ["A2", "A1"]), ("acheteur=22222222200022&annee=2026", ["A3"]), ("titulaire=200000002", ["A3", "A2"]),
    ("departement=2a", ["A3", "A4/b"]), ("domaine=45", ["A1"]), ("du=2026-01-01&au=2026-01-31", ["A2"]),
    ("min=1000&max=900000", ["A2", "A1"]), ("montant=plafond", ["A3"]), ("a_verifier=oui", ["A2"]), ("offre_unique=oui", ["A1"]),
    ("taille=1&page=2", ["A2"]),
])
def test_filters(web, query, expected):
    assert ids(web.get(f"/contrats?{query}")) == expected


def test_a_total_never_adds_a_ceiling_and_the_source_comes_with_it(web):
    r = web.get("/contrats?titulaire=200000002").json()
    assert r["total"] == {"lignes": 2, "contrats": 2, "total_declare": 900000.0}
    assert r["source"] and r["limites"] and r["periode"]["to"] == "2026-02-05"
    by = web.get("/compter?par=titulaire").json()["lignes"]
    assert [(x["cle"], x["nom"], x["total_declare"]) for x in by] == [("200000002", "GAZ SA", 900000.0), ("100000001", "DURAND BÂTIMENT", 1000.0)]
    assert [x["cle"] for x in web.get("/compter").json()["lignes"]] == [2026, 2025, 2024]


def test_one_contract_and_a_slash_in_its_number(web):
    r = web.get("/contrats/22222222200022/A4/b").json()["titulaires"][0]
    assert r["holder_name"] is None and r["holder_status"] == "nom-protege" and r["object_withheld"] is True
    assert r["notified"] == dt.date(2024, 2, 5).isoformat()
    assert web.get("/contrats/22222222200022/nope").status_code == 404


@pytest.mark.parametrize("path", [
    "/contrats?acheteurs=1", "/contrats?annee=20x6", "/contrats?annee=²²²²", "/contrats?min=-1", "/contrats?tri=1;drop", "/contrats?q=a",
    "/contrats?taille=101", "/contrats?page=9999&taille=100", "/contrats?acheteur=12", "/contrats?du=hier", "/compter?par=sql",
    "/contrats?q=" + "a" * 201, "/contrats?annee=2025&annee=2026", "/contrats?departement=%27", "/contrats/12/A1", "/contrats?a_verifier=non",
])
def test_a_question_that_cannot_be_read_is_said(web, path):
    r = web.get(path)
    assert r.status_code == 400 and r.json()["erreur"]


def test_a_value_is_never_sql(web):
    assert ids(web.get("/contrats", params={"q": "gaz' OR 1=1 --"})) == []
    assert web.get("/contrats/22222222200022/x' OR '1'='1").status_code == 404


def test_only_get(web):
    assert web.post("/contrats").status_code == 405


def test_the_database_cannot_read_files_nor_be_written(data):
    for sql in ("SELECT * FROM read_text('/etc/passwd')", "DELETE FROM contrats", "SET threads=8"):
        with pytest.raises(duckdb.Error):
            data.ask(sql)


def test_one_visitor_is_limited_by_the_address_the_proxy_wrote(data):
    with TestClient(service.make_app(data, follow=False, per_minute=2)) as c:
        codes = [c.get("/contrats", headers={"x-forwarded-for": f"6.6.6.{i}, 1.1.1.1"}).status_code for i in range(3)]
        assert codes == [200, 200, 429]
        assert c.get("/contrats", headers={"x-forwarded-for": "2.2.2.2"}).status_code == 200


def test_not_loaded_yet(tmp_path):
    with TestClient(service.make_app(Data("http://unused", tmp_path), follow=False)) as c:
        assert c.get("/contrats").status_code == 503 and c.get("/sante").status_code == 503


def test_a_question_too_long_is_stopped(data, monkeypatch):
    monkeypatch.setattr("data.QUERY_SECONDS", 0.2)
    with pytest.raises(TooSlow):
        data.ask("SELECT sum(a.range * b.range) FROM range(10000000) a, range(100000) b")


def test_a_new_file_replaces_the_old_one_and_a_wrong_count_does_not(data, tmp_path):
    f = tmp_path / "n.parquet"
    duckdb.execute(f"COPY (SELECT * FROM (VALUES {ROWS}) t({COLS}) WHERE id = 'A1') TO '{f}' (FORMAT parquet)")
    with pytest.raises(ValueError):
        data.load(f, data.info | {"sha256": "b" * 64, "rows": 9})
    assert len(data.ask("SELECT * FROM contrats")) == 4
    data.load(f, data.info | {"sha256": "c" * 64, "rows": 1})
    assert len(data.ask("SELECT * FROM contrats")) == 1
    assert len(list(data.folder.glob("contrats-*.duckdb"))) == 1


@pytest.mark.parametrize("text", ["École  d'été — n°12", "MAÎTRISE D’ŒUVRE", "Lot n° 3 : 1ʳᵉ tranche, 25 m² (½)", "Çà et là", "Straße"])
def test_the_search_cuts_words_as_the_file_does(text):
    in_file = duckdb.execute(f"SELECT {FOLD.format('?')}", [text]).fetchall()[0][0]
    assert questions.fold(text) == in_file.split()
