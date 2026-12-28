"""Sillage financeurs: the validator for curated/innovation-financeurs.yaml."""

from __future__ import annotations

import copy

import pytest

from sillage import financeurs

F = {"name": "ARC", "country": "AU", "type": "public", "url": "https://example.test/p", "quote": "supported by the ARC"}
OK = {"roster": ["a", "b"], "advances": [
    {"id": "a", "title": "A", "funders": [F]},
    {"id": "b", "title": "B", "non_trouve": "paper and press release read, no statement"}]}


def test_sound_file_has_no_problem():
    assert financeurs.validate(OK) == []


def test_missing_and_duplicate_and_unknown_advance():
    d = copy.deepcopy(OK)
    d["advances"] = [d["advances"][0], d["advances"][0], {"id": "z", "title": "Z", "non_trouve": "x"}]
    p = " ".join(financeurs.validate(d))
    assert "b: advance missing" in p and "a: present 2 times" in p and "z: not in roster" in p


def test_funder_needs_url_and_quote():
    d = copy.deepcopy(OK)
    d["advances"][0]["funders"] = [{**F, "url": "", "quote": ""}]
    p = " ".join(financeurs.validate(d))
    assert "missing url" in p and "missing quote" in p


def test_quote_limited_to_25_words_and_type_enum():
    d = copy.deepcopy(OK)
    d["advances"][0]["funders"] = [{**F, "quote": "mot " * 26, "type": "ngo"}]
    p = " ".join(financeurs.validate(d))
    assert "26 words" in p and "type 'ngo'" in p


def test_entry_needs_exactly_one_of_funders_or_non_trouve():
    d = copy.deepcopy(OK)
    d["advances"][1] = {"id": "b", "title": "B"}
    d["advances"][0]["non_trouve"] = "x"
    assert len([x for x in financeurs.validate(d) if "exactly one" in x]) == 2


def test_only_official_ids():
    d = copy.deepcopy(OK)
    d["advances"][0]["funders"] = [{**F, "ids": {"siren": "1", "nom": "x"}}]
    assert "unofficial id keys ['nom']" in " ".join(financeurs.validate(d))


def test_summary_counts():
    s = financeurs.summary(OK)
    assert (s["found"], s["non_trouve"], s["with_public_funder"]) == (1, 1, 1)


@pytest.mark.skipif(not financeurs.FILE.exists(), reason="the reviewed file is kept outside this repository")
def test_committed_file_is_sound():
    problems, counts = financeurs.run()
    assert problems == [] and counts["advances"] == 34
