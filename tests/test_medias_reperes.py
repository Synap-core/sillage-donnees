"""Sillage Médias, repères: ownership and CPPAP identity, from small committed fixtures. The fact-check feeds are gone."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from sillage import snapshot
from sillage.manifest import load_sources
from sillage.medias import ownership as own
from sillage.medias import reperes

FIX = Path(__file__).parent / "fixtures" / "medias"


def make_get(broken: set[str] = frozenset(), drop_column: str | None = None):
    """A fake transport serving the fixtures; URLs of `broken` source ids raise like a dead feed."""
    src = load_sources()
    dead = {src[sid].fetch["url"] for sid in broken if "url" in src[sid].fetch}

    def get(url: str) -> bytes:
        if url in dead:
            raise ConnectionError("HTTP 403")
        if url == src[own.CPPAP].fetch["url"]:
            return (FIX / "cppap.csv").read_bytes()
        name = url.rsplit("/", 1)[-1]
        data = (FIX / "mdiplo" / name).read_bytes()
        if drop_column and name == "medias.tsv":
            lines = data.decode().split("\n")
            lines[0] = lines[0].replace(drop_column, "Renommee")
            data = "\n".join(lines).encode()
        return data

    return get


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "RAW", tmp_path / "raw")
    from sillage.medias import ownership

    real = load_sources

    def small():  # the real entries, with the outlet-count window shrunk to the fixture
        s = dict(real())
        m = s[ownership.MDIPLO]
        s[ownership.MDIPLO] = dataclasses.replace(m, reconciliation={"min_media": 4, "max_media": 10})
        return s

    monkeypatch.setattr(reperes, "load_sources", small)
    return tmp_path


def run(tmp, **kw):
    dest, people = tmp / "out" / "medias-reperes.json", tmp / "out" / "personnes.json"
    results = reperes.run(dest, people, get=kw.pop("get", make_get()), **kw)
    return results, dest, people


def load(dest: Path) -> dict:
    return json.loads(dest.read_text())


def failed(results):
    return [r for r in results if not r[1] and not r[0].startswith("collect:")]


def test_ids_are_stable_and_unique(sandbox):
    results, dest, _ = run(sandbox)
    assert not failed(results), results
    doc = load(dest)
    ids = [r["externalId"] for r in doc["records"]]
    assert len(ids) == len(set(ids))
    assert ids == sorted(ids)
    assert "sillage-media:le-quotidien-test" in ids and "sillage-owner:groupe-alpha" in ids
    assert "insee-siren:123456789" in ids  # SIREN = first 9 of the SIRET published by the Ministry
    assert not any(r["profileSlug"] == "fact-check" for r in doc["records"]), "no fact-check is read any more"
    assert doc["methodVersion"] == 1 and set(doc["sources"]) == {own.MDIPLO, own.CPPAP}
    assert all(set(v) == {"sha256", "lastUpdated", "fetchedAt"} for v in doc["sources"].values())


def test_ownership_records(sandbox):
    _, dest, _ = run(sandbox)
    by = {r["externalId"]: r for r in load(dest)["records"]}
    q = by["sillage-media:le-quotidien-test"]
    assert q["properties"] == {"mediatype": "pqn", "cppap": "0123 C 45678", "ipg": True}
    assert q["links"] == {"publisher": "insee-siren:123456789", "owners": ["sillage-owner:groupe-alpha"]}
    g = by["sillage-media:la-gazette-locale"]
    assert g["properties"]["mediatype"] == "pqr" and g["links"]["owners"] == ["sillage-owner:groupe-alpha", "sillage-owner:holding-beta"]
    assert by["sillage-media:radio-exemple"]["properties"] == {"mediatype": "radio"}  # never matched to the CPPAP
    assert "cppap" not in by["sillage-media:site-pur"]["properties"]  # two registered titles share the name: no guess
    assert "sillage-media:ancien-titre" not in by  # disparu
    assert all(r["properties"] == {} for r in by.values() if r["profileSlug"] == "company")


def test_natural_persons_are_listed_apart_never_written(sandbox):
    _, dest, people = run(sandbox)
    text = dest.read_text()
    assert "Alice Exemple" not in text and "Famille Modèle" not in text
    assert [(p["person"], p["target"]) for p in json.loads(people.read_text())["rows"]] == [
        ("Alice Exemple", "Site Pur"), ("Famille Modèle", "Holding Beta")]


def test_second_run_is_identical(sandbox):
    _, dest, _ = run(sandbox)
    first = load(dest)
    _, dest2, _ = run(sandbox, offline=True)
    second = load(dest2)
    for d in (first, second):
        d.pop("generatedAt")
    assert first == second


def test_a_column_change_is_caught_and_nothing_is_written(sandbox):
    results, dest, _ = run(sandbox, get=make_get(drop_column="Echelle"))
    assert not dest.exists()
    bad = failed(results)
    assert any(n == "schema:ownership" and "Echelle" in d for n, _, d in bad), results
    assert ("write", False, "rien n'a été écrit") in results


def test_cppap_column_change_is_caught():
    with pytest.raises(ValueError, match="siret"):
        own.cppap_rows(b'"editeur";"numero_cppap"\n"X";"1"\n', ["siret"])


def test_the_three_fact_check_feeds_are_not_fetched_any_more():
    """Their sites reserve automatic reading: no source, no fetch, nothing of them in the output."""
    ids = set(load_sources())
    assert not {i for i in ids if i.startswith("factcheck-")}
    assert reperes.source_ids() == {"ownership": [own.MDIPLO, own.CPPAP]}


def test_one_dead_source_does_not_stop_the_rest_and_keeps_its_last_snapshot(sandbox):
    run(sandbox)
    dead = own.CPPAP
    results, dest, _ = run(sandbox, get=make_get(broken={dead}))
    assert (f"collect:{dead}", False) == next((n, ok) for n, ok, _ in results if n == f"collect:{dead}")
    assert not failed(results), results
    assert dead in load(dest)["sources"]


def test_a_busy_server_is_asked_again_and_a_refusal_is_not(monkeypatch):
    import httpx
    import pytest

    from sillage.medias import ownership

    answers = [503, 200]
    monkeypatch.setattr(ownership.time, "sleep", lambda s: None)
    monkeypatch.setattr(ownership, "client", lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(answers.pop(0), content=b"ok"))))
    assert ownership.Get("https://example.org/f") == b"ok" and not answers
    answers[:] = [404, 200]
    with pytest.raises(httpx.HTTPStatusError):
        ownership.Get("https://example.org/f")
    assert answers == [200]
