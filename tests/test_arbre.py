"""`sillage arbre`: the contract mirror, the pure rules on hand-made inputs, a replay on a small synthetic world, and every check that
stops the run. The real page of 2026-12-28 (tests/fixtures/arbre/arbre.json) is the frozen extract the checks read.

Written on a Mac where tests may not run: the file was never run with pytest. The replay world was tried once in a throwaway script.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re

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
    assert 40 <= len(t["points"]) <= 90
    assert 5 <= len(t["familles"]) <= 12
    assert t["mots"]["points"] == len(t["points"]) and t["mots"]["candidats"] > t["mots"]["choses"] > t["mots"]["points"]
    assert doc["couverture"]["points"] == len(t["points"]) and doc["couverture"]["themesRemplis"] == 1


def test_the_windows_never_hold_the_current_year(doc):
    assert doc["fenetres"] == {"travail": {"de": 2023, "a": 2025}, "avant": {"de": 2018, "a": 2020}}


def test_the_things_the_founder_wants_to_see_are_there(doc):
    ids = {p["id"] for p in materials(doc)["points"]}
    assert {"hempcrete", "rammed-earth", "bioplastics", "polylactic-acid", "cross-laminated-timber", "recycled-aggregate-concrete"} <= ids


def test_a_french_name_is_a_wikidata_label_and_the_others_are_marked(doc):
    pts = materials(doc)["points"]
    assert {p["id"]: p["nom"] for p in pts}["hempcrete"] == "brique de chanvre"
    assert all(p["nom"] == p["nomAnglais"] for p in pts if not p["nomVerifie"])
    assert 0.3 < sum(p["nomVerifie"] for p in pts) / len(pts) < 0.8  # about half: the other half is the English of the source, to read


def test_measures_stay_apart_and_stage_is_never_guessed(doc):
    for p in materials(doc)["points"]:
        assert p["travail"] >= ar.MIN_WORK
        assert (p["stade"]["valeur"] is None) == (p["stade"]["projets"] < ar.MIN_STAGE_PROJECTS)
        assert p["stade"]["projets"] == p["stade"]["idee"] + p["stade"]["essai"] + p["stade"]["terrain"]
        assert p["elan"] is None or p["elan"] > 0
        assert 0 <= p["portee"] <= 1 and p["france"]["etudes"] <= p["travail"]


def test_momentum_is_the_ratio_of_shares_not_of_counts(doc):
    t = materials(doc)
    p = next(x for x in t["points"] if x["id"] == "hempcrete")
    expected = (p["travail"] / t["etudes"]["travail"]) / (p["avant"] / t["etudes"]["avant"])
    assert p["elan"] == round(expected, 2)
    assert p["travail"] / p["avant"] != p["elan"]  # all science grows: the raw ratio would be higher


def test_every_rule_says_how_many_words_it_removed(doc):
    rules = materials(doc)["regles"]
    assert [r["id"] for r in rules] == [r for r, _ in ar.RULES]
    assert all(r["texte"] and r["ecartes"] >= 0 and len(r["exemples"]) <= 6 for r in rules)
    assert rules[0]["ecartes"] > rules[1]["ecartes"]  # most words are simply not studied enough


def test_the_two_ways_of_making_families_are_compared_and_one_is_kept(doc):
    e = materials(doc)["essaiFamilles"]
    assert e["gardee"] == ar.FAMILY_METHOD and set(e) == {"gardee", "liens", "sujets"}
    assert e[e["gardee"]]["partDesLiensDedans"] >= e["sujets" if e["gardee"] == "liens" else "liens"]["partDesLiensDedans"]


@pytest.mark.parametrize("change, check", [
    (lambda d: materials(d)["points"].pop(), "points"),
    (lambda d: materials(d)["points"].__setitem__(0, dict(materials(d)["points"][1])), "points"),
    (lambda d: materials(d)["points"][0].__setitem__("famille", "f99"), "familles"),
    (lambda d: materials(d)["familles"][0]["points"].pop(), "familles"),
    (lambda d: materials(d)["liens"].append({"a": "zzz", "b": "zzzz", "ensemble": 50, "rapport": 9.0}), "liens"),
    (lambda d: materials(d)["liens"][0].__setitem__("ensemble", 3), "liens"),
    (lambda d: materials(d)["points"][0].__setitem__("travail", 5), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("elan", None), "mesures"),
    (lambda d: materials(d)["points"][0].__setitem__("portee", 1.5), "mesures"),
    (lambda d: materials(d)["points"][0]["stade"].__setitem__("valeur", "terrain"), "stade"),
    (lambda d: materials(d)["points"][0]["stade"].__setitem__("projets", 99), "stade"),
    (lambda d: materials(d)["points"][0].__setitem__("nom", "Autre nom"), "noms"),
    (lambda d: materials(d)["points"][0].__setitem__("nom", "Un signe de corruption"), "vocabulaire"),
    (lambda d: materials(d)["regles"].pop(), "regles"),
    (lambda d: d["themes"].pop(), "themes"),
    (lambda d: d["themes"].reverse(), "themes"),
    (lambda d: d["themes"][0].__setitem__("absent", None), "remplissage"),
    (lambda d: d["themes"][0]["points"].append(materials(d)["points"][0]), "remplissage"),
    (lambda d: d["fenetres"]["travail"].__setitem__("a", 2026), "fenetres"),
    (lambda d: d["couverture"].__setitem__("points", 1), "couverture"),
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


def test_two_words_that_name_the_same_studies_are_merged_by_overlap():
    a, b, c = (_word(i, i, n) for i, n in (("a", 100), ("b", 90), ("c", 80)))
    counts = {"a": 100, "b": 90, "c": 80}
    co = {"a": {"b": 80, "c": 5}, "b": {"a": 80}, "c": {"a": 5}}
    groups = ar.merge_groups([[a], [b], [c]], co, counts)  # 80 / (100 + 90 - 80) = 0.73 >= 0.5
    assert sorted(sorted(w.id for w in g) for g in groups) == [["a", "b"], ["c"]]
    assert next(g for g in groups if len(g) == 2)[0].id == "a"
    co["a"]["b"] = co["b"]["a"] = 40  # 40 / 150 = 0.27
    assert len(ar.merge_groups([[a], [b], [c]], co, counts)) == 3


def test_communities_find_the_groups_that_the_links_draw():
    clique = lambda names: {(x, y): 1.0 for i, x in enumerate(names) for y in names[i + 1 :]}  # noqa: E731
    weight = clique(["a1", "a2", "a3", "a4"]) | clique(["b1", "b2", "b3"]) | {("a1", "b1"): 0.1}
    comm = ar.communities(["a1", "a2", "a3", "a4", "b1", "b2", "b3", "z"], weight)
    assert len({comm[x] for x in ("a1", "a2", "a3", "a4")}) == 1 and len({comm[x] for x in ("b1", "b2", "b3")}) == 1
    assert comm["a1"] != comm["b1"] and comm["z"] not in (comm["a1"], comm["b1"])  # no link: alone
    assert ar.modularity(comm, weight) > 0.3
    assert ar.communities(["a", "b"], {}) == {"a": 0, "b": 1}


def test_the_themes_file_is_the_only_human_choice_and_names_eight_themes():
    themes = ar.load_themes()
    assert [t.slug for t in themes] == [s for s, _ in inn.DOMAINS]
    assert [t.slug for t in themes if t.filled] == ["materiaux-et-chimie"]
    t = next(t for t in themes if t.filled)
    assert {i for i, _ in t.subfields} == {2215, 2507, 2503, 1107} and dict(t.classes)["Q1408288"] == 1 and dict(t.classes)["Q79529"] == ar.MAX_DEPTH
    assert not {c for c, _ in t.classes} & set(t.banned)


def test_the_published_rules_are_the_rules_of_the_code():
    text = " ".join(t for _, t in ar.RULES)
    for number in (ar.MIN_WORK, ar.KEEP_STUDIED, ar.KEEP_SPECIFIC, ar.MIN_HEAD_THINGS):
        assert str(number) in text
    assert f"{ar.MAX_SPREAD:g}" in text and f"{ar.MIN_CONCENTRATION * 100:g} %" in text


def test_every_source_is_declared_with_a_licence_a_cadence_and_an_address():
    sources = load_sources()
    used = {i for i in sources if i.startswith("arbre-")}
    assert used == {"arbre-openalex", "arbre-wikidata", "arbre-cordis"}
    for i in used:
        s = sources[i]
        assert s.licence and s.cadence and s.url.startswith("https://") and s.limits and s.fetch["kind"] == "arbre"


def test_the_workflow_runs_weekly_and_publishes_only_its_own_group():
    text = (ROOT / ".github" / "workflows" / "arbre.yml").read_text()
    assert "cron:" in text and "sillage arbre" in text and "--only arbre" in text and "pull_request" in text
    assert "arbre" in publish.GROUPS and publish.OWN_PAGES["arbre"] is ar


# ─── A replay on a small synthetic world (no network) ──────────────────────────

N_WORDS = 30  # three groups of ten words; words of one group are studied together


def _count(i: int, years: str, extra: str) -> int:
    base = 300 - 4 * i
    if years == "2018-2020":
        base = round(base * 0.8)
    return round(base * (0.05 if "FR" in extra else 0.1 if "top_10" in extra else 1))


def _joint(i: int, j: int) -> int:
    return 60 if i // 10 == j // 10 else 1


class FakeOpenAlex(ar.OpenAlex):
    """Answers the calls of the pipeline from a tiny model, the way the API does (counts, groups by keyword, topics, keywords)."""

    def __init__(self):
        super().__init__({}, None)

    def ask(self, path, **p):
        flt = p.get("filter", "")
        if path == "topics":
            ids = re.search(r"id:([\w|]+)", flt)[1].split("|")
            return {"count": len(ids), "results": [{"id": f"https://openalex.org/{t}", "display_name": f"Topic {t}"} for t in ids]}
        if path == "keywords":
            ids = re.search(r"id:([\w|]+)", flt)[1].split("|")
            return {"count": len(ids), "results": [{"id": f"https://openalex.org/{k}", "works_count": 3000,
                                                    "ids": {"wikidata": f"https://www.wikidata.org/wiki/Q{1000 + int(k[1:])}"}} for k in ids]}
        years = re.search(r"publication_year:([\d-]+)", flt)[1]
        extra = ",".join(x for x in flt.split(",") if x.startswith(("authorships", "citation")))
        word = re.search(r"keywords\.id:([\w|]+)", flt)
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
    wd = ar.Wikidata({"Q79529": {"en": "chemical substance", "fr": "substance chimique", "up": []},
                      **{f"Q{1000 + i}": {"en": f"thing {i:02d}", "fr": f"chose {i:02d}" if i % 2 else None, "up": ["Q79529"]} for i in range(N_WORDS)}})
    projects = [_project("HORIZON-RIA", f"Study of thing 03 number {n}") for n in range(6)] + [_project("HORIZON-CSA", "Network on thing 03")]
    theme = next(t for t in ar.load_themes() if t.filled)
    theme = dataclasses.replace(theme, subfields=(), topics=(("T1", "a"), ("T2", "b"), ("T3", "c")), dropped=())
    return oa, wd, projects, [theme if t.filled else t for t in ar.load_themes()]


@pytest.fixture(scope="module")
def replay():
    oa, wd, projects, themes = _world()
    body = ar.derive(oa, wd, projects, {"arbre-openalex": "2026-12-28", "arbre-wikidata": "2026-12-28", "arbre-cordis": "2026-12-04"},
                     TODAY, "2026-12-28T04:41:00Z", themes)
    return body, json.loads(body)


def test_the_replay_passes_every_check(replay):
    assert {n for n, ok, _ in ar.verify(replay[0], TODAY) if not ok} == set()


def test_the_replay_keeps_all_the_things_and_forms_three_families_from_the_links(replay):
    t = materials(replay[1])
    assert len(t["points"]) == N_WORDS and t["mots"] == {"candidats": 30, "choses": 30, "points": 30}
    assert sorted(len(f["points"]) for f in t["familles"]) == [10, 10, 10]
    for f in t["familles"]:
        assert len({int(i[1:]) // 10 for i in f["points"]}) == 1  # each family is one group of words studied together
    assert all(int(lk["a"][1:]) // 10 == int(lk["b"][1:]) // 10 for lk in t["liens"])  # nothing links two groups


def test_the_replay_measures_are_the_sources_and_the_ratio_of_shares(replay):
    p = {x["id"]: x for x in materials(replay[1])["points"]}["w03"]
    assert (p["travail"], p["avant"]) == (288, 230)
    expected = (288 / 20000) / (230 / 18000)
    assert p["elan"] == round(expected, 2) and p["portee"] == round(29 / 288, 3) and p["france"] == {"etudes": 14, "part": 0.049}
    assert p["nom"] == "chose 03" and p["nomVerifie"] is True
    q = {x["id"]: x for x in materials(replay[1])["points"]}["w04"]
    assert q["nom"] == "thing 04" and q["nomVerifie"] is False  # no French label: the English, marked


def test_the_replay_stage_counts_the_projects_and_leaves_coordination_apart(replay):
    p = {x["id"]: x for x in materials(replay[1])["points"]}["w03"]
    assert p["stade"] == {"valeur": "essai", "idee": 0, "essai": 6, "terrain": 0, "projets": 6, "ecartes": 1}
    assert p["argent"] == {"euros": 7000, "projets": 7}
    assert {x["id"]: x for x in materials(replay[1])["points"]}["w04"]["stade"]["valeur"] is None


def test_a_word_that_is_not_a_thing_is_removed_and_counted(replay):
    oa, wd, projects, themes = _world()
    wd.calls["Q1005"]["up"] = []  # Wikidata says nothing of it: no class
    wd.calls["Q1006"]["up"] = ["Q8386"]  # a medicine
    wd.calls["Q8386"] = {"en": "medication", "fr": "médicament", "up": ["Q79529"]}
    body = json.loads(ar.derive(oa, wd, projects, {}, TODAY, "2026-12-28T04:41:00Z", themes))
    t = materials(body)
    ids = {p["id"] for p in t["points"]}
    assert "w05" not in ids and "w06" not in ids and t["mots"]["choses"] == N_WORDS - 2
    assert next(r for r in t["regles"] if r["id"] == "est-une-chose")["ecartes"] == 2


def test_a_budget_that_is_reached_stops_the_run():
    oa = ar.OpenAlex({}, object())
    oa.cost = ar.BUDGET_USD + 0.001
    with pytest.raises(ar.Budget):
        oa.ask("works", filter="x")


def test_an_unrecorded_answer_is_refused_offline():
    with pytest.raises(KeyError, match="absente de l'instantané"):
        ar.OpenAlex({}, None).ask("works", filter="x")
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
