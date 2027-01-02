"""`sillage arbre`: the contract mirror, the pure rules on hand-made inputs, a replay on a small synthetic world, and every check that
stops the run. The real page of 2026-12-28 (tests/fixtures/arbre/arbre.json) is the frozen extract the checks read.

Written on a Mac where tests may not run: the file was never run with pytest. The replay world was tried once in a throwaway script.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re

import httpx
import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import arbre as ar
from sillage import innovation as inn
from sillage import models_arbre as m
from sillage import publish
from sillage.config import ROOT
from sillage.manifest import load_sources

FIX = ROOT / "tests" / "fixtures" / "arbre"
TODAY = dt.date(2026, 12, 28)


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "arbre.ts").read_text())
    return {hit[1]: _fields(hit[2]) for hit in re.finditer(r"export interface (\w+) \{(.*?)\n\}", ts, re.S)}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_arbre_interface_mirrored(name):
    errors: list[str] = []
    _compare(name, _interfaces()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"ARBRE_VERSION = {m.ARBRE_VERSION};" in (ROOT / "contract" / "arbre.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model) and x != "Model"} == set(_interfaces())


# ─── The real page ─────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def body():
    return (FIX / "arbre.json").read_bytes()


@pytest.fixture
def doc(body):
    return json.loads(body)


def mat_theme():
    return next(t for t in ar.load_themes() if t.slug == "materiaux-et-chimie")


ONLY = {"materiaux-et-chimie"}


def materials(doc) -> dict:
    return next(t for t in doc["themes"] if t["slug"] == "materiaux-et-chimie")


def failed(doc, today=TODAY) -> set[str]:
    return {n.split(":", 1)[1] for n, ok, _ in ar.verify(json.dumps(doc, ensure_ascii=False).encode(), today) if not ok}


def test_the_real_page_passes(body):
    assert {n for n, ok, _ in ar.verify(body, TODAY) if not ok} == set()
    assert len(body) < ar.MAX_BYTES


def test_eight_themes_in_the_order_of_the_innovation_tree_and_one_is_filled(doc):
    assert [t["slug"] for t in doc["themes"]] == [s for s, _ in inn.DOMAINS]
    assert [t["slug"] for t in doc["themes"] if t["rempli"]] == ["materiaux-et-chimie"]
    for t in doc["themes"]:
        if not t["rempli"]:
            assert t["points"] == [] and t["familles"] == [] and t["absent"]


def test_the_materials_tree_has_a_readable_size(doc):
    t = materials(doc)
    assert 50 <= len(t["points"]) <= 90
    assert 8 <= len(t["familles"]) <= 12 and all(len(f["points"]) <= ar.PER_FAMILY for f in t["familles"])
    assert t["mots"]["points"] == len(t["points"]) and t["mots"]["candidats"] > t["mots"]["choses"] > t["mots"]["points"]
    assert doc["couverture"]["points"] == len(t["points"]) and doc["couverture"]["themesRemplis"] == 1


def test_the_windows_never_hold_the_current_year(doc):
    assert doc["fenetres"] == {"travail": {"de": 2023, "a": 2025}, "avant": {"de": 2018, "a": 2020}}


def test_the_things_the_founder_wants_to_see_are_there(doc):
    pts = {p["id"]: p for p in materials(doc)["points"]}
    assert {"hemp", "wood", "jute-fiber", "clay", "adobe", "rammed-earth", "bioplastics", "cross-laminated-timber"} <= set(pts)
    assert (pts["hemp"]["nom"], pts["rammed-earth"]["nom"], pts["wood"]["nom"]) == ("Chanvre", "Pisé", "Bois")
    assert "jute" in pts["jute-fiber"]["aussiAppele"]  # « jute » alone is the same item: another name, not another point


def test_a_name_is_the_title_of_the_french_article_and_every_point_is_explained(doc):
    for p in materials(doc)["points"]:
        assert p["nomVerifie"] is True and not re.search(r"\s\(", p["nom"])
        assert p["wikipedia"]["url"].startswith("https://fr.wikipedia.org/wiki/") and p["wikipedia"]["licence"] == ar.WIKIPEDIA_LICENCE
        e = p["explication"]
        assert e["texte"] and e["url"].startswith("https://") and e["licence"] in ("CC0", ar.WIKIPEDIA_LICENCE)
        assert (e["source"] == "Wikidata") == (e["licence"] == "CC0")


def test_an_image_keeps_its_file_author_licence_and_page_and_is_never_downloaded(doc):
    pics = [p["image"] for p in materials(doc)["points"] if p["image"]]
    assert len(pics) > 30
    assert all(i["fichier"] and i["page"].startswith("https://commons.wikimedia.org/wiki/File:") for i in pics)
    assert sum(bool(i["auteur"] and i["licence"]) for i in pics) > 0.8 * len(pics)


def test_families_are_in_plain_french_from_reviewed_wikidata_classes(doc):
    t = materials(doc)
    names = {f["nom"] for f in t["familles"]}
    wanted = {name for _, name, _ in mat_theme().families}
    assert names <= wanted and {"Bois et dérivés", "Fibres végétales", "Béton et ciment"} <= names
    assert all(not f["nom"].startswith("Autour") for f in t["familles"])


def test_a_measure_not_counted_is_null_and_says_so_and_nothing_is_guessed(doc):
    t = materials(doc)
    wait = [p for p in t["points"] if p["aMesurer"]]
    assert wait and t["prochainAppel"]["points"] == len(wait) and t["prochainAppel"]["coutUsd"] == round(t["prochainAppel"]["appels"] * ar.CALL_USD, 4)
    for p in t["points"]:
        gaps = {k for k, v in (("travail", p["travail"]), ("avant", p["avant"]), ("france", p["france"]["etudes"]), ("portee", p["portee"]), ("age", p["age"]), ("annees", p["annees"])) if v is None}
        assert set(p["mesuresManquantes"]) == gaps and p["aMesurer"] == bool(gaps)
        assert p["travailPlancher"] >= ar.MIN_WORK and (p["travail"] is None or p["travail"] >= p["travailPlancher"])
    assert all(p["age"] is None for p in t["points"])  # the yearly counts were not in the snapshot: the call is prepared, not made


def test_measures_stay_apart_and_stage_is_never_guessed(doc):
    for p in materials(doc)["points"]:
        assert (p["stade"]["valeur"] is None) == (p["stade"]["projets"] < ar.MIN_STAGE_PROJECTS)
        assert p["stade"]["projets"] == p["stade"]["idee"] + p["stade"]["essai"] + p["stade"]["terrain"]
        assert p["elan"] is None or p["elan"] > 0
        assert p["portee"] is None or 0 <= p["portee"] <= 1


def test_momentum_is_the_ratio_of_shares_not_of_counts(doc):
    t = materials(doc)
    p = next(x for x in t["points"] if x["id"] == "rammed-earth")
    expected = (p["travail"] / t["etudes"]["travail"]) / (p["avant"] / t["etudes"]["avant"])
    assert p["elan"] == round(expected / t["etudes"]["repere"], 2)
    assert p["travail"] / p["avant"] != p["elan"]  # all science grows: the raw ratio would be higher


def test_every_rule_says_how_many_words_it_removed(doc):
    rules = materials(doc)["regles"]
    assert [r["id"] for r in rules] == [r for r, _ in ar.RULES]
    assert all(r["texte"] and r["ecartes"] >= 0 and len(r["exemples"]) <= 6 for r in rules)
    assert rules[0]["ecartes"] > rules[1]["ecartes"]  # most words are simply not studied enough
    assert next(r for r in rules if r["id"] == "article-francais")["ecartes"] > 0  # a word without a French article is counted, not hidden


@pytest.mark.parametrize("change, check", [
    (lambda d: materials(d)["points"].pop(), "points"),
    (lambda d: materials(d)["points"].__setitem__(0, dict(materials(d)["points"][1])), "points"),
    (lambda d: materials(d)["points"][0].__setitem__("famille", "f99"), "familles"),
    (lambda d: materials(d)["familles"][0]["points"].pop(), "familles"),
    (lambda d: materials(d)["liens"].append({"a": "zzz", "b": "zzzz", "ensemble": 50, "rapport": 9.0}), "liens"),
    (lambda d: materials(d)["liens"][0].__setitem__("ensemble", 3), "liens"),
    (lambda d: materials(d)["points"][0].__setitem__("travail", 5), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("travailPlancher", 5), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("elan", None), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("portee", 1.5), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("aMesurer", False), "mesures"),
    (lambda d: materials(d)["points"][0]["mesuresManquantes"].append("travail"), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("age", 1066), "mesures"),
    (lambda d: materials(d).__setitem__("prochainAppel", None), "mesures"),
    (lambda d: next(p for p in materials(d)["points"] if p["stade"]["projets"] < 5)["stade"].__setitem__("valeur", "terrain"), "stade"),
    (lambda d: materials(d)["points"][0]["stade"].__setitem__("projets", 99), "stade"),
    (lambda d: materials(d)["points"][0].__setitem__("nom", "Autre nom (précision)"), "noms"),
    (lambda d: materials(d)["points"][0]["wikipedia"].__setitem__("licence", "CC0"), "noms"),
    (lambda d: materials(d)["points"][0]["explication"].__setitem__("texte", "Une chose (avec une parenthèse)"), "fiches"),
    (lambda d: materials(d)["points"][0]["explication"].__setitem__("texte", "mot " * 80), "fiches"),
    (lambda d: materials(d)["points"][0].__setitem__("domaines", ["autre"]), "fiches"),
    (lambda d: materials(d)["points"][0].__setitem__("annees", {"de": 2010, "valeurs": [1, 2]}), "fiches"),
    (lambda d: materials(d).__setitem__("calculeLe", None), "remplissage"),
    (lambda d: materials(d)["points"][0]["explication"].__setitem__("licence", ""), "fiches"),
    (lambda d: next(p for p in materials(d)["points"] if p["image"])["image"].__setitem__("page", "file.jpg"), "fiches"),
    (lambda d: materials(d)["points"][0].__setitem__("nom", "Un signe de corruption"), "vocabulaire"),
    (lambda d: materials(d)["regles"].pop(), "regles"),
    (lambda d: d["themes"].pop(), "themes"),
    (lambda d: d["themes"].reverse(), "themes"),
    (lambda d: d["themes"][0].__setitem__("absent", None), "remplissage"),
    (lambda d: d["themes"][0]["points"].append(materials(d)["points"][0]), "remplissage"),
    (lambda d: d["fenetres"]["travail"].__setitem__("a", 2026), "fenetres"),
    (lambda d: d["couverture"].__setitem__("points", 1), "couverture"),
    (lambda d: d["couverture"].__setitem__("aMesurer", 0), "couverture"),
    (lambda d: d["sources"].pop(), "sources"),
    (lambda d: d["sources"][0].__setitem__("licence", ""), "sources"),
])
def test_each_check_fails_when_it_should(doc, change, check):
    change(doc)
    assert check in failed(doc)


def test_a_broken_contract_is_refused(doc):
    del doc["themes"]
    assert failed(doc) == {"contrat"}
    assert [n for n, ok, _ in ar.verify(b"{", TODAY) if not ok] == ["arbre:contrat"]


def test_the_too_big_file_is_refused(body, monkeypatch):
    monkeypatch.setattr(ar, "MAX_BYTES", 1000)
    assert "arbre:taille" in {n for n, ok, _ in ar.verify(body, TODAY) if not ok}


def test_the_window_moves_with_the_year(doc):
    assert ar.windows(dt.date(2027, 3, 1)) == ((2024, 2026), (2019, 2021))
    assert "fenetres" in failed(doc, dt.date(2027, 3, 1))  # the page of 2026 is not the page of 2027


# ─── The pure rules, on hand-made inputs ───────────────────────────────────────

def test_names_are_compared_without_plural_hyphen_or_accent():
    assert ar.norm("Compressed-Earth Blocks") == "compressed earth blocks"
    assert ar.squash("compressed earth blocks") == ar.squash("compressed-earth-block")
    assert ar.norm("fibre de chanvre") == "fiber de chanvre"  # one spelling of fibre/fiber
    assert ar.singular("composites") == "composite" and ar.singular("glass") == "glass"
    assert ar.singular("batteries") == "battery"


def test_spread_is_the_effective_number_of_topics():
    assert ar.spread({"a": 10}) == pytest.approx(1.0)
    assert ar.spread({"a": 5, "b": 5, "c": 5, "d": 5}) == pytest.approx(4.0)
    assert ar.spread({"a": 100, "b": 1}) < 1.1  # a word almost in one topic is not general


def test_stage_comes_from_the_funding_scheme_and_coordination_is_apart():
    assert [ar.stage_of(s) for s in ("HORIZON-ERC", "HORIZON-TMA-MSCA-PF-EF", "HORIZON-TMA-MSCA-Cofund-P")] == ["idee"] * 3
    assert [ar.stage_of(s) for s in ("HORIZON-RIA", "HORIZON-JU-RIA", "HORIZON-ERC-POC", "HORIZON-EIC")] == ["essai"] * 4
    assert [ar.stage_of(s) for s in ("HORIZON-IA", "HORIZON-JU-IA", "HORIZON-EIC-ACC", "HORIZON-EIC-ACC-BF", "HORIZON-PCP")] == ["terrain"] * 5
    assert [ar.stage_of(s) for s in ("HORIZON-CSA", "HORIZON-JU-CSA", "HORIZON-COFUND", "HORIZON-EIT-KIC")] == [None] * 4


def _project(scheme, title, objective="", euros=1000.0):
    return [scheme, euros, " " + ar.norm(title) + " ", " " + ar.norm(objective) + " "]


def test_a_stage_needs_five_staged_projects_and_is_the_median():
    rows = [_project("HORIZON-RIA", f"Hempcrete walls {i}") for i in range(4)]
    got = ar.cordis_for(["hempcrete"], rows)
    assert got["projets"] == 4 and got["stade"] is None  # four: never guessed
    rows += [_project("HORIZON-ERC", "Hempcrete science"), _project("HORIZON-IA", "A hempcrete plant")]
    got = ar.cordis_for(["hempcrete"], rows)
    assert (got["idee"], got["essai"], got["terrain"], got["stade"]) == (1, 4, 1, "essai") and got["euros"] == 6000
    assert ar.cordis_for(["hempcrete"], [*rows, _project("HORIZON-CSA", "Hempcrete network")])["csa"] == 1  # counted apart, not staged


def test_a_one_word_name_must_be_in_the_title_or_said_often():
    everyday = _project("HORIZON-ERC", "A theory of choice", "We give concrete examples. A concrete result.")
    title = _project("HORIZON-RIA", "Concrete for the city", "Short.")
    said = _project("HORIZON-RIA", "Buildings", "Concrete mix, the concrete cover and concrete strength.")
    one = _project("HORIZON-RIA", "Walls", "A concrete wall.")
    got = ar.cordis_for(["concrete"], [one, title, said, everyday])
    assert got["projets"] == 2  # the title, and the one that says it three times; not the single or the double mention
    assert ar.cordis_for(["rammed earth"], [_project("HORIZON-RIA", "Walls", "A rammed earth wall.")])["projets"] == 1  # two words: once is enough


def test_a_plural_counts_and_a_part_of_a_word_does_not():
    rows = [_project("HORIZON-RIA", "Bioplastics for packaging"), _project("HORIZON-RIA", "Bioplasticsmith")]
    assert ar.cordis_for(["bioplastic"], rows)["projets"] == 1


def _word(i, name, work, qid=None, topics=None, all_=10000):
    return ar.Word(i, name, work, topics or {"T1": work}, works_all=all_, qid=qid)


def test_same_wikidata_item_or_same_squashed_name_is_one_group():
    words = [_word("hempcrete", "hempcrete", 108, "Q1"), _word("hemp-concrete", "hemp concrete", 60, "Q1"),
             _word("ceb", "compressed earth blocks", 236), _word("ceb2", "compressed-earth-block", 90), _word("pla", "polylactic acid", 900, "Q2")]
    groups = ar.merge_same(words, ar.Wikidata({}))
    assert sorted(sorted(w.id for w in g) for g in groups) == [["ceb", "ceb2"], ["hemp-concrete", "hempcrete"], ["pla"]]
    assert next(g for g in groups if len(g) == 2 and g[0].id.startswith("ceb"))[0].id == "ceb"  # the most studied leads


def test_a_direct_subclass_with_most_studies_in_common_is_another_name_and_a_pair_not_counted_stays_two():
    wd = ar.Wikidata({"Q1": {"en": "hemp", "fr": None, "up": ["Q9"]}, "Q2": {"en": "hemp fiber", "fr": None, "up": ["Q1"]}, "Q3": {"en": "jute", "fr": None, "up": ["Q9"]}})
    a, b, c = _word("a", "hemp", 300, "Q1"), _word("b", "hemp fiber", 100, "Q2"), _word("c", "jute", 90, "Q3")
    counts = {"a": 300, "b": 100, "c": 90}
    co = {"a": {"b": 60, "c": 80}, "b": {"a": 60}, "c": {"a": 80}}
    groups = ar.merge_sub([[a], [b], [c]], wd, co, counts)  # 60 / 100 > 0.5 and b is a direct subclass of a; c is no relative of a
    assert sorted(sorted(w.id for w in g) for g in groups) == [["a", "b"], ["c"]]
    assert next(g for g in groups if len(g) == 2)[0].id == "a"
    co["a"]["b"] = co["b"]["a"] = 40  # 40 / 100 is not more than a half
    assert len(ar.merge_sub([[a], [b], [c]], wd, co, counts)) == 3
    assert len(ar.merge_sub([[a], [b], [c]], wd, {}, {})) == 3  # nothing counted: it cannot be judged, so it stays two


def test_a_family_is_the_nearest_reviewed_class_and_none_means_no_point():
    theme = mat_theme()
    wd = ar.Wikidata({"Q10": {"en": "x", "fr": None, "up": ["Q287"]}, "Q11": {"en": "y", "fr": None, "up": ["Q10"]}, "Q12": {"en": "z", "fr": None, "up": ["Q22657", "Q181790"]},
                      "Q13": {"en": "w", "fr": None, "up": ["Q5"]}, "Q287": {"en": "wood", "fr": "bois", "up": []}, "Q22657": {"en": "concrete", "fr": None, "up": ["Q181790"]},
                      "Q181790": {"en": "composite", "fr": None, "up": []}, "Q5": {"en": "human", "fr": None, "up": []}})
    assert ar.family_of("Q10", theme, wd) == ("bois", "Bois et dérivés") and ar.family_of("Q11", theme, wd)[0] == "bois"
    assert ar.family_of("Q12", theme, wd)[0] == "beton"  # both at one step: the order of the reviewed list decides
    assert ar.family_of("Q13", theme, wd) is None


def test_a_title_loses_its_disambiguation_and_nothing_else():
    assert ar.clean_title("Pisé (construction)") == "Pisé" and ar.clean_title("Poly(méthacrylate de méthyle)") == "Poly(méthacrylate de méthyle)"
    assert ar.clean_title("Béton de ciment") == "Béton de ciment"
    assert ar.wiki_url("Bois lamellé croisé") == "https://fr.wikipedia.org/wiki/Bois_lamell%C3%A9_crois%C3%A9"


def test_an_explanation_is_plain_short_and_cut_at_a_word():
    assert ar.short_text("Le chanvre (Cannabis sativa, [1] prononcé /ʃɑ̃vʁ/) est une plante (annuelle) très cultivée .") == "Le chanvre est une plante très cultivée."
    long = ("mot " * 100).strip()
    out = ar.short_text(long)
    assert len(out) <= ar.EXPLAIN_MAX + 1 and out.endswith("mot…") and ar.short_text("  ") is None and ar.short_text(None) is None


def test_a_formula_that_lost_its_brackets_leaves_no_trace_in_an_explanation():
    assert ar.short_text("Le polypropylène est un polymère de formule chimique (C3H6)n, très utilisé.") == "Le polypropylène est un polymère de formule chimique, très utilisé."
    assert ar.short_text("L'alcool polyvinylique ou poly —n — est un polymère.") == "L'alcool polyvinylique ou poly est un polymère."
    assert ar.short_text("Un polymère issu de l'acétate de polyvinyle –n–.") == "Un polymère issu de l'acétate de polyvinyle."
    assert ar.short_text("Le poly(alcool vinylique) (PVAL) — (CH2CHOH)n — est un polymère issu de l'acétate de polyvinyle –(CH2CHOAc)n–.") == "Le poly alcool vinylique est un polymère issu de l'acétate de polyvinyle."
    assert ar.short_text("Le polypropylène, de formule (-CH2-CH(CH3)-)n, est un polymère.") == "Le polypropylène, de formule, est un polymère."
    assert ar.short_text("Le bois (matériau) naturel — très ancien — est durable.") == "Le bois naturel — très ancien — est durable."  # a real aside is kept


def test_on_a_two_domain_day_the_first_is_published_even_when_the_second_has_no_budget(replay):
    oa, wd, projects, themes = _world()
    other = dataclasses.replace(next(t for t in themes if t.slug == "energie"), subfields=(), topics=(("T1", "a"),), dropped=())
    themes = [other if t.slug == "energie" else t for t in themes]
    real = ar.build_theme

    def build(theme, *a, **k):
        if theme.slug == "energie":
            raise ar.Budget("budget gone")
        return real(theme, *a, **k)

    notes: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "build_theme", build)
        mp.setattr(ar, "PER_FAMILY", 10)
        body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only={"materiaux-et-chimie", "energie"}, notes=notes))
        assert materials(body)["rempli"] is True and len(materials(body)["points"]) == N_WORDS  # the first is there
        assert next(t for t in body["themes"] if t["slug"] == "energie")["rempli"] is False and notes[0].startswith("energie : pas calculé")
        mp.setattr(ar, "build_theme", lambda *a, **k: (_ for _ in ()).throw(ar.Budget("budget gone")))
        with pytest.raises(ar.Budget):  # nothing computed at all: the run fails
            ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only={"energie"})


def test_the_age_is_the_first_year_at_a_tenth_of_the_present_volume():
    by_year = {2005: 1, 2010: 4, 2015: 30, 2018: 60, 2023: 100, 2024: 100, 2025: 100, 2026: 40}
    assert ar.age_of(by_year, 2025, 300) == 2015  # a tenth of 100 a year is 10: 2010 has 4, 2015 has 30
    assert ar.age_of({2025: 0}, 2025, 0) is None and ar.age_of({}, 2025, None) is None


def test_the_themes_file_is_the_only_human_choice_and_names_eight_themes():
    themes = ar.load_themes()
    assert [t.slug for t in themes] == [s for s, _ in inn.DOMAINS]
    assert all(t.filled and t.question and len(t.families) >= 5 for t in themes)  # the eight domains are chosen, each with its reviewed families
    for t in themes:
        assert not {c for c, _ in t.classes} & set(t.banned)
        assert not {c for _, _, cs in t.families for c in cs} & set(t.banned), t.slug  # a family never names a banned class
        assert all(cs for _, _, cs in t.families), t.slug
        assert all(1 <= len(n.split()) <= 4 for _, n, _ in t.families) and len({f for f, _, _ in t.families}) == len(t.families)
    sante = next(t for t in themes if t.slug == "sante-et-vivant")
    assert "Q12136" in sante.banned  # a disease is never an innovation
    t = mat_theme()
    assert {i for i, _ in t.subfields} == {2215, 2507, 2503, 1107} and dict(t.classes)["Q1408288"] == 1 and dict(t.classes)["Q79529"] == ar.MAX_DEPTH
    assert len(t.families) >= 9 and {fid for fid, _, _ in t.families} >= {"bois", "terre", "beton", "fibres", "bio", "petrole", "composite", "procede", "dechet"}
    assert not {c for c, _ in t.classes} & set(t.banned)


def test_the_published_rules_are_the_rules_of_the_code():
    text = " ".join(t for _, t in ar.RULES)
    for number in (ar.MIN_WORK, ar.PER_FAMILY, ar.MAX_POINTS, int(ar.SUB_OVERLAP * 100), int(ar.WORLD_SHARE * 100), ar.ALONE_LINKS, ar.TOP_STUDIED, int(ar.SPREAD_SHARE * 100)):
        assert str(number) in text
    assert f"{ar.MAX_SPREAD:g}" in text


def test_every_source_is_declared_with_a_licence_a_cadence_and_an_address():
    sources = load_sources()
    used = {i for i in sources if i.startswith("arbre-")}
    assert used == {"arbre-openalex", "arbre-wikidata", "arbre-wikipedia", "arbre-commons", "arbre-cordis"}
    for i in used:
        s = sources[i]
        assert s.licence and s.cadence and s.url.startswith("https://") and s.limits and s.fetch["kind"] == "arbre"


def test_the_workflow_runs_weekly_and_publishes_only_its_own_group():
    text = (ROOT / ".github" / "workflows" / "arbre.yml").read_text()
    assert "cron:" in text and "sillage arbre" in text and "--only arbre" in text and "pull_request" in text
    assert "arbre" in publish.GROUPS and publish.OWN_PAGES["arbre"] is ar


# ─── A replay on a small synthetic world (no network) ──────────────────────────

N_WORDS = 30  # three groups of ten words; words of one group are studied together and share a family


def _count(i: int, years: str, extra: str) -> int:
    base = 300 - 4 * i
    if years == "2018-2020":
        base = round(base * 0.8)
    return round(base * (0.05 if "FR" in extra else 0.1 if "top_10" in extra else 1))


def _joint(i: int, j: int) -> int:
    return 60 if i // 10 == j // 10 else 1


class FakeOpenAlex(ar.OpenAlex):
    """Answers the calls of the pipeline from a tiny model, the way the API does (counts, groups by keyword or year, topics, keywords)."""

    def __init__(self):
        super().__init__({}, None)
        self.client = object()  # a run that may ask; `ask` below never uses it

    def ask(self, path, **p):
        flt = p.get("filter", "")
        if path == "topics":
            ids = re.search(r"id:([\w|]+)", flt)[1].split("|")
            return {"count": len(ids), "results": [{"id": f"https://openalex.org/{t}", "display_name": f"Topic {t}"} for t in ids]}
        if path == "keywords":
            ids = re.search(r"id:([\w|]+)", flt)[1].split("|")
            return {"count": len(ids), "results": [{"id": f"https://openalex.org/{k}", "works_count": 3000,
                                                    "ids": {"wikidata": f"https://www.wikidata.org/wiki/Q{1000 + int(k[1:])}"}} for k in ids]}
        word = re.search(r"keywords\.id:([\w|]+)", flt)
        if p.get("group_by") == "publication_year":  # a word that appeared in 2012 and grew
            i = int(word[1][1:])
            return {"count": 1, "groups": [[str(y), str(y), (y - 2010) * (10 - i // 10) if y <= 2025 else 3] for y in range(2011, 2027)]}
        years = re.search(r"publication_year:([\d-]+)", flt)[1]
        extra = ",".join(x for x in flt.split(",") if x.startswith(("authorships", "citation")))
        topic = re.search(r"primary_topic\.id:(T\d)(?:,|$)", flt)
        if "group_by" not in p:
            if word:
                return {"count": _count(int(word[1][1:]), years, extra)}
            return {"count": round({"2023-2025": 20000, "2018-2020": 18000}[years] * (0.025 if "FR" in extra else 0.09 if "citation" in extra else 1))}
        if topic and not word:  # the words of one topic
            g = int(topic[1][1:]) - 1
            return {"count": 1000, "groups": [[f"w{i:02d}", f"thing {i:02d}", _count(i, years, "")] for i in range(g * 10, g * 10 + 10)]}
        ids = word[1].split("|")
        if len(ids) > 1:  # a batch: the counts of its words
            return {"count": 1, "groups": [[k, f"thing {k[1:]}", _count(int(k[1:]), years, extra)] for k in ids]}
        i = int(ids[0][1:])  # one word: the words studied with it
        return {"count": _count(i, years, extra), "groups": [[f"w{j:02d}", f"thing {j:02d}", _joint(i, j)] for j in range(N_WORDS)]}


def _world():
    oa = FakeOpenAlex()
    family_class = ["Q287", "Q22657", "Q413458"]  # wood, concrete, bioplastic: one family for each group of ten words
    items = {"Q79529": {"en": "chemical substance", "fr": None, "up": []}, **{c: {"en": c, "fr": None, "up": []} for c in family_class}}
    for i in range(N_WORDS):
        items[f"Q{1000 + i}"] = {"en": f"thing {i:02d}", "fr": None, "up": ["Q79529", family_class[i // 10]]}
        items[f"card:Q{1000 + i}"] = {"titre": f"Chose {i:02d}" + (" (matière)" if i == 7 else ""), "description": "une chose étudiée dans le thème des matériaux" if i % 2 else "trop court",
                                       "image": "Une image.jpg" if i == 3 else None}
        if i % 2 == 0:
            items[f"wp:Chose {i:02d}"] = f"La chose {i:02d} est un exemple."
    items["cm:Une image.jpg"] = {"auteur": "Une personne", "licence": "CC BY-SA 4.0", "page": "https://commons.wikimedia.org/wiki/File:Une_image.jpg"}
    wd = ar.Wikidata(items)
    projects = [_project("HORIZON-RIA", f"Study of thing 03 number {n}") for n in range(6)] + [_project("HORIZON-CSA", "Network on thing 03")]
    theme = mat_theme()
    theme = dataclasses.replace(theme, subfields=(), topics=(("T1", "a"), ("T2", "b"), ("T3", "c")), dropped=())
    return oa, wd, projects, [theme if t.slug == "materiaux-et-chimie" else t for t in ar.load_themes()]


@pytest.fixture(scope="module")
def replay():
    oa, wd, projects, themes = _world()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "PER_FAMILY", 10)  # the real cap is 8: ten words a family keep the 30 words of the world
        body = ar.derive(oa, wd, projects, {"arbre-openalex": "2026-12-28", "arbre-wikidata": "2026-12-28", "arbre-cordis": "2026-12-04"},
                         TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY)
    return body, json.loads(body)


def test_the_replay_passes_every_check(replay):
    assert {n for n, ok, _ in ar.verify(replay[0], TODAY) if not ok} == set()


def test_the_replay_keeps_all_the_things_and_forms_three_families_from_wikidata_classes(replay):
    t = materials(replay[1])
    assert len(t["points"]) == N_WORDS and t["mots"] == {"candidats": 30, "choses": 30, "points": 30}
    assert {f["id"]: len(f["points"]) for f in t["familles"]} == {"bois": 10, "beton": 10, "bio": 10}
    for f in t["familles"]:
        assert len({int(i[1:]) // 10 for i in f["points"]}) == 1
    assert all(int(lk["a"][1:]) // 10 == int(lk["b"][1:]) // 10 for lk in t["liens"])  # nothing links two groups
    assert t["prochainAppel"] is None and not any(p["aMesurer"] for p in t["points"])  # everything was asked, the ages included


def test_the_replay_measures_are_the_sources_and_the_ratio_of_shares(replay):
    p = {x["id"]: x for x in materials(replay[1])["points"]}["w03"]
    assert (p["travailPlancher"], p["travail"], p["avant"]) == (288, 288, 230)
    expected = (288 / 20000) / (230 / 18000)
    assert p["elan"] == round(expected / materials(replay[1])["etudes"]["repere"], 2) and p["portee"] == round(29 / 288, 3) and p["france"] == {"etudes": 14, "part": 0.049}
    assert p["nom"] == "Chose 03" and p["nomVerifie"] is True and p["nomAnglais"] == "thing 03"
    assert p["age"] == 2012  # the present volume is 140 a year: a tenth is 14, 2011 has 10 and 2012 has 20


def test_the_replay_explains_names_and_pictures_from_the_cards(replay):
    pts = {x["id"]: x for x in materials(replay[1])["points"]}
    assert pts["w03"]["explication"] == {"texte": "une chose étudiée dans le thème des matériaux", "source": "Wikidata", "url": "https://www.wikidata.org/wiki/Q1003", "licence": "CC0"}
    assert pts["w04"]["explication"]["source"] == "Wikipédia" and pts["w04"]["explication"]["licence"] == ar.WIKIPEDIA_LICENCE
    assert pts["w04"]["explication"]["texte"] == "La chose 04 est un exemple." and pts["w04"]["explication"]["url"].endswith("/Chose_04")
    assert pts["w03"]["image"] == {"fichier": "Une image.jpg", "auteur": "Une personne", "licence": "CC BY-SA 4.0", "page": "https://commons.wikimedia.org/wiki/File:Une_image.jpg"}
    assert pts["w07"]["nom"] == "Chose 07" and pts["w07"]["wikipedia"]["titre"] == "Chose 07 (matière)"  # the parenthesis goes from the name, not from the address
    assert pts["w05"]["image"] is None


def test_the_replay_gives_the_yearly_curve_and_the_domains_of_each_point(replay):
    p = {x["id"]: x for x in materials(replay[1])["points"]}["w03"]
    assert p["annees"]["de"] == ar.SERIES_FROM and len(p["annees"]["valeurs"]) == 2025 - 2010 + 1
    assert p["annees"]["valeurs"][:3] == [0, 10, 20] and p["annees"]["valeurs"][-1] == 150
    assert p["domaines"] == ["materiaux-et-chimie"] and materials(replay[1])["calculeLe"] == "2026-12-28"
    assert {t["slug"] for t in replay[1]["themes"] if t["rempli"]} == ONLY


def test_a_thing_in_two_domains_lists_both_and_a_theme_not_asked_stays_as_published(replay):
    oa, wd, projects, themes = _world()
    before = json.loads(replay[0])["themes"]
    other = next(t for t in themes if t.slug == "energie")
    other = dataclasses.replace(other, subfields=(), topics=(("T1", "a"), ("T2", "b"), ("T3", "c")), dropped=(), classes=mat_theme().classes, families=mat_theme().families)
    themes = [other if t.slug == "energie" else t for t in themes]
    kept = {t["slug"]: t for t in before}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "PER_FAMILY", 10)
        body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only={"energie"}, previous=kept))
    mat = {p["id"]: p for p in materials(body)["points"]}
    assert mat["w03"]["domaines"] == ["materiaux-et-chimie", "energie"]  # same Wikidata item Q1003, same thing
    assert next(t for t in body["themes"] if t["slug"] == "energie")["rempli"] is True
    assert {p["id"] for p in materials(body)["points"]} == set(mat) == {p["id"] for p in kept["materiaux-et-chimie"]["points"]}


def test_a_run_that_computed_nothing_fails_and_never_looks_fresh(replay):
    """The published page stays because nothing is written: the same themes under a new date would hide the failure."""
    _, wd, projects, themes = _world()
    kept = {t["slug"]: t for t in json.loads(replay[0])["themes"]}

    def broke():
        gone = ar.OpenAlex({}, object())
        gone.cost = ar.BUDGET_USD + 1  # the budget is gone: the first call stops the theme
        return gone

    notes: list[str] = []
    with pytest.raises(ar.Budget):
        ar.derive(broke(), wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only=ONLY, previous=kept, notes=notes)
    assert len(notes) == 1 and notes[0].startswith("materiaux-et-chimie : gardé tel que publié")
    with pytest.raises(ar.Budget):  # nothing published to fall back on either
        ar.derive(broke(), wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only=ONLY)


def test_a_poorer_run_does_not_replace_the_published_theme(replay):
    oa, wd, projects, themes = _world()
    kept = {t["slug"]: t for t in json.loads(replay[0])["themes"]}
    kept["materiaux-et-chimie"] = json.loads(json.dumps(kept["materiaux-et-chimie"]))
    kept["materiaux-et-chimie"]["points"] = kept["materiaux-et-chimie"]["points"] * 4  # published: many more points than the run finds
    notes: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "PER_FAMILY", 10)
        body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only=ONLY, previous=kept, notes=notes))
    assert len(materials(body)["points"]) == 4 * N_WORDS and "passage appauvri" in notes[0]


def test_the_replay_stage_counts_the_projects_and_leaves_coordination_apart(replay):
    p = {x["id"]: x for x in materials(replay[1])["points"]}["w03"]
    assert p["stade"] == {"valeur": "essai", "idee": 0, "essai": 6, "terrain": 0, "projets": 6, "ecartes": 1}
    assert p["argent"] == {"euros": 7000, "projets": 7}
    assert {x["id"]: x for x in materials(replay[1])["points"]}["w04"]["stade"]["valeur"] is None


def test_a_word_with_no_french_article_or_no_family_or_no_class_is_removed_and_counted():
    oa, wd, projects, themes = _world()
    wd.calls["Q1005"]["up"] = []  # no class: not a thing
    wd.calls["Q1006"]["up"] = ["Q8386"]  # a medicine
    wd.calls["Q8386"] = {"en": "medication", "fr": "médicament", "up": ["Q79529"]}
    wd.calls["card:Q1007"]["titre"] = None  # a thing nobody wrote an article about in French
    wd.calls["Q1008"]["up"] = ["Q79529"]  # a thing in no family
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "PER_FAMILY", 10)
        body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY))
    t = materials(body)
    ids = {p["id"] for p in t["points"]}
    assert not ids & {"w05", "w06", "w07", "w08"} and len(ids) == N_WORDS - 4
    by_rule = {r["id"]: r["ecartes"] for r in t["regles"]}
    assert (by_rule["est-une-chose"], by_rule["article-francais"], by_rule["famille"]) == (2, 1, 1)


def test_each_family_keeps_only_its_most_studied_points():
    oa, wd, projects, themes = _world()
    body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY))  # the real cap of 8 a family: 24 points
    t = materials(body)
    assert {f["id"]: len(f["points"]) for f in t["familles"]} == {"bois": 8, "beton": 8, "bio": 8}
    assert next(r for r in t["regles"] if r["id"] == "plafond")["ecartes"] == 6 and "w00" in {p["id"] for p in t["points"]} and "w09" not in {p["id"] for p in t["points"]}
    assert "points" in {n.split(":", 1)[1] for n, ok, _ in ar.verify(json.dumps(body).encode(), TODAY) if not ok}  # 24 is under the 30 the page needs


def test_an_offline_run_leaves_what_it_cannot_count_empty_and_says_so():
    _, wd, projects, themes = _world()
    with pytest.raises(KeyError, match="absente"):  # an empty snapshot and no right to ask: the topics are missing, refused, never guessed
        ar.derive(ar.OpenAlex({}, None), wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY)


def test_a_budget_that_is_reached_stops_the_run():
    oa = ar.OpenAlex({}, object())
    oa.cost = ar.BUDGET_USD + 0.001
    with pytest.raises(ar.Budget):
        oa.ask("works", filter="x")


def test_an_unrecorded_answer_is_refused_offline():
    with pytest.raises(KeyError) as err:  # str(KeyError) quotes and escapes the message: the message itself is args[0]
        ar.OpenAlex({}, None).ask("works", filter="x")
    assert "absente de l'instantané" in err.value.args[0]
    with pytest.raises(KeyError, match="absente"):
        ar.Wikidata({}, None).need(["Q1"])


def test_a_word_asked_in_a_batch_is_kept_by_itself():
    tf = "primary_topic.id:T1|T2"
    key = json.dumps(["works", {"filter": f"{tf},keywords.id:a|b,publication_year:2023-2025,authorships.countries:FR", "group_by": "keywords.id", "per_page": 200}],
                     sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    oa = ar.OpenAlex({key: {"count": 9, "groups": [["a", "A", 7], ["c", "C", 5]]}})
    assert oa.calls[ar.word_key(tf, "2023-2025", "authorships.countries:FR", "a")] == 7
    assert ar.word_key(tf, "2023-2025", "authorships.countries:FR", "c") not in oa.calls  # not asked in this batch


def test_a_snapshot_is_saved_and_read_back_as_it_was(tmp_path):
    oa, wd, projects, _ = _world()
    oa.calls["k"] = {"count": 1}
    folder = ar.save(oa, wd, projects, {"arbre-cordis": "2026-12-04"}, "2026-12-28", tmp_path)
    a, w, p, stamps, _ = ar.load(folder)
    assert a == {"k": {"count": 1}} and w == wd.calls and p == projects and stamps == {"arbre-cordis": "2026-12-04"}
    assert ar.newest(tmp_path) == folder
    ar.save(oa, wd, projects, {}, "2026-12-29", tmp_path, complete=False)
    with pytest.raises(RuntimeError, match="incomplet"):
        ar.load(tmp_path / "2026-12-29")
    assert ar.load(tmp_path / "2026-12-29", partial_ok=True)[3] == {}


def test_a_spent_day_stops_at_once_and_the_key_never_enters_an_address(monkeypatch):
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(429, headers={"retry-after": "70561"})

    monkeypatch.setattr(ar.time, "sleep", lambda s: pytest.fail(f"waited {s} s for a budget that refills tomorrow"))
    with httpx.Client(transport=httpx.MockTransport(answer)) as c:
        oa = ar.OpenAlex(None, c, key="cle-de-test")
        with pytest.raises(ar.Budget, match="19.6 h"):
            oa.ask("works", filter="x:1", per_page=1)
    assert len(seen) == 1 and "cle-de-test" not in str(seen[0].url) and seen[0].headers["authorization"] == "Bearer cle-de-test"
    assert "cle-de-test" not in json.dumps(oa.calls)


def test_a_short_wait_is_still_waited_and_asked_again(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(ar.time, "sleep", waits.append)
    answers = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, json={"meta": {"count": 3, "cost_usd": 0.0001}, "results": []})])
    with httpx.Client(transport=httpx.MockTransport(lambda request: next(answers))) as c:
        assert ar.OpenAlex(None, c).ask("works", filter="x:1", per_page=1)["count"] == 3
    assert waits[0] == 7.0


def test_no_filter_names_more_values_than_openalex_accepts():
    many = {f"T{i}": "x" for i in range(ar.MAX_OR + 1)}
    for t in ar.load_themes():
        whole = not t.topics and not t.dropped
        if whole:  # a domain made of whole sub-fields is asked by its sub-fields, however many topics they hold
            assert ar.theme_filter(t, many) == "primary_topic.subfield.id:" + "|".join(str(i) for i, _ in sorted(t.subfields))
        else:
            assert ar.theme_filter(t, {"T2": "b", "T1": "a"}) == "primary_topic.id:T1|T2"
            with pytest.raises(ValueError, match="OpenAlex en accepte"):
                ar.theme_filter(t, many)
    hit = ar.BATCH_FILTER.match("primary_topic.subfield.id:1702|1707,keywords.id:a|b,publication_year:2023-2025")
    assert hit and hit["tf"] == "primary_topic.subfield.id:1702|1707" and hit["ids"] == "a|b"


def test_a_key_opens_a_larger_budget_and_still_has_a_ceiling():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"meta": {"count": 1, "cost_usd": 0.0001}, "results": []}))) as c:
        keyed, bare = ar.OpenAlex(None, c, key="cle-de-test"), ar.OpenAlex(None, c)
        keyed.cost = bare.cost = ar.BUDGET_USD + 0.01
        assert keyed.ask("works", filter="x:1", per_page=1)["count"] == 1
        with pytest.raises(ar.Budget):
            bare.ask("works", filter="x:1", per_page=1)
        keyed.cost = ar.BUDGET_KEY_USD + 0.01
        with pytest.raises(ar.Budget):
            keyed.ask("works", filter="x:2", per_page=1)


def test_a_word_without_an_item_takes_the_article_of_its_exact_title_only_when_the_item_says_that_name():
    pages = {"Calcium hydroxide": {"wikibase_item": "Q182849"}, "Mudbrick": {"wikibase_item": "Q2090236"}, "Lime": {"wikibase_item": "Q352803", "disambiguation": ""}}
    said = {"Q182849": ("calcium hydroxide", ["slaked lime", "hydrated lime"]), "Q2090236": ("mudbrick", ["mud-brick"])}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "en.wikipedia.org":
            return httpx.Response(200, json={"query": {"redirects": [{"from": "Hydrated lime", "to": "Calcium hydroxide"}, {"from": "Clay brick", "to": "Mudbrick"}],
                                                       "pages": {str(n): {"title": t, "pageprops": p} for n, (t, p) in enumerate(pages.items())} | {"-1": {"title": "Wheat straw", "missing": ""}}}})
        assert "Q352803" not in str(request.url)  # a page of homonyms is not even looked up
        return httpx.Response(200, json={"entities": {q: {"labels": {"en": {"value": n}}, "aliases": {"en": [{"value": a} for a in al]}} for q, (n, al) in said.items()}})

    with httpx.Client(transport=httpx.MockTransport(answer)) as c:
        wd = ar.Wikidata(None, c)
        wd.pause = 0
        wd.by_title({"hydrated lime", "clay brick", "lime", "wheat straw"})
    assert {k: v for k, v in wd.calls.items()} == {"en:hydrated lime": "Q182849", "en:clay brick": None, "en:lime": None, "en:wheat straw": None}


def test_world_counts_keep_only_the_words_asked(monkeypatch):
    """Each answer also lists the words studied alongside: read as totals, they gave shares over 100 %."""
    monkeypatch.setattr(ar, "BATCH", 1)
    oa = ar.OpenAlex(None, None)
    monkeypatch.setattr(oa, "groups", lambda flt: {"a": ("a", 900), "b": ("b", 7)} if "id:a," in flt else {"b": ("b", 500), "a": ("a", 7)})
    assert ar.world_counts(["b", "a"], oa, (2023, 2025)) == {"a": 900, "b": 500}


def test_a_thing_studied_elsewhere_leaves_only_when_nothing_ties_it_here(monkeypatch):
    def run(tied: bool):
        oa, wd, projects, themes = _world()
        real = ar.world_counts
        monkeypatch.setattr(ar, "world_counts", lambda ids, o, now: {k: n * (10 if k == "w03" else 1) for k, n in real(ids, o, now).items()})
        monkeypatch.setattr(ar, "ALONE_LINKS", 2 if tied else 999)  # w03 has links in this world: with 999, no number of links is enough
        monkeypatch.setattr(ar, "PER_FAMILY", 10)
        t = materials(json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY)))
        monkeypatch.setattr(ar, "world_counts", real)
        return {p["id"] for p in t["points"]}, {x for lk in t["liens"] for x in (lk["a"], lk["b"])}, next(r for r in t["regles"] if r["id"] == "etudie-ailleurs")

    kept, _, rule = run(tied=True)
    assert "w03" in kept and rule["ecartes"] == 0
    left, linked, rule = run(tied=False)
    assert "w03" not in left and "w03" not in linked and rule["ecartes"] == 1 and rule["exemples"] == ["thing 03"] and len(left) == N_WORDS - 1


def test_a_family_keeps_its_most_studied_and_those_that_move_most(monkeypatch):
    oa, wd, projects, themes = _world()
    real = ar.OpenAlex.groups

    def groups(self, flt):  # w09, the least studied wood, has far fewer studies five years earlier: it moves
        got = real(self, flt)
        return {k: (n, 60 if k == "w09" and "2018-2020" in flt else c) for k, (n, c) in got.items()}

    monkeypatch.setattr(ar.OpenAlex, "groups", groups)
    t = materials(json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes, only=ONLY)))
    wood = {p["id"]: p for p in t["points"] if p["famille"] == "bois"}
    assert len(wood) == ar.PER_FAMILY and {"w00", "w01", "w02", "w03", "w09"} <= wood.keys()
    assert wood["w09"]["elan"] > 3 and 0.9 < wood["w00"]["elan"] < 1.1  # the ordinary thing moves like its domain: 1


def test_a_large_domain_accepts_words_spread_over_more_topics():
    assert ar.max_spread(43) == ar.max_spread(3) == ar.MAX_SPREAD and ar.max_spread(164) == pytest.approx(24.6)


def test_an_image_or_an_item_with_nothing_said_about_it_is_an_empty_map_not_a_crash():
    """MediaWiki and Wikidata write an empty map as an empty list (seen on 29 December 2026: one such picture took a whole run down)."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "commons.wikimedia.org":
            return httpx.Response(200, json={"query": {"pages": {"1": {"title": "File:Vide.jpg", "imageinfo": [{"descriptionurl": "https://commons.wikimedia.org/wiki/File:Vide.jpg", "extmetadata": []}]}}}})
        return httpx.Response(200, json={"entities": {"Q1": {"labels": [], "claims": [], "sitelinks": [], "descriptions": [], "aliases": []}}})

    with httpx.Client(transport=httpx.MockTransport(answer)) as c:
        wd = ar.Wikidata(None, c)
        wd.pause = 0
        wd.images({"Vide.jpg"})
        wd.need({"Q1"})
        wd.cards({"Q1"})
    assert wd.calls["cm:Vide.jpg"] == {"auteur": None, "licence": None, "page": "https://commons.wikimedia.org/wiki/File:Vide.jpg"}
    assert wd.calls["Q1"] == {"en": None, "fr": None, "up": []} and wd.calls["card:Q1"] == {"titre": None, "description": None, "image": None}


def test_a_surprise_in_one_domain_keeps_its_published_version_and_the_other_domain_goes_on(replay, monkeypatch, capsys):
    oa, wd, projects, themes = _world()
    kept = {t["slug"]: t for t in json.loads(replay[0])["themes"]}
    real = ar.build_theme

    def build(theme, *a, **k):
        if theme.slug == "energie":
            raise AttributeError("'list' object has no attribute 'get'")
        return real(theme, *a, **k)

    monkeypatch.setattr(ar, "build_theme", build)
    monkeypatch.setattr(ar, "PER_FAMILY", 10)
    notes: list[str] = []
    body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only={"materiaux-et-chimie", "energie"}, previous=kept, notes=notes))
    assert len(materials(body)["points"]) == N_WORDS and len(notes) == 1 and notes[0].startswith("energie : gardé tel que publié (AttributeError")
    assert "Traceback" in capsys.readouterr().err


def test_a_published_theme_of_an_older_contract_is_dropped_and_does_not_refuse_the_whole_file(replay):
    """29 Dec 2026: energie, published before `etudes.repere` existed, was copied as it was and the finished file of every other domain was refused."""
    oa, wd, projects, themes = _world()
    old = json.loads(json.dumps(materials(replay[1])))
    old["slug"] = "energie"
    del old["etudes"]["repere"]
    notes: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ar, "PER_FAMILY", 10)
        body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-29T04:41:00Z", themes, only=ONLY, previous={"energie": old}, notes=notes))
    ar.m.ArbreFile.model_validate(body)
    energy = next(t for t in body["themes"] if t["slug"] == "energie")
    assert energy["rempli"] is False and energy["points"] == [] and energy["absent"]
    assert len(materials(body)["points"]) == N_WORDS
    assert len(notes) == 1 and notes[0].startswith("energie : version publiée écartée") and "etudes.repere" in notes[0]


def test_on_new_year_a_domain_not_redone_yet_is_still_right(replay):
    """1 Jan 2027: the window moved by a year, and every domain computed in December made the whole file refused, every day."""
    oa, wd, projects, themes = _world()
    day = dt.date(2027, 1, 2)
    kept = {t["slug"]: t for t in json.loads(replay[0])["themes"]}
    body = ar.derive(oa, wd, projects, {}, day, "2027-01-02T04:41:00Z", themes, only=set(), previous=kept)
    assert json.loads(body)["fenetres"]["travail"] == {"de": 2024, "a": 2026}
    bad = [r for r in ar.verify(body, day) if r[0] in ("arbre:fiches", "arbre:fenetres", "arbre:contrat") and not r[1]]
    assert bad == []
    short = json.loads(body)
    materials(short)["points"][0]["annees"]["valeurs"].pop()
    assert "arbre:fiches" in {n for n, ok, _ in ar.verify(json.dumps(short, ensure_ascii=False).encode(), day) if not ok}
