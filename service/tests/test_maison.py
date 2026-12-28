"""The data house for the pod: /v1/organisations, /v1/chercher, /v1/pistes, /v1/tables. No network: the store is a fake transport."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from starlette.testclient import TestClient

import app as service
import maison as house
import v1 as api
from acces import Keys
from magasin import Magasin
from sillage import pistes
from tests.test_v1 import HEADERS, KEY, World, data, world  # noqa: F401  (fixtures: the four contracts and the fake store)
from travaux import Travaux

S = pa.string()
ORG = pa.schema([("siren", S), ("nom", S), ("departement", S), ("acheteur", pa.bool_()), ("titulaire", pa.bool_()), ("commune", pa.bool_()),
                 ("beneficiaire_aide", pa.bool_()), ("representant_interets", pa.bool_()), ("mots", S)])
ARGENT = pa.schema([("payeur_siren", S), ("payeur_nom", S), ("receveur_siren", S), ("annee", pa.int16()), ("titre", S), ("nature", S),
                    ("domaine", S), ("departement", S), ("source", S), ("lignes", pa.int64()), ("montant_fiable", pa.float64()),
                    ("lignes_non_additionnees", pa.int64()), ("montant_montre_max", pa.float64())])
LIEUX = pa.schema([("code", S), ("nom", S), ("departement", S), ("annee", pa.int16()), ("population", pa.int64()), ("depenses", pa.int64()),
                   ("fonctionnement", pa.int64()), ("equipement", pa.int64()), ("personnel", pa.int64()), ("dette", pa.int64()), ("strate", S),
                   ("siren", S), ("epci_siren", S), ("epci_nom", S), ("fusion", pa.bool_())])
DECISIONS = pa.schema([("date", S), ("type", S), ("siren", S), ("lieu", S), ("titre", S), ("resultat", S), ("source", S), ("adresse", S),
                       ("id", S), ("mots", S)])
BUYER, HOLDER, COMMUNE = "200000001", "300000001", "213300635"
TABLES = {
    "organisations": (ORG, [
        {"siren": BUYER, "nom": "Ville de Liège-sur-Mer", "departement": "33", "acheteur": True, "titulaire": False, "commune": False,
         "beneficiaire_aide": False, "representant_interets": False, "mots": "ville de liege sur mer"},
        {"siren": HOLDER, "nom": "Alpha Bâtiment", "departement": None, "acheteur": False, "titulaire": True, "commune": False,
         "beneficiaire_aide": True, "representant_interets": False, "mots": "alpha batiment"},
        {"siren": COMMUNE, "nom": "Bordeaux", "departement": "33", "acheteur": False, "titulaire": False, "commune": True,
         "beneficiaire_aide": False, "representant_interets": False, "mots": "bordeaux"}]),
    "argent": (ARGENT, [
        {"payeur_siren": BUYER, "payeur_nom": None, "receveur_siren": HOLDER, "annee": 2025, "titre": "contrat", "nature": "montant-de-contrat",
         "domaine": "45", "departement": "33", "source": "decp", "lignes": 3, "montant_fiable": 1500.0, "lignes_non_additionnees": 1, "montant_montre_max": 9e6},
        {"payeur_siren": None, "payeur_nom": "ADEME", "receveur_siren": HOLDER, "annee": 2025, "titre": "aide", "nature": "montant-attribue",
         "domaine": None, "departement": None, "source": "ademe", "lignes": 1, "montant_fiable": 700.0, "lignes_non_additionnees": 0, "montant_montre_max": None}]),
    "lieux": (LIEUX, [
        {"code": "33063", "nom": "Bordeaux", "departement": "33", "annee": 2025, "population": 260000, "depenses": 1, "fonctionnement": 1, "equipement": 1,
         "personnel": 1, "dette": 1, "strate": "10", "siren": COMMUNE, "epci_siren": None, "epci_nom": None, "fusion": False}]),
    "decisions": (DECISIONS, [
        {"date": "2026-12-14", "type": "deliberation-sale", "siren": COMMUNE, "lieu": "33063", "titre": "Cession du terrain quai de Brazza", "resultat": "unanimous",
         "source": "bordeaux-deliberations", "adresse": "https://www.bordeaux.fr/actes/recherche?numero=2026%2F327", "id": "d1", "mots": "cession du terrain quai de brazza"}]),
}
LEAD = {"id": "dependance-fournisseur-0123456789ab", "regle": "dependance-fournisseur", "phrase": "Ville de Liège-sur-Mer a placé 97 % ...", "siren": BUYER,
        "lieu": None, "calcul": {"part": 0.97}, "preuves": [{"ligne": {"table": "argent"}, "adresse": "https://x.test"}],
        "explications": ["Un marché long."], "seuils": {"part_min": 0.9}, "date": "2026-12-28", "nouvelle": True, "vue_depuis": "2026-12-28"}


def make_house(tmp_path: Path, tables=TABLES) -> house.Maison:
    folder = tmp_path / "h" / "maison-test"
    folder.mkdir(parents=True)
    info = {"version": 1, "generatedAt": "2026-12-28T10:00:00Z", "tag": "test", "files": {}, "tables": {}, "sources": {"decp": {"date": "2026-12-25"}},
            "propriete": "absente (table faite par un autre travail)", "adresses": {"decp": "https://decp.test"}}
    for name, (schema, rows) in tables.items():
        f = folder / f"{name}.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), f)
        info["files"][name] = f"maison/{name}-x.parquet"
        info["tables"][name] = {"rows": len(rows), "bytes": f.stat().st_size, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                                "sansCle": {"siren": 0.0}}
    m = house.Maison("https://store.test", tmp_path / "h")
    m.load(folder, info)
    return m


def client(data, world, m, keys=f"pod={KEY}"):
    v1 = api.V1(Keys(keys), Magasin("https://store.test"), Travaux("", "Org/depot", "main"), transport=httpx.MockTransport(world))
    return TestClient(service.make_app(data, follow=False, per_minute=1000, v1=v1, maison=m))


@pytest.fixture
def web(tmp_path, data, world):
    m = make_house(tmp_path)
    m.leads, m.reports = [dict(LEAD)], [{"regle": "dependance-fournisseur", "statut": "evaluee", "nombre": 1},
                                        {"regle": "meme-groupe-chez-un-acheteur", "statut": "non evaluee", "pourquoi": "table absente : propriete", "nombre": None}]
    with client(data, world, m) as c:
        yield c


def get(web, path):
    return web.get(path, headers=HEADERS)


PATHS = [f"/v1/organisations/{BUYER}", "/v1/chercher?q=bordeaux", "/v1/pistes", f"/v1/pistes/{LEAD['id']}", "/v1/tables"]


@pytest.mark.parametrize("path", PATHS)
def test_every_house_route_needs_the_key(web, path):
    assert web.get(path).status_code == 401
    assert get(web, path).status_code == 200
    assert get(web, path).headers["cache-control"] == "no-store"


def test_an_organisation_is_told_with_what_it_receives_pays_and_the_leads_about_it(web):
    body = get(web, f"/v1/organisations/{HOLDER}").json()
    assert body["organisation"]["nom"] == "Alpha Bâtiment"
    assert {(r["titre"], r["montant_fiable"]) for r in body["contrats_et_aides_recus_par_annee"]} == {("contrat", 1500.0), ("aide", 700.0)}
    assert body["acheteurs_principaux"][0]["nom"] == "Ville de Liège-sur-Mer"
    assert body["financeurs_des_aides"][0]["autorite"] == "ADEME"
    assert body["propriete"]["disponible"] is False  # the ownership table is made by another job
    assert "dirigee_par" not in body["propriete"]
    assert body["fiche"].endswith(HOLDER)
    buyer = get(web, f"/v1/organisations/{BUYER}").json()
    assert [p["id"] for p in buyer["pistes"]] == [LEAD["id"]]
    assert buyer["fournisseurs_principaux"][0]["siren"] == HOLDER
    commune = get(web, f"/v1/organisations/{COMMUNE}").json()
    assert commune["comptes_de_la_commune"][0]["code"] == "33063" and commune["decisions"]["nombre"] == 1


def test_a_siret_is_read_as_its_siren_and_a_bad_number_or_an_unknown_one_is_said(web):
    assert get(web, f"/v1/organisations/{HOLDER}00011").json()["organisation"]["siren"] == HOLDER
    assert get(web, "/v1/organisations/12").status_code == 400
    assert get(web, "/v1/organisations/abc123456").status_code == 400
    assert get(web, "/v1/organisations/999999999").status_code == 404


def test_the_search_reads_every_table_and_never_runs_the_visitors_text(web):
    body = get(web, "/v1/chercher?q=Bordeaux").json()
    assert [r["code"] for r in body["resultats"]["lieux"]] == ["33063"]
    assert body["resultats"]["organisations"][0]["siren"] == COMMUNE
    assert body["resultats"]["decisions"] == []
    assert get(web, "/v1/chercher?q=brazza").json()["resultats"]["decisions"][0]["adresse"].startswith("https://www.bordeaux.fr")
    assert get(web, "/v1/chercher?q=ademe").json()["resultats"]["aides"][0]["autorite"] == "ADEME"
    assert get(web, "/v1/chercher?q=alpha&table=organisations").json()["resultats"].keys() == {"organisations"}
    evil = get(web, "/v1/chercher", ).status_code
    assert evil == 400  # q is required
    r = web.get("/v1/chercher", params={"q": "x'; DROP VIEW organisations; --"}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["resultats"]["organisations"] == []
    assert get(web, f"/v1/organisations/{BUYER}").status_code == 200  # still there
    for bad in ("q=a", "q=" + "b" * 201, "q=alpha&taille=900", "q=alpha&table=argent", "q=alpha&sql=1", "q=alpha&q=beta"):
        assert get(web, f"/v1/chercher?{bad}").status_code == 400, bad


def test_the_leads_are_listed_filtered_and_told_in_full(web):
    body = get(web, "/v1/pistes").json()
    assert body["total"] == 1 and body["pistes"][0]["nouvelle"] is True and body["pistes"][0]["preuves"] == 1
    assert "pas une accusation" in body["lecture"] or "ni une accusation" in body["lecture"]
    assert {r["regle"]: r["statut"] for r in body["regles"]}["meme-groupe-chez-un-acheteur"] == "non evaluee"
    assert get(web, "/v1/pistes?regle=dependance-fournisseur&nouvelle=oui").json()["total"] == 1
    assert get(web, f"/v1/pistes?siren={BUYER}").json()["total"] == 1
    assert get(web, f"/v1/pistes?siren={HOLDER}").json()["total"] == 0
    one = get(web, f"/v1/pistes/{LEAD['id']}").json()["piste"]
    assert one["explications"] == ["Un marché long."] and one["preuves"][0]["adresse"] == "https://x.test"
    assert get(web, "/v1/pistes/dependance-fournisseur-aaaaaaaaaaaa").status_code == 404
    for bad in ("regle=inconnue", "nouvelle=non", "siren=1", "lieu=1", "page=0", "x=1"):
        assert get(web, f"/v1/pistes?{bad}").status_code == 400, bad
    assert get(web, "/v1/pistes/DROP;TABLE").status_code == 400


def test_the_tables_say_what_the_house_holds(web):
    body = get(web, "/v1/tables").json()
    assert {t["nom"]: t["lignes"] for t in body["tables"]} == {"organisations": 3, "argent": 2, "lieux": 1, "decisions": 1}
    assert body["tables"][0]["part_sans_cle"] == {"siren": 0.0}
    assert body["propriete"].startswith("absente") and body["sources"]["decp"]["date"] == "2026-12-25"
    assert body["pistes"]["total"] == 1 and body["pistes"]["nouvelles"] == 1
    assert body["produit_le"] == "2026-12-28T10:00:00Z"


def test_before_the_tables_are_loaded_the_answer_is_come_back_later(data, world, tmp_path):
    with client(data, world, house.Maison("https://store.test", tmp_path / "vide")) as c:
        for path in PATHS:
            r = get(c, path)
            assert r.status_code == 503 and "message" in r.json(), path


def test_the_leads_are_not_written_down_only_their_ids_and_first_day(tmp_path, monkeypatch):
    named = dict(LEAD, phrase="Alpha Bâtiment a reçu 1 euro", calcul={"nom": "Alpha Bâtiment"})
    monkeypatch.setattr(pistes, "run", lambda *a, **k: ([dict(named)], [{"regle": "dependance-fournisseur", "statut": "evaluee", "nombre": 1}]))
    m = make_house(tmp_path)
    assert m.first_list is True and m.leads[0]["nouvelle"] is True
    for f in (tmp_path / "h").rglob("*"):
        if f.is_file() and f.suffix != ".parquet":
            assert "Alpha" not in f.read_text(), f"{f} holds a name"
    seen = json.loads((tmp_path / "h" / house.SEEN).read_text())
    assert seen == {LEAD["id"]: dt.date.today().isoformat()}
    # the next version of the tables: the same lead is no longer new, and keeps the day it was first listed
    m.load(tmp_path / "h" / "maison-test", m.info)
    assert m.first_list is False and m.leads[0]["nouvelle"] is False and m.leads[0]["vue_depuis"] == dt.date.today().isoformat()


def test_a_broken_rule_does_not_take_the_tables_down(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise pistes.RuleError("a rule broke")
    monkeypatch.setattr(pistes, "run", boom)
    m = make_house(tmp_path)
    assert m.ready and m.leads == [] and "a rule broke" in m.leads_error


def test_a_table_that_does_not_match_the_pointer_is_refused(tmp_path):
    folder = tmp_path / "h" / "maison-test"
    make_house(tmp_path)
    info = {"files": {"organisations": "x"}, "tables": {"organisations": {"rows": 99}}, "tag": "t"}
    with pytest.raises(ValueError, match="announced"):
        house.Maison("https://store.test", tmp_path / "h2").load(folder, info)


def test_a_table_name_that_is_not_ours_is_never_read(tmp_path):
    folder = tmp_path / "h" / "maison-test"
    make_house(tmp_path)
    with pytest.raises(ValueError, match="unknown table"):
        house.Maison("https://store.test", tmp_path / "h2").load(folder, {"files": {"../../etc/passwd": "x"}, "tables": {}, "tag": "t"})


def test_the_loaded_connection_reads_nothing_but_the_folder(tmp_path):
    m = make_house(tmp_path)
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    with pytest.raises(Exception):
        m.ask(f"SELECT * FROM read_csv('{secret}')")
    with pytest.raises(Exception):
        m.ask("SET memory_limit='4GB'")


def test_the_pointer_is_read_checked_and_swapped_in(tmp_path, monkeypatch):
    """refresh(): maison.json, then each file checked against its fingerprint; a wrong file stops it, the old one stays."""
    built = make_house(tmp_path)
    folder = tmp_path / "h" / "maison-test"
    files = {n: (folder / f"{n}.parquet").read_bytes() for n in TABLES}
    pointer = dict(built.info) | {"files": {n: f"maison/{n}-new.parquet" for n in files}}
    state = {"bad": False}

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/maison.json":
            return httpx.Response(200, json=pointer)
        n = re.search(r"maison/(\w+)-new", request.url.path).group(1)
        return httpx.Response(200, content=files[n] + (b"x" if state["bad"] else b""))

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(serve), **kw))
    m = house.Maison("https://store.test", tmp_path / "other")
    state["bad"] = True
    with pytest.raises(ValueError, match="not the one the pointer describes"):
        m.refresh()
    assert not m.ready
    state["bad"] = False
    assert m.refresh() is True and m.ready
    assert m.refresh() is False  # the same pointer: nothing to do


def test_control_and_direction_are_two_separate_questions_each_with_its_own_source():
    """An organisation's answer says « contrôlée par » (GLEIF) and « dirigée par » (annuaire) apart: no row can be in both lists."""
    import duckdb

    q = house.organisation_questions(HOLDER, True)
    assert {"controlee_par", "controle", "dirigee_par", "dirige"} <= set(q)
    con = duckdb.connect()
    cols = "siren, lei, nom, relation, mere_lei, mere_nom, mere_pays, mere_siren, raison_absence, date, qualite, source"
    con.execute(f"CREATE TABLE propriete ({', '.join(c.strip() + ' VARCHAR' for c in cols.split(','))})")
    con.execute(f"INSERT INTO propriete VALUES ('{HOLDER}', NULL, 'Alpha', 'directe', NULL, 'Mère SA', 'DE', '900000001', NULL, '2025-12-31', NULL, 'gleif'), "
                f"('{HOLDER}', NULL, 'Alpha', 'dirigee-par', NULL, 'Dirigeante SA', 'FR', '900000002', NULL, NULL, 'Président', 'annuaire')")
    run = lambda k: con.execute(q[k][0], q[k][1]).fetchall()  # noqa: E731
    assert [r[5] for r in run("controlee_par")] == ["Mère SA"] and [r[5] for r in run("dirigee_par")] == ["Dirigeante SA"]
    assert run("controle") == [] and run("dirige") == []
