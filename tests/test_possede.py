"""`sillage possede`: the contract mirror, the derivation on the real Eurostat answers of 2026-12-28, the hand-read figures and
every check that stops the run."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re

import pytest
import yaml
from test_contract import _compare, _fields, _strip_comments

from sillage import innovation as inn
from sillage import models_possede as m
from sillage import possede as ps
from sillage.config import ROOT
from sillage.manifest import load_sources

FIX = ROOT / "tests" / "fixtures" / "possede"  # the real answers of Eurostat, 2026-12-28
TODAY = dt.date(2026, 12, 28)


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "possede.ts").read_text())
    return {hit[1]: _fields(hit[2]) for hit in re.finditer(r"export interface (\w+) \{(.*?)\n\}", ts, re.S)}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_interface_mirrored(name):
    errors: list[str] = []
    _compare(name, _interfaces()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"POSSEDE_VERSION = {m.POSSEDE_VERSION};" in (ROOT / "contract" / "possede.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model) and x != "Model"} == set(_interfaces())


@pytest.fixture(scope="module")
def raw():
    return inn.load(FIX)


@pytest.fixture(scope="module")
def body(raw):
    return ps.derive(raw, generated_at="2026-12-28T16:00:00Z", fetched_at="2026-12-28T15:34:02Z")


@pytest.fixture
def doc(body):
    return json.loads(body)


def failed(doc, today=TODAY) -> set[str]:
    return {n.split(":", 1)[1] for n, ok, _ in ps.verify(json.dumps(doc, ensure_ascii=False).encode(), today) if not ok}


def test_the_real_answers_pass(body):
    assert {n for n, ok, _ in ps.verify(body, TODAY) if not ok} == set()
    assert len(body) < ps.MAX_BYTES


def year(rows, y):
    return next(r for r in rows if r["year"] == y)


def test_who_holds_what_france_issued(doc):
    r = year(doc["issued"], 2025)
    assert r["provisional"] and not year(doc["issued"], 2024)["provisional"]
    assert r["issued"]["total"] == 15269996.0  # all the shares and fund units resident companies have issued (liabilities of S1)
    assert r["heldAbroad"]["total"] == 3112032.0  # held by non-residents (assets of S2)
    assert r["shareAbroad"]["total"] == 20.38 and r["shareAbroad"]["listed"] == 53.2 and r["shareAbroad"]["unlisted"] == 12.43
    assert r["issuedAbroad"]["total"] == 4288614.0  # foreign companies' shares held by residents
    assert [x["year"] for x in doc["issued"]] == list(range(2015, 2026))


def test_each_sector_holds_part_of_what_exists_and_the_page_says_all_issuers(doc):
    h = {x["sector"]: x["amounts"]["total"] for x in doc["holdings"] if x["year"] == 2025}
    assert h["S11"] == 8890073.0 and h["S14_S15"] == 2403174.0 and h["S2"] == 3112032.0
    # holders = what exists, French and foreign; Eurostat rounds each sector to the million, so one or two may be missing
    assert abs(sum(h[s] for s in ps.RESIDENTS) + h["S2"] - (15269996.0 + 4288614.0)) <= 2
    assert "mêle des titres de sociétés françaises et étrangères" in " ".join(doc["limits"])


def test_dividends_close_and_go_abroad(doc):
    d = year(doc["dividends"], 2025)
    assert (d["paidByResidents"], d["paidAbroad"], d["receivedFromAbroad"], d["households"]) == (362282.0, 78355.0, 125586.0, 64321.0)
    assert d["receivedByResidents"] == d["paidByResidents"] - d["paidAbroad"] + d["receivedFromAbroad"] == 409513.0
    assert d["shareAbroad"] == 21.63 and d["net"] == 47231.0


def test_foreign_control_shares(doc):
    y = year(doc["control"]["years"], 2024)
    assert y["world"]["employed"] == 20948015.0 and y["foreign"]["enterprises"] == 22440.0
    assert y["shareEmployed"] == 11.6 and y["shareValueAdded"] == 15.13
    assert y["world"]["enterprises"] == y["domestic"]["enterprises"] + y["foreign"]["enterprises"]
    top = doc["control"]["countries"]
    assert [c["code"] for c in top][:3] == ["US", "DE", "CH"] and top[0]["label"] == "États-Unis" and len(top) == ps.TOP_COUNTRIES


def test_hand_read_figures_have_their_page_and_the_series_matches(doc):
    cac = next(r for r in doc["references"] if r["id"] == "cac40-non-residents")
    assert cac["value"] == 50.3 and cac["page"] and cac["url"].startswith("https://www.banque-france.fr/") and cac["published"] == "2026-12"
    assert year(doc["cac40Series"], 2025)["value"] == 50.3 and year(doc["cac40Series"], 2015)["value"] == 54.8
    assert [x["id"] for x in doc["missing"]] == ["ape"] and "Aucun jeu" in doc["missing"][0]["reason"]


def test_what_french_groups_control_abroad(doc):
    ab = doc["controlAbroad"]
    assert [y["year"] for y in ab["years"]] == [2021, 2022, 2023, 2024] and ab["countriesYear"] == 2024 == doc["control"]["countriesYear"]
    w = year(ab["years"], 2024)
    assert (w["world"]["employed"], w["world"]["enterprises"]) == (7573889.0, 59571.0)
    assert abs(w["world"]["employed"] - w["intraEu"]["employed"] - w["extraEu"]["employed"]) <= 1  # Eurostat rounds each cell
    assert abs(w["world"]["enterprises"] - w["intraEu"]["enterprises"] - w["extraEu"]["enterprises"]) <= 1
    assert w["world"]["turnover"] == 2496815.86 and w["world"]["investment"] == 162964.94
    top = ab["countries"]
    assert [c["code"] for c in top][:3] == ["US", "IN", "DE"] and top[0]["employed"] == 815849.0 and top[2]["employed"] == 515421.0
    assert top[0]["label"] == "États-Unis"
    # the countries that control in France are all there, with the same codes and the same French names
    names = {c["code"]: c["label"] for c in top}
    assert all(names[c["code"]] == c["label"] for c in doc["control"]["countries"])
    assert len(top) == 20 and {"IN", "BR", "PL", "MX", "MA", "RO", "CN_X_HK", "CA"} <= set(names)  # 12 + 15, of which 7 on both sides
    assert not {"WRL_REST", "OFFSHO", "EUR", "AME", "ASI", "AFR", "INT_EU27_2020", "EXT_EU27_2020", "FR"} & set(names)
    assert any("ne couvrent pas exactement les mêmes secteurs" in x and "S94" in x for x in doc["limits"])


def _without_cell(raw, key, **at):
    """The same answer with one value left out, as Eurostat does for a secret value."""
    d = json.loads(raw[key].body)
    pos = {dim: d["dimension"][dim]["category"]["index"][at[dim]] if dim in at else None for dim in d["id"]}
    flat, stride = 0, 1
    for dim, size in zip(reversed(d["id"]), reversed(d["size"])):
        flat += (pos[dim] or 0) * stride
        stride *= size
    assert str(flat) in d["value"]
    del d["value"][str(flat)]
    return {**raw, key: inn.Fetched(json.dumps(d).encode(), raw[key].url, raw[key].date)}


def test_a_secret_value_stays_null_never_zero(raw):
    secret = _without_cell(raw, "es-ailleurs", indic_sbs="EMP_NR", partner="DE", time="2024")
    doc = json.loads(ps.derive(secret, generated_at="2026-12-28T16:00:00Z"))
    de = next(c for c in doc["controlAbroad"]["countries"] if c["code"] == "DE")
    assert de["employed"] is None and de["enterprises"] == 4727.0 and de["label"] == "Allemagne"
    assert doc["controlAbroad"]["countries"][-1]["code"] == "DE"  # no value: after all the others, not ranked as zero
    assert 0.0 not in [v for c in doc["controlAbroad"]["countries"] for v in (c["enterprises"], c["employed"], c["turnover"], c["investment"])]
    assert failed(doc) == set()
    # a secret total: that year waits, the latest complete one is shown with its own year
    older = json.loads(ps.derive(_without_cell(raw, "es-ailleurs", indic_sbs="EMP_NR", partner="WRL_REST", time="2024"), generated_at="2026-12-28T16:00:00Z"))
    assert older["controlAbroad"]["countriesYear"] == 2023 == older["controlAbroad"]["years"][-1]["year"] and failed(older) == set()
    # fewer than three complete years: nothing to show
    with pytest.raises(RuntimeError, match="années seulement"):
        ps.control_abroad(raw, ["US"], 2022)


def test_the_old_published_file_has_no_field_and_still_passes(doc):
    old = {k: v for k, v in doc.items() if k != "controlAbroad"}
    assert failed(old) == set()


def _why(doc, name):
    return " ".join(d for n, ok, d in ps.verify(json.dumps(doc, ensure_ascii=False).encode(), TODAY) if n == f"possede:{name}" and not ok)


def test_the_abroad_checks_catch_their_breaks(doc):
    def broken(edit, name="ailleurs") -> str:
        d = copy.deepcopy(doc)
        edit(d)
        return _why(d, name)

    ab = lambda d: d["controlAbroad"]  # noqa: E731
    # a total that does not add up: Union + hors Union ≠ monde
    assert "≠ Union" in broken(lambda d: ab(d)["years"][-1]["extraEu"].update(employed=1.0))
    assert "≠ Union" in broken(lambda d: ab(d)["years"][0]["intraEu"].update(turnover=5.0))
    # fewer than three years
    assert broken(lambda d: ab(d).update(years=ab(d)["years"][-2:]), "années")
    # not the same last year as the foreign control
    assert "celle du contrôle" in broken(lambda d: [ab(d)["years"][-1].update(year=2025), ab(d).update(countriesYear=2025)])
    # a brutal fall of the world total (every part scaled, so the sum still holds)
    def scale(d):
        for g in ("world", "intraEu", "extraEu"):
            ab(d)["years"][2][g]["employed"] *= 2
    assert "chute" in broken(scale)
    # a region among the countries, a country without its French name, a country of the control side missing
    assert "regroupement" in broken(lambda d: ab(d)["countries"][-1].update(code="OFFSHO"))
    assert "regroupement" in broken(lambda d: ab(d)["countries"][0].update(label="United States"))
    assert "pays" in broken(lambda d: ab(d)["countries"].pop(0))
    assert "pays" in broken(lambda d: ab(d)["countries"].reverse())
    assert "plus d'emplois" in broken(lambda d: ab(d)["countries"][0].update(employed=9e9))
    assert "négatif" in broken(lambda d: ab(d)["years"][0]["world"].update(investment=-1.0), "plage")
    assert "absent" in broken(lambda d: ab(d)["years"][-1]["world"].update(employed=None))
    assert "fraîcheur" in failed(doc, dt.date(2029, 1, 5))
    assert "vocabulaire" in failed({**doc, "controlAbroad": {**ab(doc), "countries": [{**ab(doc)["countries"][0], "label": "une suspicion"}, *ab(doc)["countries"][1:]]}})


# ─── What stops the run ────────────────────────────────────────────────────────

def test_each_check_catches_its_break(doc):
    def broken(edit) -> set[str]:
        d = copy.deepcopy(doc)
        edit(d)
        return failed(d)

    assert "somme" in broken(lambda d: d["issued"][3]["issued"].update(listed=1.0))
    assert "détenteurs" in broken(lambda d: [x for x in d["holdings"] if x["year"] == 2024 and x["sector"] == "S14_S15"][0]["amounts"].update(total=1.0))
    assert "détenteurs" in broken(lambda d: d["issued"][-1]["heldAbroad"].update(total=1.0, listed=0.0, unlisted=0.0, otherEquity=0.0, fundUnits=1.0))
    assert "plage" in broken(lambda d: d["issued"][0]["shareAbroad"].update(total=120.0))
    assert "dividendes" in broken(lambda d: d["dividends"][-1].update(receivedByResidents=1.0))
    assert "dividendes" in broken(lambda d: d["dividends"][-1].update(households=1.0))
    assert "contrôle" in broken(lambda d: d["control"]["years"][-1]["foreign"].update(employed=1.0))
    assert "plage" in broken(lambda d: d["control"]["years"][-1].update(shareEmployed=70.0))
    assert "contrôle" in broken(lambda d: d["control"]["countries"].pop())
    assert "années" in broken(lambda d: d["issued"].pop(3))
    assert "années" in broken(lambda d: d["dividends"].pop(3))
    assert "fraîcheur" in failed(doc, dt.date(2029, 1, 5))
    assert "références" in broken(lambda d: d["references"][0].update(page=""))
    assert "références" in broken(lambda d: d["references"][0].update(published="décembre"))
    assert "références" in broken(lambda d: d["cac40Series"][-1].update(value=51.0))
    assert "vocabulaire" in broken(lambda d: d["methods"].append("une suspicion"))
    assert "couverture" in broken(lambda d: d["coverage"].update(years=3))
    assert failed({}) == {"contrat"}


def _without_values(raw, key):
    doc = json.loads(raw[key].body)
    doc["value"] = {}
    return {**raw, key: inn.Fetched(json.dumps(doc).encode(), raw[key].url, raw[key].date)}


@pytest.mark.parametrize("key", ["es-bilans", "es-dividendes", "es-controle", "es-ailleurs"])
def test_a_source_that_lost_its_values_stops(raw, key):
    with pytest.raises(RuntimeError):
        ps.derive(_without_values(raw, key), generated_at="2026-12-28T16:00:00Z")


def test_a_top_country_without_a_french_name_stops(raw, monkeypatch):
    monkeypatch.setattr(ps, "COUNTRIES", {k: v for k, v in ps.COUNTRIES.items() if k != "US"})
    with pytest.raises(RuntimeError, match="sans nom en français"):
        ps.derive(raw, generated_at="2026-12-28T16:00:00Z")


def test_a_country_where_french_groups_work_without_a_french_name_stops(raw, monkeypatch):
    monkeypatch.setattr(ps, "COUNTRIES", {k: v for k, v in ps.COUNTRIES.items() if k != "IN"})  # India: top 2 abroad, not among the controllers
    with pytest.raises(RuntimeError, match=r"fats_out_part : pays sans nom en français : \['IN'\]"):
        ps.derive(raw, generated_at="2026-12-28T16:00:00Z")


def test_the_abroad_survey_ahead_of_the_other_waits(raw):
    d = ps.control_abroad(raw, ["US", "DE"], 2023)
    assert [y["year"] for y in d["years"]] == [2021, 2022, 2023] and d["countriesYear"] == 2023


def test_the_abroad_survey_with_another_activity_breakdown_stops(raw):
    d = json.loads(raw["es-ailleurs"].body)
    d["dimension"]["nace_r2"]["category"]["index"] = {"C": 0}
    d["dimension"]["nace_r2"]["category"]["label"] = {"C": "Manufacturing"}
    with pytest.raises(RuntimeError, match="la forme du jeu a changé"):
        ps.derive({**raw, "es-ailleurs": inn.Fetched(json.dumps(d).encode(), "u", None)}, generated_at="2026-12-28T16:00:00Z")


def test_curated_file_is_strict(tmp_path):
    good = yaml.safe_load((ROOT / "curated" / "possede-references.yaml").read_text())
    ref = copy.deepcopy(good)
    del ref["references"][0]["page"]
    path = tmp_path / "refs.yaml"
    path.write_text(yaml.safe_dump(ref, allow_unicode=True))
    with pytest.raises(ValueError, match="page"):
        ps.read_curated(path)
    assert [r["id"] for r in ps.read_curated()["references"]][0] == "cac40-non-residents"


def test_the_sources_and_the_group_are_declared():
    for sid in ("possede-eurostat", "possede-references"):
        s = load_sources()[sid]
        assert s.licence and s.cadence and s.url.startswith("https://") and s.limits and s.fetch["kind"] == "possede"
    from sillage import fraicheur, publish

    assert "possede" in publish.GROUPS and "possede" in publish.PAGE_GROUPS and "possede" in fraicheur.RULES
    assert ("coverage.years", 0.0) in publish.PAGE_COUNTS["possede"]
