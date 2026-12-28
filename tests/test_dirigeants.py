"""The companies that direct a company (annuaire des entreprises): what is kept, what is never kept, the cache, the chains."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from sillage import dirigeants as dg

TODAY = dt.date(2026, 12, 29)
# a real shape of the API (Eiffage Route Nord Est, 2026-12-28), plus a natural person that must never be read
RESULT = {"siren": "402096267", "nom_complet": "EIFFAGE ROUTE NORD EST", "dirigeants": [
    {"siren": "433736170", "denomination": "EIFFAGE INFRASTRUCTURES GESTION ET DEVELOPPEMENT", "qualite": "Président de SAS", "type_dirigeant": "personne morale"},
    {"siren": "784824153", "denomination": "MAZARS", "qualite": "Commissaire aux comptes titulaire", "type_dirigeant": "personne morale"},
    {"nom": "DUPONT", "prenoms": "Camille", "qualite": "Directeur général", "type_dirigeant": "personne physique", "date_de_naissance": "1970-01"},
    {"siren": "552 025 314", "denomination": "COLAS SA", "qualite": "Administrateur", "type_dirigeant": "personne morale"},
    {"siren": "12345678", "denomination": "SIREN FAUX", "qualite": "Gérant", "type_dirigeant": "personne morale"},
    {"denomination": "SOCIETE ETRANGERE", "qualite": "Gérant", "type_dirigeant": "personne morale"},
]}


@pytest.mark.parametrize("quality,role", [
    ("Président de SAS", "dirige"), ("Président de SASU", "dirige"), ("Gérant", "dirige"), ("Co-gérant", "dirige"), ("Associé unique", "dirige"),
    ("Associé indéfiniment responsable", "dirige"), ("Directeur général", "dirige"),
    ("Administrateur", "siege"), ("Membre du conseil de surveillance", "siege"), ("Membre du directoire", "siege"),
    ("Président du conseil de surveillance", "siege"), ("Président du conseil d'administration", "siege"),
    ("Commissaire aux comptes titulaire", None), ("Commissaire aux comptes suppléant", None), ("Liquidateur", None), ("", None), (None, None),
])
def test_classify(quality, role):
    assert dg.classify(quality) == role


def test_only_companies_with_a_valid_siren_and_a_known_quality_are_kept():
    links = dg.links_of(RESULT)
    assert [(x["siren"], x["role"], x["quality"]) for x in links] == [("433736170", "dirige", "Président de SAS"), ("552025314", "siege", "Administrateur")]
    flat = json.dumps(links, ensure_ascii=False)
    assert "DUPONT" not in flat and "Camille" not in flat and "1970" not in flat and "MAZARS" not in flat  # never a person, no auditor
    assert set(links[0]) == {"siren", "name", "quality", "role"}


def test_a_natural_person_is_not_read_past_its_type():
    class Poisoned(dict):
        def get(self, key, default=None):
            if key != "type_dirigeant":
                raise AssertionError(f"read {key} of a natural person")
            return super().get(key, default)

    assert dg.keep(Poisoned({"type_dirigeant": "personne physique", "nom": "X", "qualite": "Gérant"})) is None


def test_a_company_does_not_direct_itself_and_duplicates_collapse():
    r = {"siren": "552025314", "dirigeants": [
        {"siren": "552025314", "denomination": "COLAS SA", "qualite": "Gérant", "type_dirigeant": "personne morale"},
        {"siren": "572015246", "denomination": "BOUYGUES", "qualite": "Gérant", "type_dirigeant": "personne morale"},
        {"siren": "572015246", "denomination": "BOUYGUES", "qualite": "Gérant", "type_dirigeant": "personne morale"}]}
    assert [x["siren"] for x in dg.links_of(r)] == ["572015246"]


def test_the_first_leader_to_follow_is_a_president_then_a_manager():
    r = {"siren": "402096267", "dirigeants": [
        {"siren": "552025314", "denomination": "A", "qualite": "Associé unique", "type_dirigeant": "personne morale"},
        {"siren": "572015246", "denomination": "B", "qualite": "Gérant", "type_dirigeant": "personne morale"},
        {"siren": "329338883", "denomination": "C", "qualite": "Président de SAS", "type_dirigeant": "personne morale"},
        {"siren": "356000000", "denomination": "D", "qualite": "Administrateur", "type_dirigeant": "personne morale"}]}
    assert [x["siren"] for x in dg.links_of(r)] == ["329338883", "572015246", "552025314", "356000000"]


def test_cache_round_trip_and_staleness(tmp_path):
    cache = {"402096267": {"at": "2026-12-28", "found": True, "links": dg.links_of(RESULT)}}
    dg.save_cache(cache, tmp_path / "c" / "dirigeants.json")
    assert dg.load_cache(tmp_path / "c" / "dirigeants.json") == cache and not (tmp_path / "c" / "dirigeants.part").exists()
    assert dg.load_cache(tmp_path / "none.json") == {}
    assert dg.stale(None, "402096267", TODAY) and not dg.stale(cache["402096267"], "402096267", TODAY)
    old = {"at": "2026-10-01", "found": True, "links": []}  # 89 days: older than 34 days whatever the SIREN
    assert dg.stale(old, "402096267", TODAY) and dg.stale(old, "552025314", TODAY)


def test_chain_climbs_the_first_company_that_directs_and_cuts_loops():
    def entry(*links):
        return {"at": "2026-12-28", "found": True, "links": list(links)}

    def lk(siren, role="dirige", q="Président de SAS"):
        return {"siren": siren, "name": "N" + siren, "quality": q, "role": role}

    cache = {"100000009": entry(lk("200000008")), "200000008": entry(lk("300000007", "siege", "Administrateur"), lk("400000006")),
             "400000006": entry(lk("100000009"))}  # a loop back to the start
    chain = dg.chain_of("100000009", cache)
    assert [(x["siren"], x["level"]) for x in chain] == [("200000008", 1), ("400000006", 2)]  # the board member is not followed; the loop is cut
    long = {f"{i:09d}": entry(lk(f"{i + 1:09d}")) for i in range(1, 20)}
    assert len(dg.chain_of("000000001", long)) == dg.MAX_LEVELS
    assert dg.chain_of("999999999", cache) == []


def test_fetch_skips_what_is_fresh_and_counts_the_unclassified(monkeypatch):
    asked = []

    def fake(c, limiter, siren, today):
        asked.append(siren)
        return siren, ({"at": today.isoformat(), "found": True, "links": []} if siren != "552025314" else None), dg.Counter({"représentant permanent": 1})

    monkeypatch.setattr(dg, "_one", fake)
    cache = {"402096267": {"at": "2026-12-28", "found": True, "links": []}}
    stats = dg.fetch(["402096267", "552025314", "572015246", "572015246"], cache, TODAY, log=lambda *_: None)
    assert sorted(asked) == ["552025314", "572015246"] and stats["errors"] == 1 and stats["cached"] == 1 and "552025314" not in cache
    assert stats["unknownQualities"] == [("représentant permanent", 2)]
