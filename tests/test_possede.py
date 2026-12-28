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


@pytest.mark.parametrize("key", ["es-bilans", "es-dividendes", "es-controle"])
def test_a_source_that_lost_its_values_stops(raw, key):
    with pytest.raises(RuntimeError):
        ps.derive(_without_values(raw, key), generated_at="2026-12-28T16:00:00Z")


def test_a_top_country_without_a_french_name_stops(raw, monkeypatch):
    monkeypatch.setattr(ps, "COUNTRIES", {k: v for k, v in ps.COUNTRIES.items() if k != "US"})
    with pytest.raises(RuntimeError, match="sans nom en français"):
        ps.derive(raw, generated_at="2026-12-28T16:00:00Z")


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
