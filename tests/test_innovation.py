"""`sillage innovation`: the contract mirror, the derivation on the real answers of 2026-12-27, every check that stops the run."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import zipfile

import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import innovation as inn
from sillage import models_innovation as m
from sillage.config import ROOT
from sillage.manifest import load_sources

FIX = ROOT / "tests" / "fixtures" / "innovation"  # the real answers of the sources, 2026-12-27
TODAY = dt.date(2026, 12, 27)


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "innovation-mesures.ts").read_text())
    return {hit[1]: _fields(hit[2]) for hit in re.finditer(r"export interface (\w+) \{(.*?)\n\}", ts, re.S)}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_innovation_interface_mirrored(name):
    errors: list[str] = []
    _compare(name, _interfaces()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"INNOVATION_MESURES_VERSION = {m.INNOVATION_MESURES_VERSION};" in (ROOT / "contract" / "innovation-mesures.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
            and x != "Model"} == set(_interfaces())


@pytest.fixture(scope="module")
def raw():
    return inn.load(FIX)


@pytest.fixture(scope="module")
def body(raw):
    return inn.derive(raw, "2026-12-27T00:00:00Z", TODAY, "2026-12-27T22:14:07Z")


@pytest.fixture
def doc(body):
    return json.loads(body)


def measures(doc) -> dict:
    return {x["id"]: x for d in [*doc["domains"], doc["overall"]] for x in d["measures"]}


def value(x, year, series=0):
    return x["series"][series]["values"][x["years"].index(year)]


def failed(doc, today=TODAY) -> set[str]:
    body = json.dumps(doc, ensure_ascii=False).encode()
    return {n.split(":", 1)[1] for n, ok, _ in inn.verify(body, today) if not ok}


def test_the_real_answers_pass(body):
    assert {n for n, ok, _ in inn.verify(body, TODAY) if not ok} == set()
    assert len(body) < inn.MAX_BYTES


def test_the_eight_domains_of_the_tree_in_its_order(doc):
    assert [d["slug"] for d in doc["domains"]] == [s for s, _ in inn.DOMAINS]
    assert doc["coverage"]["domains"] == 8 and doc["coverage"]["domainsWithMeasure"] == 8
    assert all(d["measures"] and d["missing"] is None for d in doc["domains"])


def test_values_are_the_sources(doc):
    x = measures(doc)
    # Eurostat's own tables, read on its SDMX endpoint on 2026-12-27 (a second door to the same tables)
    assert value(x["cancer-mortalite"], 2023) == 218.58 and value(x["cancer-mortalite"], 2023, 1) == 233.13
    assert value(x["recyclage-dechets"], 2024) == 45.5
    assert value(x["recherche-depense"], 2025) == 2.19 and value(x["climat-emissions"], 2025) == 4.5
    assert value(x["voitures-electriques"], 2025) == round(340215 / 1750338 * 100, 3)
    assert value(x["electricite-bas-carbone"], 2024) == round((380451.093 + 155441.477 - 5655.973) / 570595.139 * 100, 3)
    # Our World in Data's chart data, and the institute's own table (524.62 dollars, May 2022)
    assert value(x["solaire-prix"], 2025) == 0.12021687 and x["solaire-prix"]["scope"] == "monde"
    assert value(x["genome-cout"], 2022) == 524.62 and x["genome-cout"]["latest"]["year"] == 2022
    assert value(x["batterie-prix"], 2024) == 78.0
    # counts of the two APIs: 5 051 articles of 179 968 in 2024
    assert value(x["ia-publications"], 2024) == round(5051 / 179968 * 100, 3)
    assert value(x["essais-cliniques"], 2022) == round(1647 / 28186 * 100, 3)


def test_the_latest_year_and_the_date_of_the_data_are_told(doc):
    x = measures(doc)["genome-cout"]
    assert x["latest"] == {"year": 2022, "value": 524.62, "seriesId": "monde"} and x["source"]["date"] == "2023-11-28"
    assert x["source"]["fetchedAt"] == "2026-12-27"  # the weekly run is not the date of the data
    assert measures(doc)["cancer-mortalite"]["latest"]["year"] == 2023


def test_a_second_series_is_the_union_and_the_comparison_uses_a_year_both_have(doc):
    bio = measures(doc)["bio-surface"]
    assert [s["id"] for s in bio["series"]] == ["france", "ue"] and bio["latest"]["year"] == 2024
    assert bio["comparison"]["year"] == 2020 and bio["comparison"]["referenceLabel"] == "Union européenne"
    assert value(bio, 2024, 1) is None  # the Union's series stops in 2020: a hole, never a copy
    assert measures(doc)["climat-emissions"]["comparison"] is None and len(measures(doc)["climat-emissions"]["series"]) == 1


def test_speed_is_computed_and_never_judged():
    assert inn.speed("part", {2019: 10.0, 2020: 11.0, 2021: 12.0, 2022: 14.0, 2023: 15.0, 2024: 16.0}) == \
        {"fromYear": 2019, "toYear": 2024, "kind": "points-par-an", "perYear": 1.2}
    assert inn.speed("niveau", {2020: 100.0, 2021: 90.0, 2022: 81.0, 2023: 72.9})["perYear"] == -10.0
    assert inn.speed("niveau", {2020: 100.0, 2021: 50.0, 2022: 0.0}) is None  # no rate towards zero
    assert inn.speed("niveau", {2022: 1.0, 2023: 2.0}) is None  # too short to say a speed
    assert inn.speed("part", {2000: 1.0, 2001: 2.0, 2020: 5.0, 2021: 6.0, 2022: 7.0, 2025: 10.0}) == \
        {"fromYear": 2020, "toYear": 2025, "kind": "points-par-an", "perYear": 1.0}


def test_flags_are_kept_as_published(doc):
    cars = measures(doc)["voitures-electriques"]["series"][0]
    assert cars["flags"][-1] == "b" and cars["flags"][0] is None
    assert measures(doc)["ia-entreprises"]["series"][0]["flags"][2] == "b"  # 2023: break in series


def test_a_domain_without_a_measure_says_so_and_what_was_tried(raw, monkeypatch):
    monkeypatch.setattr(inn, "SPECS", [s for s in inn.SPECS if s.domain != "habitat-et-construction"])
    doc = json.loads(inn.derive(raw, "2026-12-27T00:00:00Z", TODAY))
    habitat = next(d for d in doc["domains"] if d["slug"] == "habitat-et-construction")
    assert habitat["measures"] == [] and habitat["missing"] == "Nous n'avons pas encore trouvé de mesure sûre." and habitat["tried"] == []
    fails = {n for n, ok, _ in inn.verify(json.dumps(doc).encode(), TODAY) if not ok}
    assert fails == set()  # a domain declared without a measure is a valid page: it says so
    assert all(d["tried"] for d in doc["domains"] if d["slug"] in ("energie", "sante-et-vivant"))


@pytest.mark.parametrize("change, check", [
    (lambda d: measures(d)["voitures-electriques"]["series"][0]["values"].__setitem__(-1, 190.0), "plage"),
    (lambda d: measures(d)["recherche-depense"]["series"][0]["values"].__setitem__(-1, float("nan")), "plage"),
    (lambda d: measures(d)["recherche-depense"]["series"][0]["values"].__setitem__(-3, 4.5), "saut"),
    (lambda d: measures(d)["solaire-prix"]["series"][0]["values"].__setitem__(-1, 1.5), "saut"),
    (lambda d: measures(d)["recyclage-dechets"]["years"].__setitem__(-1, 2030), "forme"),
    (lambda d: measures(d)["recyclage-dechets"]["series"][0]["values"].pop(), "forme"),
    (lambda d: measures(d)["recyclage-dechets"]["series"][0]["flags"].__setitem__(0, "x"), "forme"),
    (lambda d: measures(d)["recyclage-dechets"]["series"][0]["values"].__setitem__(-1, None), "forme"),
    (lambda d: measures(d)["recyclage-dechets"]["source"].__setitem__("date", None), "dates"),
    (lambda d: measures(d)["recyclage-dechets"]["source"].__setitem__("licence", ""), "dates"),
    (lambda d: measures(d)["cancer-mortalite"]["speed"].__setitem__("toYear", 2021), "vitesse"),
    (lambda d: measures(d)["cancer-mortalite"].__setitem__("meaning", "Un signe de corruption."), "vocabulaire"),
    (lambda d: d["domains"].pop(0), "domaines"),
    (lambda d: d["domains"].reverse(), "domaines"),
    (lambda d: d["domains"][0].__setitem__("missing", "Nous n'avons pas encore trouvé de mesure sûre."), "sans mesure"),
    (lambda d: d["coverage"].__setitem__("points", 1), "couverture"),
    (lambda d: d["domains"][0]["measures"].clear(), "sans mesure"),
])
def test_each_check_fails_when_it_should(doc, change, check):
    change(doc)
    assert check in failed(doc)


def test_a_stalled_source_is_refused(doc):
    assert "fraîcheur" not in failed(doc)
    assert "fraîcheur" in failed(doc, dt.date(2030, 6, 1))  # no source is five years late
    old = measures(doc)["genome-cout"]
    assert 2026 - old["latest"]["year"] <= inn.BY_ID["genome-cout"].lag  # the frozen series is declared as such


def test_a_broken_contract_is_refused(doc):
    del doc["overall"]["title"]
    assert failed(doc) == {"contrat"}
    assert [n for n, ok, _ in inn.verify(b"{", TODAY) if not ok] == ["innovation:contrat"]


def test_the_too_big_file_is_refused(body, monkeypatch):
    monkeypatch.setattr(inn, "MAX_BYTES", 1000)
    assert "innovation:taille" in {n for n, ok, _ in inn.verify(body, TODAY) if not ok}


def test_every_source_is_declared_with_a_licence_a_cadence_and_an_address():
    sources = load_sources()
    used = {s.source for s in inn.SPECS}
    assert used == {i for i in sources if i.startswith("innovation-")}
    for i in used:
        s = sources[i]
        assert s.licence and s.cadence and s.url.startswith("https://") and s.limits and s.fetch["kind"] == "innovation"
    assert all(s.page[1].startswith("https://") for s in inn.SPECS)
    assert {k for s in inn.SPECS for k in s.keys} <= set(inn.ESTAT) | set(inn.OWID_SLUGS) | set(inn.COMPOSITE)


def test_every_asked_answer_is_read(raw):
    assert set(raw) == set(inn.ESTAT) | set(inn.OWID_SLUGS) | set(inn.COMPOSITE)
    assert all(f.url.startswith("https://") and f.date for f in raw.values())


def test_a_changed_csv_is_refused(raw):
    bad = dict(raw) | {"owid-solaire": inn.Fetched(b"entity,code,year,cost,more\nWorld,OWID_WRL,2020,1,2\n", "u", "2026-01-01")}
    with pytest.raises(ValueError, match="colonnes changées"):
        inn.owid_points(bad, "owid-solaire")


def test_cordis_sums_by_the_year_a_project_starts():
    out = inn.cordis_totals(FIX / "cordis-extract.zip")
    with zipfile.ZipFile(FIX / "cordis-extract.zip") as z:
        starts = {r["id"]: r["startDate"][:4] for r in csv.DictReader(io.TextIOWrapper(z.open("project.csv"), "utf-8-sig"), delimiter=";")}
        orgs = list(csv.DictReader(io.TextIOWrapper(z.open("organization.csv"), "utf-8-sig"), delimiter=";"))
    for year in ("2022", "2023"):
        mine = [o for o in orgs if starts[o["projectID"]] == year]
        assert out[year]["total"] == round(sum(float(o["netEcContribution"]) for o in mine), 2)
        assert out[year]["france"] == round(sum(float(o["netEcContribution"]) for o in mine if o["country"] == "FR"), 2)
        assert out[year]["projects"] == len({o["projectID"] for o in mine})
        assert out[year]["projectsFrance"] == len({o["projectID"] for o in mine if o["country"] == "FR"})
    assert 0 < out["2022"]["france"] < out["2022"]["total"]


def test_a_source_that_fails_stops_the_run_and_writes_nothing(tmp_path, monkeypatch):
    def broken(today):
        raise RuntimeError("Eurostat nrg_bal_peh : réponse sans donnée")

    monkeypatch.setattr(inn, "fetch", broken)
    dest = tmp_path / "innovation-mesures.json"
    results = inn.run(dest, today=TODAY)
    assert [(n, ok) for n, ok, _ in results] == [("innovation:lecture", False)] and not dest.exists()
    assert "réponse sans donnée" in results[0][2]


def test_a_failing_check_writes_nothing_and_a_clean_run_writes_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(inn, "SNAP", FIX.parent / "nothing-here")
    monkeypatch.setattr(inn, "newest", lambda root=None: FIX)
    dest = tmp_path / "pages" / "innovation-mesures.json"
    results = inn.run(dest, offline=True, today=dt.date(2030, 6, 1))  # every source is then years late
    assert any(not ok for _, ok, _ in results) and not dest.exists()
    results = inn.run(dest, offline=True, today=TODAY)
    assert all(ok for _, ok, _ in results) and json.loads(dest.read_bytes())["coverage"]["measures"] == len(inn.SPECS)


def test_snapshots_are_saved_and_read_back(raw, tmp_path):
    folder = inn.save(raw, "2026-12-27", tmp_path)
    again = inn.load(folder)
    assert again.keys() == raw.keys() and all(again[k].body == raw[k].body and again[k].date == raw[k].date for k in raw)
    assert inn.newest(tmp_path) == folder
    with pytest.raises(FileNotFoundError):
        inn.newest(tmp_path / "empty")
