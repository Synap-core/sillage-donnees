"""Mesures: the curated file passes its own gate, every record fits the pod's kinds, and the gate refuses what it must."""

from __future__ import annotations

import copy
import datetime as dt
import json
from collections import Counter

import pytest
import yaml

from sillage import mesures


@pytest.fixture(scope="module")
def doc() -> dict:
    return mesures.load()


def failed(results) -> list[str]:
    return [n for n, ok, _ in results if not ok]


def test_curated_file_passes_every_check(doc):
    assert failed(mesures.verify(doc)) == []


def test_three_to_six_measures_and_a_shock_for_each_recession(doc):
    per = Counter(m["episode"] for m in doc["mesures"])
    assert set(per) == mesures.EPISODES
    assert all(3 <= n <= 6 for n in per.values()), per
    assert {c["episode"] for c in doc["chocs"]} == mesures.EPISODES


def test_every_source_is_https_official_and_carries_its_figure(doc):
    for item in [*doc["mesures"], *doc["chocs"]]:
        assert item["sources"], item["id"]
        for s in item["sources"]:
            assert s["url"].startswith("https://") and s["figure"] and s["publisher"], (item["id"], s)


def test_records_use_only_the_pod_kinds_fields_and_enums(doc):
    recs = mesures.records(doc)
    ids = {r["externalId"] for r in recs}
    assert len(ids) == len(recs)
    for r in recs:
        assert r["space"] == "economie"
        assert set(r["properties"]) <= mesures.FIELDS[r["profileSlug"]], r["externalId"]
        assert all(t in ids for t in r["links"].values())
        assert set(r) == {"externalId", "profileSlug", "title", "properties", "links", "space", "provenance"}
    for r in recs:
        if r["profileSlug"] == "policy-measure":
            assert r["properties"]["lever"] in mesures.LEVERS
            assert r["properties"]["legal-ref"] and r["properties"]["value-after"]
        if r["profileSlug"] == "economic-episode":
            assert r["properties"]["episode-type"] in mesures.EPISODE_TYPES
    # the country record is only a name others link to: no properties, no links (the sync treats it as ensure-only)
    country = next(r for r in recs if r["profileSlug"] == "country")
    assert country["externalId"] == "sillage-country:FR" and country["properties"] == {} and country["links"] == {}


def test_known_figures_are_written_as_read(doc):
    by = {m["id"]: m for m in doc["mesures"]}
    assert "360 Md€" in by["lfr-2008-garantie-financement"]["value_after"]
    assert by["tva-2014"]["value_before"].startswith("19,6 %") and by["tva-2014"]["effective"] == dt.date(2014, 1, 1)
    assert "300 Md€" in by["pge-2020"]["value_after"]
    assert by["bce-hausses-2026"]["value_after"].startswith("2,75 %")
    assert "adopted" not in by["prime-carburant-2026"]  # the source gives no date: left empty, not guessed


def test_run_writes_the_pod_file_only_when_the_gate_passes(tmp_path, doc):
    dest = tmp_path / "pod" / "economie-mesures.json"
    assert failed(mesures.run(dest=dest)) == []
    out = json.loads(dest.read_text())
    assert out["methodVersion"] == mesures.METHOD_VERSION and isinstance(out["records"], list) and out["sources"]
    assert len(out["records"]) == 1 + len(doc["mesures"]) + len(doc["chocs"])

    bad = copy.deepcopy(doc)
    bad["mesures"][0]["lever"] = "idéologie"
    src = tmp_path / "bad.yaml"
    src.write_text(yaml.safe_dump(bad, allow_unicode=True))
    dest2 = tmp_path / "out2.json"
    assert "mesures:levier" in failed(mesures.run(src=src, dest=dest2))
    assert not dest2.exists()


@pytest.mark.parametrize("mutate,check", [
    (lambda d: d["mesures"][0].update(lever="idéologie"), "mesures:levier"),
    (lambda d: d["mesures"][0].update(title="Mesure qui a provoqué la crise"), "mesures:neutralite"),
    (lambda d: d["mesures"][0].update(instrument="Mesure de gauche"), "mesures:neutralite"),
    (lambda d: d["mesures"][0].update(sources=[]), "mesures:sources"),
    (lambda d: d["mesures"][0]["sources"][0].update(url="http://www.senat.fr/x"), "mesures:sources"),
    (lambda d: d["mesures"][0]["sources"][0].update(url="https://example.com/x"), "mesures:sources"),
    (lambda d: d["mesures"][0]["sources"][0].update(figure=""), "mesures:sources"),
    (lambda d: d["mesures"][0].update(episode="FR:1992-Q1"), "mesures:episode"),
    (lambda d: d["mesures"][0].update(adopted="08/10/2008"), "mesures:dates"),
    (lambda d: d["mesures"][0].update(value_after=None), "mesures:valeur-apres"),
    (lambda d: d["mesures"][0].update(legal_ref=""), "mesures:legal"),
    (lambda d: d["mesures"][0].update(invente="x"), "mesures:cles"),
    (lambda d: d["chocs"][0].update(episode_type="nouveau type"), "mesures:type-choc"),
    (lambda d: [d["mesures"].pop(0) for _ in range(3)], "mesures:effectif"),
    (lambda d: d["mesures"].append({**d["mesures"][0]}), "mesures:mesure:id-unique"),
])
def test_the_gate_refuses(doc, mutate, check):
    bad = copy.deepcopy(doc)
    mutate(bad)
    assert check in failed(mesures.verify(bad))


def test_a_shock_with_no_fitting_type_goes_under_sans_type_without_a_record(doc):
    d = copy.deepcopy(doc)
    d["chocs"][0]["episode_type"] = "choc commercial"
    d["sans_type"] = [{"id": d["chocs"][0]["id"]}]
    assert "mesures:type-choc" not in failed(mesures.verify(d))
    assert d["chocs"][0]["id"] not in " ".join(r["externalId"] for r in mesures.records(d))
