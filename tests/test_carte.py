"""`sillage carte`: the contract mirror, the kinds, the places, the joint-purchase rule, the derivation on a small
invented set (and the real communes of the fixture), every check that stops the run."""

from __future__ import annotations

import datetime as dt
import json
import re
import typing

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import carte as c
from sillage import communes
from sillage import models_carte as m
from sillage.config import ROOT, connect
from sillage.contrats import COLUMNS
from sillage.snapshot import latest

D = dt.date
CONTRACT = (ROOT / "contract" / "carte.ts").read_text()


def _types() -> dict[str, dict]:
    ts = _strip_comments(CONTRACT)
    out = {}
    for hit in re.finditer(r"export type (\w+) = \{", ts):
        i, depth = hit.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[hit.group(1)] = _fields(ts[hit.end():i - 1])
    return out


@pytest.mark.parametrize("name", sorted(_types()))
def test_carte_type_mirrored(name):
    errors: list[str] = []
    _compare(name, _types()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_literals_and_version():
    ts = _strip_comments(CONTRACT)
    kinds = re.search(r"export type BuyerKind =(.*)", ts).group(1)
    assert set(re.findall(r'"([^"]+)"', kinds)) == set(typing.get_args(m.BuyerKind))
    assert f"version: {m.CARTE_VERSION}" in ts
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
            and x != "Model"} >= set(_types()) - {"Coord", "Split", "BuyerKind"}


# ─── kinds and places ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,category,kind", [
    ("Commune de Nimes (Mairie)", "Commune", "mairie"),
    ("Ville de Paris (Mairie)", "Commune", "mairie"),
    ("Métropole de Lyon", "Groupement de communes", "collectivite"),
    ("Région Grand Est", "Région", "collectivite"),
    ("Syndicat Mixte des Eaux", "Syndicat mixte", "collectivite"),
    ("Centre Hospitalier Universitaire de la Réunion", None, "sante"),
    ("EHPAD Paul Laverny", "Commune", "sante"),
    ("Université de Bordeaux", "État", "ecole"),
    ("Lycée Montaigne", "Commune", "ecole"),
    ("Paris Habitat-OPH", "EPIC", "logement"),
    ("Seqens Société Anonyme d'Habitations à Loyer Modéré", None, "logement"),
    ("Ministère de l'Intérieur", "État", "etat"),
    ("Agence de Services et de Paiement", None, "etat"),
    ("Commune de Gien", None, "mairie"),
    ("Atexo", None, "autre"),
    (None, None, "autre"),
])
def test_kind_of(name, category, kind):
    assert c.kind_of(name, category) == kind


def test_place_keeps_france_swaps_and_drops():
    assert c.place(44.83784, -0.57921) == ([-0.5792, 44.8378], "ok")
    assert c.place(-0.57921, 44.83784) == ([-0.5792, 44.8378], "swapped")   # latitude and longitude the wrong way round
    assert c.place(16.24, -61.57)[1] == "ok"                                  # Guadeloupe
    assert c.place(0.0, 0.0) == (None, "outside")
    assert c.place(48.85, 120.0) == (None, "outside")
    assert c.place(None, 2.3) == (None, "none")


def test_department_of():
    assert c.department_of("33", None) == "33"
    assert c.department_of(None, "2A004") == "2A"
    assert c.department_of(None, "97105") == "971"
    assert c.department_of(None, None) is None


# ─── The joint-purchase rule ───────────────────────────────────────────────────

def lots(rows):
    """Table `c` as `redeclared` reads it: (buyer, holder, amount, notified)."""
    con = connect()
    con.execute("CREATE TABLE c (rn BIGINT, buyer_siret VARCHAR, holder_siren VARCHAR, amount DOUBLE, quality VARCHAR, notified DATE)")
    con.executemany("INSERT INTO c VALUES (?, ?, ?, ?, 'declared', ?)", [(i, *r) for i, r in enumerate(rows)])
    return con


def test_three_shared_lots_keep_one_buyer():
    shared = [("H1", 200_000.0), ("H2", 150_000.0), ("H3", 120_000.0)]
    rows = [("A", h, a, D(2025, 1, 31)) for h, a in shared] + [("B", h, a, D(2025, 5, 16)) for h, a in shared]
    rows += [("B", "H1", 50_000.0, D(2025, 6, 1)), ("A", "H9", 80_000.0, D(2025, 6, 1))]  # what each bought alone stays
    drop, buyers = c.redeclared(lots(rows))
    assert drop == [3, 4, 5] and buyers == 1            # B's three shared lots go; A is the earlier one


def test_two_shared_lots_or_small_lots_stay():
    shared = [("H1", 200_000.0), ("H2", 150_000.0)]
    two = [("A", h, a, D(2025, 1, 1)) for h, a in shared] + [("B", h, a, D(2025, 1, 2)) for h, a in shared]
    assert c.redeclared(lots(two)) == ([], 0)
    small = [(b, f"H{i}", 99_999.0, D(2025, 1, 1)) for b in "AB" for i in range(5)]
    assert c.redeclared(lots(small)) == ([], 0)


def test_the_buyer_that_declares_most_is_kept_and_a_group_of_three_is_one_group():
    keys = [(f"H{i}", 100_000.0 + i) for i in range(4)]
    rows = [("A", h, a, D(2025, 3, 1)) for h, a in keys[:3]]                    # A: three of the four
    rows += [("B", h, a, D(2025, 1, 1)) for h, a in keys] + [("C", h, a, D(2025, 2, 1)) for h, a in keys[1:]]
    rows += [("A", "H9", 300_000.0, D(2025, 3, 2))]                              # A bought this one alone
    drop, buyers = c.redeclared(lots(rows))
    left = [rows[i] for i in range(len(rows)) if i not in drop]
    assert sorted((b, h) for b, h, _, _ in left) == [("A", "H9"), ("B", "H0"), ("B", "H1"), ("B", "H2"), ("B", "H3")]
    assert buyers == 2                                                              # B declares the most: A and C lose rows


# ─── The derivation on an invented set, with the real communes of the fixture ──

B_AIX, B_E1, B_E2, B_NONE, B_SWAP, B_OUT, B_UNPLACED = (f"{n}0000000000{n:02d}"[:14] for n in (11, 22, 33, 44, 55, 66, 77))
H = {"1": "100000001", "2": "100000002", "3": "100000003", "4": "100000004"}


def contract(id, buyer, holder, amount, *, year=2025, quality="declared", status="entreprise", cpv="45000000", name=None):
    return {
        "id": id, "buyer_siret": buyer, "buyer_siren": buyer[:9], "buyer_name": name, "buyer_dept": None,
        "holder_siren": holder if status == "entreprise" else None, "holder_name": f"Entreprise {holder}" if status == "entreprise" else None,
        "holder_status": status, "object": "Objet", "object_withheld": False, "amount": amount, "quality": quality, "reason": None,
        "doubt": None, "notice_id": None, "cpv": cpv, "procedure": None, "nature": "Marché", "offers": 3,
        "notified": D(year, 3, 1), "year": year, "contract_amount": amount,
    }


def buyer_rows(siret, name, category, lat, lon, dep, commune="Ville"):
    return {"acheteur_id": siret, "acheteur_nom": name, "acheteur_categorie": category, "acheteur_latitude": lat,
            "acheteur_longitude": lon, "acheteur_commune_nom": commune, "acheteur_commune_code": f"{dep}001",
            "acheteur_departement_code": dep, "acheteur_departement_nom": "Gironde" if dep == "33" else "Doubs",
            "titulaire_id": None, "titulaire_typeIdentifiant": None, "titulaire_latitude": None, "titulaire_longitude": None,
            "titulaire_departement_code": None}


def holder_row(siren, lat, lon, dep, buyer=None):
    return {k: None for k in buyer_rows("x", None, None, None, None, "33")} | {
        "acheteur_id": buyer or B_AIX, "titulaire_id": siren + "00012", "titulaire_typeIdentifiant": "SIRET", "titulaire_latitude": lat,
        "titulaire_longitude": lon, "titulaire_departement_code": dep}


def write(path, rows, columns=None):
    cols = columns or list(rows[0])
    pq.write_table(pa.table({k: [r.get(k) for r in rows] for k in cols}), path)


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    root = tmp_path_factory.mktemp("carte")
    shared = [("1", 200_000.0), ("2", 150_000.0), ("3", 120_000.0)]
    rows = [contract("a1", B_AIX, H["4"], 1_000_000.0, year=2024, cpv="30100000", name="Commune de Bordeaux (Mairie)"),
            contract("a2", B_AIX, H["1"], 500_000.0, year=2026, cpv="72000000", name="Commune de Bordeaux (Mairie)"),
            contract("a3", B_AIX, H["2"], 70_000.0, status="nom-protege", name="Commune de Bordeaux (Mairie)"),
            contract("c1", B_AIX, H["1"], 900_000.0, quality="ceiling", name="Commune de Bordeaux (Mairie)"),
            contract("x1", B_AIX, H["1"], 9e12, quality="aberrant", name="Commune de Bordeaux (Mairie)"),
            contract("n1", B_NONE, H["3"], 40_000.0, cpv=None),
            contract("s1", B_SWAP, H["3"], 30_000.0, name="Ecole de Pessac"),
            contract("o1", B_OUT, H["3"], 20_000.0, name="Syndicat des Eaux"),
            contract("u1", B_UNPLACED, H["3"], 10_000.0, name="Sans lieu")]
    for i, (h, a) in enumerate(shared):
        rows += [contract(f"e{i}", B_E1, H[h], a, name="EHPAD Un"), contract(f"f{i}", B_E2, H[h], a, name="EHPAD Deux")]
    rows += [contract("e9", B_E2, H["1"], 60_000.0, name="EHPAD Deux")]
    for r in rows:
        r["buyer_dept"] = {B_AIX: "33", B_E1: "25", B_E2: "25", B_SWAP: "33", B_OUT: "33", B_NONE: "33"}.get(r["buyer_siret"])
    write(root / "contrats.parquet", rows, list(COLUMNS))
    decp = [buyer_rows(B_AIX, "Commune de Bordeaux", "Commune", 44.8378, -0.5792, "33", "Bordeaux"),
            buyer_rows(B_E1, "EHPAD Un", "Commune", 47.2, 6.0, "25"), buyer_rows(B_E2, "EHPAD Deux", "Commune", 47.3, 6.1, "25"),
            buyer_rows(B_NONE, "Petit syndicat", None, None, None, "33"),
            buyer_rows(B_SWAP, "Ecole de Pessac", "Commune", -0.63, 44.8, "33"),
            buyer_rows(B_OUT, "Syndicat des Eaux", "Syndicat mixte", 0.0, 0.0, "33"),
            holder_row(H["1"], 48.85, 2.35, "75"), holder_row(H["2"], 44.84, -0.58, "33"), holder_row(H["4"], 45.7, 4.8, "69"),
            holder_row(H["3"], None, None, None),
            # the same company signs more often elsewhere, from its Marseille branch: Bordeaux must still get the Lyon one
            *[holder_row(H["4"], 43.3, 5.4, "13", B_E1) for _ in range(3)]]
    write(root / "decp.parquet", decp)
    cm, cf = communes.derive(*communes.read(ROOT / "tests" / "fixtures" / "communes" / "ofgl.parquet"), "2026-12-20", "2026-12-25T00:00:00Z")
    cof = {("GF1002", "2024"): 391954.3, ("GF1003", "2024"): 40608.3, ("GF07", "2024"): 261156.3, ("GF10", "2024"): 693028.8,
           ("GF0107", "2024"): 58870.2, ("GF02", "2024"): 54199.0, ("TOTAL", "2024"): 1671793.8}
    cof |= {(k, "2023"): v * 0.95 for (k, y), v in list(cof.items())}
    cofog = [{"unit": "MIO_EUR", "na_item": "TE", "geo": "FR", "sector": "S13", "cofog99": k, "time": y, "value": v}
             for (k, y), v in cof.items()]
    return root / "contrats.parquet", root / "decp.parquet", cm, cf, cofog


@pytest.fixture(scope="module")
def built(inputs):
    contrats, decp, cm, cf, cofog = inputs
    dates = {"decp": "2026-12-23", "communes": "2026-07-28", "cofog": "2026-10-21"}
    main, files, stats = c.derive(contrats, decp, cm, cf, cofog, {H["1"], H["4"]}, dates, "2026-12-27T00:00:00Z")
    return main, files, stats


@pytest.fixture
def relaxed(monkeypatch):
    monkeypatch.setattr(c, "MIN_BUYERS", 3)
    monkeypatch.setattr(c, "MIN_LOCATED", 0.5)
    monkeypatch.setattr(c, "MAX_REDECLARED", 0.5)  # the invented set is mostly one joint purchase


def test_the_invented_set_passes_every_check(built, relaxed):
    results = c.verify(*built[:2], built[2])
    assert [n for n, ok, _ in results if not ok] == []


def test_buyers_without_coordinates_are_kept_and_swaps_put_right(built):
    main, files, stats = built
    by = {b["siret"]: b for f in files.values() for b in json.loads(f)["buyers"]}
    assert by[B_NONE]["at"] is None and by[B_OUT]["at"] is None                    # no address, an address outside France
    assert by[B_SWAP]["at"] == [-0.63, 44.8]                                       # latitude and longitude swapped, put right
    assert by[B_AIX]["at"] == [-0.5792, 44.8378] and by[B_AIX]["commune"] == "Bordeaux"
    assert B_UNPLACED not in by and stats["coords"]["outside"] == 1 and stats["coords"]["swapped"] == 1


def test_amounts_split_by_year_and_kind_and_only_declared(built):
    main, files, _ = built
    by = {b["siret"]: b for b in json.loads(files["carte/33.json"])["buyers"]}
    aix = by[B_AIX]
    assert aix["years"] == {"2024": [0, 1_000_000, 0, 1], "2025": [70_000, 0, 0, 1], "2026": [0, 0, 500_000, 1]}
    assert aix["kind"] == "mairie"
    assert by[B_NONE]["years"]["2025"] == [0, 0, 40_000, 1]                         # no CPV: counted with the services
    assert by[B_SWAP]["kind"] == "ecole" and by[B_OUT]["kind"] == "collectivite"


def test_companies_only_in_top_with_their_address_and_page(built):
    files = built[1]
    aix = next(b for b in json.loads(files["carte/33.json"])["buyers"] if b["siret"] == B_AIX)
    assert [h["siren"] for h in aix["top"]] == [H["4"], H["1"]]                     # the protected holder (a3) is not named
    first = aix["top"][0]
    assert first == {"siren": H["4"], "name": f"Entreprise {H['4']}", "amount": 1_000_000, "contracts": 1, "at": [4.8, 45.7],
                     "department": "69", "page": True}
    assert aix["top"][1]["page"] is True and aix["top"][1]["at"] == [2.35, 48.85]


def test_the_joint_purchase_is_counted_once_and_listed_as_excluded(built):
    main, files, stats = built
    page = json.loads(main)
    e1, e2 = (next(b for b in json.loads(files["carte/25.json"])["buyers"] if b["siret"] == s) for s in (B_E1, B_E2))
    assert sum(sum(v[:3]) for v in e1["years"].values()) == 470_000                 # the earlier buyer keeps the three lots
    assert sum(sum(v[:3]) for v in e2["years"].values()) == 60_000                  # the other keeps only what it bought alone
    rule = page["excluded"][0]
    assert rule["rule"] == c.RULE_REDECLARED and rule["buyers"] == 1 and rule["amount"] == 470_000
    assert [e["amount"] for e in page["excluded"][1:]] == [10_000, 900_000, 9_000_000_000_000]  # no place; ceiling; aberrant
    assert "100 000 €" in c.RULE_REDECLARED


def test_totals_match_the_contracts_file(built):
    main, files, stats = built
    declared = stats["declared"]["amount"]
    kept = sum(sum(v[:3]) for f in files.values() for b in json.loads(f)["buyers"] for v in b["years"].values())
    assert kept + stats["redeclared"][1] + stats["unplaced"][1] == declared
    page = json.loads(main)
    assert sum(sum(v[:3]) for d in page["departments"] for v in d["contracts"].values()) == kept


def test_departments_sum_the_communes_and_keep_the_overseas(built):
    page = json.loads(built[0])
    rows = {d["code"]: d for d in page["departments"]}
    assert {"04", "25", "2A", "33", "55", "75", "971"} == set(rows)                  
    assert len(rows["33"]["population"]) == len(page["years"]) == 8 and rows["33"]["population"][-1] > 200_000
    assert rows["33"]["name"] == "Gironde" and rows["33"]["contracts"] and rows["04"]["contracts"] == {}
    assert page["strata"]["10"] == "100 000 habitants et plus" and set(page["medians"]) == set(page["strata"])
    assert page["contractYears"] == [2024, 2025, 2026] and page["partialYear"] == 2026
    assert [s["date"] for s in page["sources"]] == ["2026-12-23", "2026-07-28", "2026-10-21"]


def test_national_spending_formulas():
    rows = [{"unit": "MIO_EUR", "na_item": "TE", "geo": "FR", "sector": "S13", "cofog99": k, "time": "2024", "value": v}
            for k, v in (("GF1002", 391954.3), ("GF1003", 40608.3), ("GF07", 261156.3), ("GF10", 693028.8),
                         ("GF0107", 58870.2), ("GF02", 54199.0), ("TOTAL", 1671793.8))]
    rows += [{"unit": "PC_GDP", "na_item": "TE", "geo": "FR", "sector": "S13", "cofog99": "TOTAL", "time": "2024", "value": 57.3},
             {"unit": "MIO_EUR", "na_item": "TE", "geo": "FR", "sector": "S13", "cofog99": "GF07", "time": "2025", "value": 1.0}]
    got = c.national(rows)
    assert list(got) == ["2024"]                                                    # 2025 has one series only: not published
    assert {k: round(v / 1e9, 1) for k, v in got["2024"].items()} == {"retraites": 432.6, "sante": 261.2, "solidarite": 260.5,
                                                                      "interets": 58.9, "defense": 54.2, "total": 1671.8}


@pytest.mark.skipif(latest("eurostat-cofog") is None, reason="no snapshot: `uv run sillage collect eurostat-cofog`")
def test_the_real_eurostat_snapshot_gives_the_published_2024_figures():
    from sillage.collectors.eurostat import jsonstat_rows

    path, _ = latest("eurostat-cofog")
    got = c.national(jsonstat_rows(json.loads(path.read_bytes())))["2024"]
    assert {k: round(v / 1e9, 1) for k, v in got.items()} == c.NATIONAL_2024 | {"total": 1671.8}


# ─── What stops the run ────────────────────────────────────────────────────────

def tampered(built, change):
    main, files, stats = built
    page, shards = json.loads(main), {k: json.loads(v) for k, v in files.items()}
    change(page, shards)
    return c.verify(c.dump(page), {k: c.dump(v) for k, v in shards.items()}, stats)


@pytest.mark.parametrize("name,change", [
    ("contrat", lambda p, s: p.update(version="x")),
    ("vocabulaire", lambda p, s: p["limits"].append("un conflit d'intérêt")),
    ("départements", lambda p, s: s["carte/33.json"].update(department="34")),
    ("coordonnées", lambda p, s: s["carte/33.json"]["buyers"][0].update(at=[0.0, 0.0])),
    ("total des départements", lambda p, s: p["departments"][-1]["contracts"].update({"2025": [10**9, 0, 0, 1]})),
    ("entreprises", lambda p, s: s["carte/33.json"]["buyers"][0]["top"].reverse()),
    ("dépenses du pays", lambda p, s: p["national"]["2024"].update(retraites=1)),
    ("types", lambda p, s: [b.update(kind="autre") for f in s.values() for b in f["buyers"]]),
    ("séries", lambda p, s: p["departments"][0]["dette"].pop()),
    ("recoupe contrats.parquet", lambda p, s: s["carte/33.json"]["buyers"][0]["years"].update({"2025": [10**9, 0, 0, 1]})),
])
def test_a_broken_page_fails_its_check(built, relaxed, name, change):
    failed = {n.split(":", 1)[1] for n, ok, _ in tampered(built, change) if not ok}
    assert name in failed


def test_too_few_buyers_or_addresses_and_a_greedy_rule_fail(built):
    failed = {n.split(":", 1)[1] for n, ok, _ in c.verify(*built[:2], built[2]) if not ok}
    assert {"acheteurs", "adresses"} <= failed                                     # the real thresholds, on a 6-buyer set
    stats = {**built[2], "redeclared": (1, built[2]["declared"]["amount"])}
    assert "achats groupés" in {n.split(":", 1)[1] for n, ok, _ in c.verify(*built[:2], stats) if not ok}


def test_written_only_if_every_check_passes(tmp_path, built, inputs, monkeypatch):
    monkeypatch.setattr(c, "derive", lambda *a, **k: built)
    (tmp_path / "cofog.json").write_text("{}")
    monkeypatch.setattr(c, "jsonstat_rows", lambda doc: [])
    monkeypatch.setattr(c, "require", lambda src: (tmp_path / "cofog.json" if src == c.SRC_COFOG else inputs[1],
                                                   type("M", (), {"lastUpdated": "2026-12-23", "fetchedAt": "2026-12-23"})()))
    monkeypatch.setattr(c, "load_communes", lambda root: (inputs[2], inputs[3], "test"))
    companies = tmp_path / "companies.json"
    companies.write_text("[]")
    out = c.run(tmp_path / "out", contrats=inputs[0], companies=companies)
    assert any(not ok for _, ok, _ in out) and not (tmp_path / "out" / "carte.json").exists()
    monkeypatch.setattr(c, "MIN_BUYERS", 3)
    monkeypatch.setattr(c, "MIN_LOCATED", 0.5)
    monkeypatch.setattr(c, "MAX_REDECLARED", 0.5)
    (tmp_path / "out").mkdir(exist_ok=True)
    out = c.run(tmp_path / "out", contrats=inputs[0], companies=companies)
    assert all(ok for _, ok, _ in out), out
    main, files = c.read_files(tmp_path / "out")
    assert json.loads(main)["version"] == 1 and set(files) == {"carte/25.json", "carte/33.json"}
    assert c.verify(main, files)[0][1]


def test_missing_inputs_stop_with_a_sentence(tmp_path):
    (res,) = c.run(tmp_path, contrats=tmp_path / "none.parquet", companies=tmp_path / "x.json")
    assert not res[1] and "sillage contrats" in res[2]
