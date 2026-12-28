"""`sillage propriete`: the contract mirror, the readers of the three GLEIF copies on small frozen extracts, the links, the
chains, and every check that stops the run. The LEIs of Colas, Colas France and Bouygues are the real ones (read on the API of
GLEIF on 2026-12-28: Colas France says NON_PUBLIC for both its parents, Colas SA is consolidated by Bouygues); the other
entities are invented."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import zipfile

import pyarrow.parquet as pq
import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import models_propriete as m
from sillage import propriete as pr
from sillage.config import ROOT
from sillage.manifest import load_sources

TODAY = dt.date(2026, 12, 28)
COLAS_FR, COLAS, BOUYGUES = "9695003E10THGPLJZJ80", "969500DZBBMYHB8NAM93", "969500MOCLNQFNZN0D63"
S_COLAS_FR, S_COLAS, S_BOUYGUES = "329338883", "552025314", "572015246"
FUND, OTIS_FR, OTIS_US, PERSON_CO, ORPHAN, FUND_MGR = ("F" * 20, "O" * 20, "U" * 20, "P" * 20, "Q" * 20, "M" * 20)
LISTING = {"date": "2026-12-28", "url": "https://goldencopy.gleif.org/", "records": 0}


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "propriete.ts").read_text())
    return {hit[1]: _fields(hit[2]) for hit in re.finditer(r"export interface (\w+) \{(.*?)\n\}", ts, re.S)}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_interface_mirrored(name):
    errors: list[str] = []
    _compare(name, _interfaces()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"PROPRIETE_VERSION = {m.PROPRIETE_VERSION};" in (ROOT / "contract" / "propriete.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model) and x != "Model"} == set(_interfaces())


# ─── SIREN ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,want", [
    (S_COLAS, S_COLAS), ("552 025 314", S_COLAS), ("552.025.314", S_COLAS), (" 572015246 ", S_BOUYGUES),
    ("55202531", None), ("5520253145", None), ("552025315", None), ("12345678A", None), ("N/A", None), ("", None), (None, None),
    ("000000000", None), ("FR552025314", None),
])
def test_clean_siren(raw, want):
    assert pr.clean_siren(raw) == want


# ─── The readers ───────────────────────────────────────────────────────────────

def _csv(columns: list[str], rows: list[dict]) -> io.BytesIO:
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return io.BytesIO(out.getvalue().encode())


def edge_row(child, parent, kind="IS_DIRECTLY_CONSOLIDATED_BY", status="ACTIVE", start="2017-12-31T23:00:00Z", end="2018-12-30T23:00:00Z", types=("LEI", "LEI")):
    return {"Relationship.StartNode.NodeID": child, "Relationship.StartNode.NodeIDType": types[0], "Relationship.EndNode.NodeID": parent,
            "Relationship.EndNode.NodeIDType": types[1], "Relationship.RelationshipType": kind, "Relationship.RelationshipStatus": status,
            "Relationship.Period.1.startDate": start, "Relationship.Period.1.endDate": "", "Relationship.Period.1.periodType": "RELATIONSHIP_PERIOD",
            "Relationship.Period.2.startDate": start, "Relationship.Period.2.endDate": end, "Relationship.Period.2.periodType": "ACCOUNTING_PERIOD"}


def ent_row(lei, name, country="FR", siren="", category="GENERAL", status="ACTIVE", reg="ISSUED", authority="RA000189"):
    return {"LEI": lei, "Entity.LegalName": name, "Entity.LegalAddress.Country": country,
            "Entity.RegistrationAuthority.RegistrationAuthorityID": authority if siren else "",
            "Entity.RegistrationAuthority.RegistrationAuthorityEntityID": siren, "Entity.EntityCategory": category,
            "Entity.EntityStatus": status, "Registration.RegistrationStatus": reg}


def exc_row(lei, kind, reason):
    return {"LEI": lei, "Exception.Category": kind, "Exception.Reason.1": reason, "Exception.Reference.1": "NOM D'UNE PERSONNE"}


EDGES = [
    edge_row(COLAS, BOUYGUES), edge_row(COLAS, BOUYGUES, "IS_ULTIMATELY_CONSOLIDATED_BY"),
    edge_row(OTIS_FR, OTIS_US), edge_row(OTIS_FR, OTIS_US, "IS_ULTIMATELY_CONSOLIDATED_BY", start="2019-01-01T00:00:00+01:00"),
    edge_row(FUND, FUND_MGR, "IS_FUND-MANAGED_BY"),            # managed, not owned: never read
    edge_row(ORPHAN, BOUYGUES, status="INACTIVE"),               # ended
    edge_row(ORPHAN, BOUYGUES, types=("LEI", "OTHER")),          # not between two LEIs
]
EXCEPTIONS = [
    exc_row(COLAS_FR, "DIRECT_ACCOUNTING_CONSOLIDATION_PARENT", "NON_PUBLIC"),
    exc_row(COLAS_FR, "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT", "NON_PUBLIC"),
    exc_row(BOUYGUES, "DIRECT_ACCOUNTING_CONSOLIDATION_PARENT", "NO_KNOWN_PERSON"),
    exc_row(BOUYGUES, "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT", "NO_KNOWN_PERSON"),
    exc_row(PERSON_CO, "DIRECT_ACCOUNTING_CONSOLIDATION_PARENT", "NATURAL_PERSONS"),
    exc_row(PERSON_CO, "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT", "NATURAL_PERSONS"),
    exc_row(FUND, "SOMETHING_ELSE", "NON_PUBLIC"),
]
ENTITIES = [
    ent_row(COLAS_FR, "COLAS FRANCE", siren=S_COLAS_FR), ent_row(COLAS, "COLAS SA", siren=S_COLAS), ent_row(BOUYGUES, "BOUYGUES", siren="572 015 246"),
    ent_row(OTIS_FR, "OTIS EXEMPLE", siren="542107800"), ent_row(OTIS_US, "OTIS WORLDWIDE EXEMPLE", country="US"),
    ent_row(PERSON_CO, "MADAME EXEMPLE ENTREPRENEUR", siren="123456782", category="SOLE_PROPRIETOR"),
    ent_row(FUND, "FONDS EXEMPLE", category="FUND"),                                 # French, no SIREN: out of the table
    ent_row(ORPHAN, "ORPHELINE EXEMPLE", siren="999999998", status="INACTIVE", reg="LAPSED"),
    ent_row("Z" * 20, "ETRANGERE SANS LIEN", country="DE"),                           # foreign and nobody's parent: dropped
    ent_row("Y" * 20, "FAUX SIREN", siren="12345678"),                                 # a SIREN of 8 digits
    ent_row("X" * 20, "AUTRE REGISTRE", siren="552025314", authority="RA000999"),    # not a French business register
    ent_row("R" * 20, "ENTREPRISE AU GREFFE", siren="542 107 651", authority="RA000192"),  # the trade register writes spaces
    ent_row("W" * 20, "FONDS NEUF CHIFFRES", siren="552025314", category="FUND", authority="RA000190"),  # a fund code is not a SIREN
]


def read(fn, columns, rows, *extra):
    return fn(_csv(columns, rows), *extra)


@pytest.fixture(scope="module")
def world():
    edges, _ = read(pr.read_edges, pr.EDGE_COLUMNS, EDGES)
    exceptions, _ = read(pr.read_exceptions, pr.EXC_COLUMNS, EXCEPTIONS)
    entities, _ = read(pr.read_entities, pr.ENTITY_COLUMNS, ENTITIES, {e.parent for e in edges})
    return entities, edges, exceptions


def test_edges_keep_active_consolidation_between_two_leis(world):
    _, edges, _ = world
    got, rows = pr.read_edges(_csv(pr.EDGE_COLUMNS, EDGES))
    assert rows == len(EDGES)
    assert {(e.child, e.parent, e.kind) for e in got} == {(COLAS, BOUYGUES, "directe"), (COLAS, BOUYGUES, "ultime"),
                                                           (OTIS_FR, OTIS_US, "directe"), (OTIS_FR, OTIS_US, "ultime")}
    assert next(e for e in got if e.child == OTIS_FR and e.kind == "ultime").since == "2019-01-01"
    assert next(e for e in got if e.child == COLAS and e.kind == "directe").accounts_to == "2018-12-30"
    assert FUND not in {e.child for e in got}  # a fund manager is not an owner


def test_exceptions_by_level_and_never_the_reference(world):
    _, _, exceptions = world
    assert exceptions[(COLAS_FR, "directe")] == "NON_PUBLIC" and exceptions[(PERSON_CO, "ultime")] == "NATURAL_PERSONS"
    assert (FUND, "directe") not in exceptions and len(exceptions) == 6
    assert "Exception.Reference.1" not in pr.EXC_COLUMNS  # the reference may be the name of a person


def test_entities_french_or_parent_with_a_valid_siren_of_the_insee_register(world):
    entities, _, _ = world
    assert set(entities) == {COLAS_FR, COLAS, BOUYGUES, OTIS_FR, OTIS_US, PERSON_CO, FUND, ORPHAN, "Y" * 20, "X" * 20, "R" * 20, "W" * 20}  # the German one is out
    assert entities[BOUYGUES].siren == S_BOUYGUES  # spaces cleaned
    assert entities[OTIS_US].siren is None and entities[OTIS_US].country == "US"
    assert entities["Y" * 20].siren is None and entities["X" * 20].siren is None and entities[FUND].siren is None
    assert entities["R" * 20].siren == "542107651" and entities["W" * 20].siren is None


def test_a_copy_that_changes_shape_stops():
    with pytest.raises(pr.ShapeError):
        pr.read_edges(_csv(pr.EDGE_COLUMNS[:-1], EDGES))
    with pytest.raises(pr.ShapeError):
        pr.read_entities(_csv(pr.ENTITY_COLUMNS[:-1], ENTITIES), set())
    with pytest.raises(pr.ShapeError):
        pr.read_exceptions(_csv(["LEI", "Exception.Category"], EXCEPTIONS))


# ─── The links ─────────────────────────────────────────────────────────────────

def rows_of(world):
    entities, edges, exceptions = world
    return pr.link_rows(entities, pr.edges_by_child(edges), exceptions, "2026-12-28")


def find(rows, siren, relation):
    return next(r for r in rows if r["siren"] == siren and r["relation"] == relation)


def test_link_rows_a_parent_or_the_reason(world):
    rows = rows_of(world)
    assert {r["siren"] for r in rows} == {S_COLAS_FR, S_COLAS, S_BOUYGUES, "542107800", "123456782", "999999998", "542107651"}  # only valid SIREN
    assert len(rows) == 14  # two levels each
    d = find(rows, S_COLAS, "directe")
    assert (d["mere_lei"], d["mere_nom"], d["mere_pays"], d["mere_siren"], d["raison_absence"]) == (BOUYGUES, "BOUYGUES", "FR", S_BOUYGUES, None)
    assert d["date_relation"] == "2017-12-31" and d["date_comptes"] == "2018-12-30" and d["date_source"] == "2026-12-28"
    o = find(rows, "542107800", "ultime")
    assert (o["mere_pays"], o["mere_siren"], o["mere_nom"]) == ("US", None, "OTIS WORLDWIDE EXEMPLE")
    n = find(rows, S_COLAS_FR, "directe")
    assert n["mere_lei"] is None and n["raison_absence"] == "NON_PUBLIC"
    assert find(rows, S_BOUYGUES, "ultime")["raison_absence"] == "NO_KNOWN_PERSON"
    assert find(rows, "999999998", "directe")["raison_absence"] == pr.NOT_DECLARED  # neither a link nor a reason: said so
    assert find(rows, "999999998", "directe")["statut_lei"] == "LAPSED"


def test_an_individual_entrepreneur_has_no_name_and_a_reason_of_persons(world):
    rows = rows_of(world)
    r = find(rows, "123456782", "ultime")
    assert r["nom"] is None and r["categorie"] == "SOLE_PROPRIETOR" and r["raison_absence"] == "NATURAL_PERSONS"
    assert all("EXEMPLE ENTREPRENEUR" not in json.dumps(x) for x in rows)


def test_a_sole_proprietor_parent_loses_its_name(world):
    entities, edges, exceptions = world
    edges = [*edges, pr.Edge(COLAS_FR, PERSON_CO, "directe", None, None)]
    rows = pr.link_rows(entities, pr.edges_by_child(edges), exceptions, "2026-12-28")
    r = find(rows, S_COLAS_FR, "directe")
    assert r["mere_lei"] == PERSON_CO and r["mere_nom"] is None and r["mere_categorie"] == "SOLE_PROPRIETOR"


def test_parquet_round_trip(world, tmp_path):
    rows = rows_of(world)
    pr.write_parquet(rows, tmp_path / "maison" / "propriete.parquet")
    table = pq.read_table(tmp_path / "maison" / "propriete.parquet")
    assert table.column_names == pr.COLUMNS and table.num_rows == len(rows)
    assert sorted(table.column("siren").to_pylist())[:1] == ["123456782"]
    assert not (tmp_path / "maison" / "propriete.parquet.part").exists()


# ─── The chains of the companies followed ──────────────────────────────────────

def tracked(*sirens):
    names = {S_COLAS_FR: "COLAS FRANCE", S_COLAS: "COLAS SA", S_BOUYGUES: "BOUYGUES", "542107800": "OTIS EXEMPLE", "123456782": "ENTREPRENEUR EXEMPLE",
             "111111118": "SANS IDENTIFIANT EXEMPLE"}
    return [{"siren": s, "name": names[s], "total": float(1000 * (10 - i))} for i, s in enumerate(sirens)]


def views(world, *sirens):
    entities, edges, exceptions = world
    by_child, by_siren = pr.edges_by_child(edges), pr.index_by_siren(entities)
    return {c["siren"]: pr.company_view(c, entities, by_child, exceptions, by_siren) for c in tracked(*sirens)}


def test_chain_foreign_parent_french_parent_reason_and_no_identifier(world):
    v = views(world, S_COLAS_FR, S_COLAS, S_BOUYGUES, "542107800", "123456782", "111111118")
    c = v[S_COLAS]
    assert c["status"] == "relie" and c["direct"]["lei"] == BOUYGUES and c["ultimate"]["siren"] == S_BOUYGUES
    assert [n["name"] for n in c["chain"]] == ["BOUYGUES"] and c["reasonDirect"] is None
    o = v["542107800"]
    assert o["ultimate"]["country"] == "US" and o["ultimate"]["siren"] is None and o["chain"][0]["country"] == "US"
    f = v[S_COLAS_FR]  # the entity that says NON_PUBLIC is not "without parent"
    assert f["status"] == "sans-lien" and f["direct"] is None and f["chain"] == [] and f["reasonUltimate"]["code"] == "NON_PUBLIC"
    assert "n'est pas publique" in f["reasonUltimate"]["label"] or "pas publique" in f["reasonUltimate"]["label"]
    assert v[S_BOUYGUES]["reasonUltimate"]["code"] == "NO_KNOWN_PERSON" and v[S_BOUYGUES]["status"] == "sans-lien"
    assert v["123456782"]["reasonDirect"]["code"] == "NATURAL_PERSONS" and v["123456782"]["category"] == "SOLE_PROPRIETOR"
    assert v["111111118"] == {"siren": "111111118", "name": "SANS IDENTIFIANT EXEMPLE", "total": 5000.0, "lei": None, "category": None,
                              "status": "sans-lei", "direct": None, "ultimate": None, "chain": [], "reasonDirect": None, "reasonUltimate": None}


def test_chain_climbs_then_stops_on_a_loop_and_on_the_cap():
    ents = {f"{i:020d}": pr.Entity(f"{i:020d}", f"G{i}", "FR", "GENERAL", None, "ACTIVE", "ISSUED") for i in range(12)}
    ents["00000000000000000000"] = pr.Entity("0" * 20, "A", "FR", "GENERAL", "552025314", "ACTIVE", "ISSUED")
    chain = [pr.Edge(f"{i:020d}", f"{i + 1:020d}", "directe", None, None) for i in range(11)]
    v = pr.company_view({"siren": "552025314", "name": "A", "total": 1.0}, ents, pr.edges_by_child(chain), {}, pr.index_by_siren(ents))
    assert len(v["chain"]) == pr.CHAIN_MAX
    loop = [pr.Edge("0" * 20, f"{1:020d}", "directe", None, None), pr.Edge(f"{1:020d}", "0" * 20, "directe", None, None)]
    v = pr.company_view({"siren": "552025314", "name": "A", "total": 1.0}, ents, pr.edges_by_child(loop), {}, pr.index_by_siren(ents))
    assert [n["lei"] for n in v["chain"]] == [f"{1:020d}"]


def test_one_lei_per_siren_the_active_issued_one():
    a = pr.Entity("A" * 20, "X", "FR", "GENERAL", "552025314", "ACTIVE", "LAPSED")
    b = pr.Entity("B" * 20, "X", "FR", "GENERAL", "552025314", "ACTIVE", "ISSUED")
    c = pr.Entity("C" * 20, "X", "FR", "GENERAL", "552025314", "INACTIVE", "ISSUED")
    assert pr._pick([a, b, c], set()).lei == "B" * 20
    assert pr._pick([a, c], set()).lei == "C" * 20  # the registration status comes first: an issued LEI beats a lapsed one
    assert pr._pick([pr.Entity("B" * 20, "X", "FR", "GENERAL", "552025314", "ACTIVE", "ISSUED"), pr.Entity("A" * 20, "X", "FR", "GENERAL", "552025314", "ACTIVE", "ISSUED")], {"B" * 20}).lei == "B" * 20  # then the one that has a link
    assert pr._pick([b, pr.Entity("0" * 20, "X", "FR", "GENERAL", "552025314", "ACTIVE", "ISSUED")], set()).lei == "0" * 20  # tie: smallest code


# ─── The page and its checks ───────────────────────────────────────────────────

def lead(siren, name, quality="Président de SAS", role="dirige"):
    return {"siren": siren, "name": name, "quality": quality, "role": role}


# the annuaire, in small: Colas France is directed by Colas SA (GLEIF says NON_PUBLIC), Colas SA by Bouygues (GLEIF says the same),
# Otis by a French holding (GLEIF says a US parent), the entrepreneur has only a board member, the last is not found
CACHE = {S_COLAS_FR: {"at": "2026-12-28", "found": True, "links": [lead(S_COLAS, "COLAS SA")]},
         S_COLAS: {"at": "2026-12-28", "found": True, "links": [lead(S_BOUYGUES, "BOUYGUES")]},
         "542107800": {"at": "2026-12-28", "found": True, "links": [lead("999999998", "HOLDING EXEMPLE", "Gérant")]},
         "123456782": {"at": "2026-12-28", "found": True, "links": [lead("111111118", "SOCIETE EXEMPLE", "Administrateur", "siege")]}}
LEADERSHIP = {"cache": CACHE, "date": "2026-12-28"}


@pytest.fixture
def small(monkeypatch, world):
    monkeypatch.setattr(pr, "MIN_TRACKED", 1)
    entities, edges, exceptions = world
    body, rows = pr.derive(entities, edges, exceptions, tracked(S_COLAS_FR, S_COLAS, "542107800", "123456782", "111111118"), LISTING | {"date": "2026-12-28"},
                           "2026-12-28T10:00:00Z", "2026-12-28T10:00:00Z", LEADERSHIP)
    return body, rows


def failed(body, today=TODAY):
    return {n.split(":", 1)[1] for n, ok, _ in pr.verify(body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode(), today) if not ok}


def test_the_page_passes_its_checks_and_counts_what_it_covers(small):
    body, rows = small
    assert failed(body) == set()
    doc = json.loads(body)
    c = doc["coverage"]
    assert (c["tracked"], c["withLei"], c["linked"], c["withoutLei"], c["withoutLink"]) == (5, 4, 2, 1, 2)
    assert c["linkedDirect"] == 2 and c["linkedUltimate"] == 2 and c["foreignTop"] == 1 and c["frenchTop"] == 1
    assert [r["code"] for r in c["byReason"]] == ["NATURAL_PERSONS", "NON_PUBLIC"]
    a = c["amount"]  # 10000, 9000, 8000, 7000, 6000 euros, in the order given: Colas France is 10000
    assert (a["total"], a["linked"], a["withoutLink"], a["withoutLei"]) == (40000.0, 17000.0, 17000.0, 6000.0)
    assert (a["foreignTop"], a["frenchTop"]) == (8000.0, 9000.0)
    assert [x["country"] for x in c["byCountry"]] == ["FR", "US"]
    assert c["perimeter"]["frEntities"] == 7 and c["perimeter"]["frLinks"] == 4 and c["perimeter"]["frWithReason"] == 10
    assert [x["siren"] for x in doc["companies"]] == [S_COLAS_FR, S_COLAS, "542107800", "123456782", "111111118"]  # biggest first
    assert doc["source"]["licence"].startswith("CC0") and doc["source"]["date"] == "2026-12-28"
    assert {r["code"] for r in doc["reasons"]} >= set(pr.REASONS)
    assert len(body) < pr.MAX_BYTES


def test_two_sources_apart_and_what_they_say_together(small):
    body, rows = small
    doc = json.loads(body)
    by = {c["siren"]: c for c in doc["companies"]}
    f = by[S_COLAS_FR]  # GLEIF: NON_PUBLIC. Annuaire: directed by Colas SA, itself directed by Bouygues.
    assert f["status"] == "sans-lien" and f["direct"] is None and f["chain"] == []  # GLEIF's own fields do not take the annuaire's links
    assert f["direction"]["status"] == "dirigee" and [n["name"] for n in f["direction"]["chain"]] == ["COLAS SA", "BOUYGUES"]
    assert f["direction"]["top"]["siren"] == S_BOUYGUES and f["direction"]["chain"][0]["quality"] == "Président de SAS"
    assert [(t["source"], t["relation"], t["name"]) for t in f["combined"]] == [("annuaire", "dirigee-par", "COLAS SA"), ("gleif", "consolidee-par", "BOUYGUES")]
    assert f["agreement"] == "direction-seule"
    c = by[S_COLAS]
    assert c["agreement"] == "meme-mere" and [t["source"] for t in c["combined"]] == ["gleif"]
    o = by["542107800"]  # two different mothers: both are shown
    assert o["agreement"] == "differentes" and o["direct"]["country"] == "US" and o["direction"]["chain"][0]["name"] == "HOLDING EXEMPLE"
    assert [t["country"] for t in o["combined"]] == ["US"]  # a foreign parent has no SIREN to climb: the chain ends
    e = by["123456782"]  # a board member is not a leader
    assert e["direction"]["status"] == "sans-societe" and e["direction"]["leaders"][0]["role"] == "siege" and e["direction"]["chain"] == [] and e["agreement"] == "aucune"
    assert by["111111118"]["direction"]["status"] == "non-trouvee" and by["111111118"]["combined"] == []
    s = doc["coverage"]["sources"]
    assert (s["gleif"], s["direction"], s["both"], s["either"], s["none"]) == (2, 3, 2, 3, 2)
    assert (s["amount"]["gleif"], s["amount"]["direction"], s["amount"]["both"], s["amount"]["either"], s["amount"]["none"]) == (17000.0, 27000.0, 17000.0, 27000.0, 13000.0)
    assert (s["sameMother"], s["sameGroup"], s["different"], s["onlyGleif"], s["onlyDirection"], s["neither"]) == (1, 0, 1, 0, 1, 2)
    assert doc["directionSource"]["licence"] == "Licence Ouverte 2.0" and doc["version"] == 2
    # the table: GLEIF rows are untouched, the annuaire's have their own relation, their quality and their source
    assert {r["source"] for r in rows} == {"gleif", "annuaire"} and pr.COLUMNS[-2:] == ["qualite", "source"]
    a = [r for r in rows if r["source"] == "annuaire"]
    assert {r["relation"] for r in a} == {"dirigee-par", "administree-par"} and all(r["mere_pays"] == "FR" and r["mere_lei"] is None for r in a)
    x = next(r for r in a if r["siren"] == S_COLAS_FR)
    assert (x["mere_siren"], x["qualite"], x["lei"], x["nom"]) == (S_COLAS, "Président de SAS", COLAS_FR, "COLAS FRANCE")
    assert all(r["relation"] in ("directe", "ultime") and r["qualite"] is None for r in rows if r["source"] == "gleif")
    assert doc["coverage"]["perimeter"]["frLinks"] == 4  # the annuaire's rows are not counted as GLEIF links


def test_agreement_cases():
    g = lambda direct_siren=None, chain=(): {"status": "relie", "direct": {"siren": direct_siren}, "ultimate": None,  # noqa: E731
                                              "chain": [{"siren": x} for x in chain]}
    d = lambda *sirens: {"status": "dirigee", "chain": [{"siren": x} for x in sirens]}  # noqa: E731
    assert pr.agreement(g(S_BOUYGUES), d(S_BOUYGUES)) == "meme-mere"
    assert pr.agreement(g("111111118", [S_BOUYGUES]), d("999999998", S_BOUYGUES)) == "meme-groupe"
    assert pr.agreement(g(None), d(S_BOUYGUES)) == "differentes"
    assert pr.agreement({"status": "sans-lien"}, {"status": "sans-societe", "chain": []}) == "aucune"
    assert pr.agreement({"status": "relie", "direct": None}, {"status": "non-trouvee", "chain": []}) == "gleif-seule"


def test_combined_chain_stops_on_a_loop_and_at_six_steps(world):
    entities, edges, _ = world
    by_child, by_siren = pr.edges_by_child(edges), pr.index_by_siren(entities)
    ring = {"552025314": {"at": "2026-12-28", "found": True, "links": [lead("111111118", "A")]},
            "111111118": {"at": "2026-12-28", "found": True, "links": [lead("552025314", "B")]}}
    steps = pr.combined_chain("999999998", ring | {"999999998": {"at": "2026-12-28", "found": True, "links": [lead("552025314", "C")]}},
                              entities, by_child, by_siren, set())
    assert [t["siren"] for t in steps] == ["552025314", "111111118"]  # the second one points back to the first: cut
    long = {f"{i:09d}": {"at": "x", "found": True, "links": [lead(f"{i + 1:09d}", "N")]} for i in range(1, 12)}
    assert len(pr.combined_chain("000000001", long, {}, {}, {}, set())) == 6  # six steps at most, whatever the SIREN checks say


def test_direction_breaks_are_caught(small):
    body, _ = small
    def broken(edit):
        d = json.loads(body)
        edit(d)
        return failed(d)
    assert "direction" in broken(lambda d: d["companies"][0]["direction"]["chain"][0].update(siren="552025315"))
    assert "direction" in broken(lambda d: d["companies"][0]["direction"]["chain"][0].update(role="siege"))
    assert "direction" in broken(lambda d: d["companies"][0]["direction"]["chain"].append(dict(d["companies"][0]["direction"]["chain"][0], level=2)))
    assert "direction" in broken(lambda d: d["companies"][0].update(agreement="peut-etre"))
    assert "direction" in broken(lambda d: d["companies"][0]["direction"].update(status="non-trouvee"))
    assert "chaîne-mixte" in broken(lambda d: d["companies"][0]["combined"][0].update(source="gleif"))
    assert "chaîne-mixte" in broken(lambda d: d["companies"][0]["combined"][0].update(siren="12345678"))
    assert "sources" in broken(lambda d: d["coverage"]["sources"].update(both=0))
    assert "sources" in broken(lambda d: d["coverage"]["sources"]["amount"].update(either=1.0))
    assert "source-direction" in broken(lambda d: d["directionSource"].update(date="2026-12-01"))
    assert "source-direction" in broken(lambda d: d["directionSource"].update(licence=""))


def test_an_unread_annuaire_stops_the_page(monkeypatch, world):
    monkeypatch.setattr(pr, "MIN_TRACKED", 1)
    entities, edges, exceptions = world
    body, _ = pr.derive(entities, edges, exceptions, tracked(S_COLAS, "542107800"), LISTING | {"date": "2026-12-28"}, "2026-12-28T10:00:00Z", "2026-12-28T10:00:00Z")
    assert "sources" in failed(body)  # nobody is directed by a company: the annuaire was not read


def test_checks_stop_a_broken_page(small):
    body, _ = small
    doc = json.loads(body)

    def broken(edit):
        d = json.loads(body)
        edit(d)
        return failed(d)

    assert "siren" in broken(lambda d: d["companies"][0].update(siren="552025315"))
    assert "siren" in broken(lambda d: d["companies"].append(dict(d["companies"][0])))
    assert "ordre" in broken(lambda d: d["companies"].reverse())
    assert "cohérence" in broken(lambda d: d["companies"][1].update(status="sans-lei"))
    assert "cohérence" in broken(lambda d: d["companies"][0].update(reasonDirect=None, reasonUltimate=None))
    assert "couverture" in broken(lambda d: d["coverage"].update(linked=99))
    assert "montants" in broken(lambda d: d["coverage"]["amount"].update(linked=1.0))
    assert "périmètre" in broken(lambda d: d["coverage"]["perimeter"].update(frLinks=0))
    assert "personnes" in broken(lambda d: d["companies"][1]["direct"].update(category="SOLE_PROPRIETOR", name="MADAME EXEMPLE"))
    assert "vocabulaire" in broken(lambda d: d["limits"].append("une corruption"))
    assert "source" in broken(lambda d: d["source"].update(date="2026-11-01"))  # a copy older than two weeks
    assert "source" in broken(lambda d: d["source"].update(licence=""))
    assert "contrat" in broken(lambda d: d.pop("coverage"))
    assert failed(b"{}") == {"contrat"}
    assert doc["version"] == m.PROPRIETE_VERSION


def test_a_store_with_too_few_valid_companies_stops(monkeypatch):
    class Client:
        def get(self, url, **kw):
            body = {"files": {"companies/index.json": "objects/x.json"}} if url.endswith("current.json") else \
                [{"siren": "552025314", "name": "A", "total": 1}] * 5
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: body})()

    with pytest.raises(RuntimeError, match="index des entreprises suivies"):
        pr.read_tracked(Client(), "https://store.example")


# ─── The files ─────────────────────────────────────────────────────────────────

def _zip(tmp_path, name, columns, rows, csv_name="x.csv"):
    with zipfile.ZipFile(tmp_path / f"{name}.zip", "w") as z:
        z.writestr(csv_name, _csv(columns, rows).getvalue())


def test_read_all_checks_the_row_counts_gleif_announces(tmp_path):
    _zip(tmp_path, "rr", pr.EDGE_COLUMNS, EDGES)
    _zip(tmp_path, "repex", pr.EXC_COLUMNS, EXCEPTIONS)
    _zip(tmp_path, "lei2", pr.ENTITY_COLUMNS, ENTITIES)
    info = {"rr": {"records": len(EDGES)}, "repex": {"records": len(EXCEPTIONS)}, "lei2": {"records": len(ENTITIES)}}
    entities, edges, exceptions = pr.read_all(tmp_path, info)
    assert len(edges) == 4 and len(exceptions) == 6 and COLAS in entities
    with pytest.raises(RuntimeError, match="copie incomplète"):
        pr.read_all(tmp_path, info | {"lei2": {"records": len(ENTITIES) + 1}})
    _zip(tmp_path, "rr", pr.EDGE_COLUMNS, EDGES, csv_name="x.txt")
    with pytest.raises(pr.ShapeError):
        pr.read_all(tmp_path, info)


def test_the_sources_and_the_group_are_declared():
    s = load_sources()["propriete-gleif"]
    assert s.licence.startswith("CC0") and s.cadence and s.url.startswith("https://") and s.limits and s.fetch["kind"] == "propriete"
    from sillage import fraicheur, publish

    assert "propriete" in publish.GROUPS and "propriete" in publish.PAGE_GROUPS and "propriete" in fraicheur.RULES
    assert ("coverage.perimeter.frLinks", publish.MAX_ROW_LOSS) in publish.PAGE_COUNTS["propriete"]
