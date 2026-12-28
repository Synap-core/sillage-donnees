"""Radar: ids are stable and unique, withdrawals only when the text says so, no birth date in any output."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from sillage import radar

FIX = Path(__file__).parent / "fixtures" / "radar"
PATHS = {
    "bordeaux-deliberations": FIX / "bor_deliberations.csv",
    "bordeaux-metropole-deliberations": FIX / "met_deliberations.csv",
    "rne-conseillers-municipaux": FIX / "elus-conseillers-municipaux-cm.csv",
    "rne-conseillers-communautaires": FIX / "elus-conseillers-communautaires-epci.csv",
    "rne-maires": FIX / "elus-maires-mai.csv",
}


def stable(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "generatedAt"}


@pytest.fixture(scope="module")
def out():
    results, docs, counts = radar.compute(PATHS, {})
    assert docs is not None, [r for r in results if not r[1]]
    return results, docs, counts


def by_id(doc: dict) -> dict[str, dict]:
    return {r["externalId"]: r for r in doc["records"]}


def test_every_check_passes_on_the_fixtures(out):
    results, _, _ = out
    assert [r for r in results if not r[1]] == []


def test_ids_and_titles_are_unique_and_stable(out):
    _, (d, e), _ = out
    for doc in (d, e):
        ids = [r["externalId"] for r in doc["records"]]
        titles = [r["title"] for r in doc["records"]]
        assert len(ids) == len(set(ids)) and len(titles) == len(set(titles))
        assert ids == sorted(ids)
    assert "sillage-delib:bordeaux:2024/10:2024-03-05" in by_id(d)
    assert "sillage-mandat:camille-modele:bordeaux" in by_id(e)


def test_second_run_is_identical(out):
    _, docs, counts = out
    _, again, counts2 = radar.compute(PATHS, {})
    assert [stable(x) for x in again] == [stable(x) for x in docs] and counts == counts2


def test_only_property_deliberations_with_a_vote_and_the_rule_is_recorded(out):
    _, (d, _), counts = out
    got = {r["externalId"]: r["provenance"]["rules"] for r in d["records"] if r["profileSlug"] == "deliberation"}
    assert got == {
        "sillage-delib:bordeaux:2024/10:2024-03-05": ["occupation"],
        "sillage-delib:bordeaux:2024/11:2024-03-05": ["bail"],
        "sillage-delib:bordeaux:2025/1:2025-02-04": ["cession"],  # the same number without a vote date is left out
        "sillage-delib:bordeaux:2025/4:2025-02-04": ["vente"],
        "sillage-delib:bordeaux:2025/4:2025-03-11": ["location"],  # same number, another session: another id
        "sillage-delib:bordeaux:2025/6:2025-03-11": ["mise-a-disposition-de-bien"],
        "sillage-delib:bordeaux:2025/7:2025-03-11": ["cession"],
        "sillage-delib:bordeaux-metropole:2024-1:2024-02-23": ["cession"],
        "sillage-delib:bordeaux-metropole:2024-2:2024-02-23": ["mise-a-disposition-de-bien"],
        "sillage-delib:bordeaux-metropole:2024-3:2024-02-23": ["transfert-de-bien"],
        "sillage-delib:bordeaux-metropole:2024-3:2024-04-12": ["location"],
    }
    assert counts["bordeaux"]["unvoted"] == 2  # the postponed row and the one withdrawn from the agenda


def test_withdrawal_only_when_the_text_says_so(out):
    _, (d, _), counts = out
    recs = by_id(d)
    named = {i: r["properties"]["elus-deportes"] for i, r in recs.items() if "elus-deportes" in r["properties"]}
    assert named == {
        "sillage-delib:bordeaux:2024/10:2024-03-05": ["Alice DURAND-TEST", "Bruno EXEMPLE"],
        "sillage-delib:bordeaux:2025/7:2025-03-11": ["Claude ESSAI", "Denis MAQUETTE"],
    }
    assert counts["bordeaux"]["withdrawal"] == 2
    # a group, an abstention and « quitté la séance » fill nothing
    assert "elus-deportes" not in recs["sillage-delib:bordeaux:2025/6:2025-03-11"]["properties"]
    assert "elus-deportes" not in recs["sillage-delib:bordeaux:2024/11:2024-03-05"]["properties"]
    assert "elus-deportes" not in recs["sillage-delib:bordeaux-metropole:2024-2:2024-02-23"]["properties"]


def test_no_amount_beneficiary_or_rapporteur(out):
    _, (d, _), _ = out
    for r in d["records"]:
        assert not {"montant", "beneficiaire", "rapporteur"} & (set(r["properties"]) | set(r["links"]))


def test_people_and_mandates_stay_inside_bordeaux_and_the_metropole(out):
    _, (_, e), counts = out
    recs = e["records"]
    assert counts["elus"] == {"persons": 6, "homonyms": 1, "cm": 4, "epci": 3, "maires": 1}
    assert not [r for r in recs if "AUTRE" in r["title"] or "HORS" in r["title"]]
    mandates = by_id(e)
    camille = mandates["sillage-mandat:camille-modele:bordeaux"]
    assert camille["properties"] == {"fonction": "Maire", "niveau": "commune", "debut": "2026-03-22", "source-url": radar.RNE_URL}
    assert camille["links"] == {"elu": "sillage-elu:camille-modele", "collectivite": "insee-siren:213300635"}
    # one person with a seat in both assemblies has one record and two mandates
    assert mandates["sillage-mandat:bruno-exemple:bordeaux"]["links"]["elu"] == mandates["sillage-mandat:bruno-exemple:bordeaux-metropole"]["links"]["elu"]
    assert mandates["sillage-mandat:bruno-exemple:bordeaux-metropole"]["properties"]["niveau"] == "intercommunalite"


def test_homonyms_get_distinct_ids_and_titles_without_any_date(out):
    _, (_, e), _ = out
    claires = sorted(r["title"] for r in e["records"] if r["profileSlug"] == "person" and "Claire" in r["title"])
    assert claires == ["Claire MARTIN (homonyme 1)", "Claire MARTIN (homonyme 2)", "Claire MARTIN (homonyme 3)"]
    assert {"sillage-elu:claire-martin-1", "sillage-elu:claire-martin-2", "sillage-elu:claire-martin-3"} <= by_id(e).keys()


def test_no_birth_date_reaches_the_output(out):
    _, docs, _ = out
    text = json.dumps(docs, ensure_ascii=False)
    assert "naissance" not in text
    # and the gate itself catches a leak
    leaky = json.loads(json.dumps(docs[1]))
    leaky["records"][0]["title"] += " naissance-test-A"
    assert not all(ok for n, ok, _ in radar.verify("elus", leaky, {"naissance-test-A"}) if n.endswith("vie-privee"))


def test_a_field_outside_the_pods_list_is_caught(out):
    _, (_, e), _ = out
    bad = json.loads(json.dumps(e))
    next(r for r in bad["records"] if r["profileSlug"] == "mandate")["properties"]["naissance"] = "x"
    assert not [ok for n, ok, _ in radar.verify("elus", bad) if n.endswith("champs")][0]


def test_a_schema_change_is_caught_and_nothing_is_derived(tmp_path):
    paths = dict(PATHS)
    for sid, p in PATHS.items():
        shutil.copy(p, tmp_path / p.name)
        paths[sid] = tmp_path / p.name
    broken = paths["bordeaux-deliberations"]
    broken.write_text(broken.read_text().replace("tech_delibs_dde_titre", "titre_renomme", 1))
    results, docs, _ = radar.compute(paths, {})
    assert docs is None
    assert [n for n, ok, _ in results if not ok] == ["schema:bordeaux-deliberations"]


def test_a_collision_between_two_deliberations_is_caught(out):
    _, (d, _), _ = out
    twice = json.loads(json.dumps(d))
    twice["records"].append(dict(twice["records"][0]))
    assert [ok for n, ok, _ in radar.verify("deliberations", twice) if n.endswith("externalId-unique")] == [False]


def test_a_dangling_link_is_caught(out):
    _, (d, _), _ = out
    bad = json.loads(json.dumps(d))
    bad["records"][-1]["links"]["collectivite"] = "insee-siren:000000000"
    assert [ok for n, ok, _ in radar.verify("deliberations", bad) if n.endswith("liens")] == [False]


def test_nothing_is_written_when_a_check_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(radar, "require", lambda sid: (PATHS[sid], type("M", (), {"sha256": "x", "lastUpdated": "d", "fetchedAt": "f"})()))
    results, _ = radar.run(tmp_path / "pod")  # the fixture has 4 city councillors: outside the real bounds
    assert not all(ok for _, ok, _ in results)
    assert not (tmp_path / "pod").exists()
