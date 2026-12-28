"""Médias topic matcher v2: centre-based grouping, the half split and the scores (synthetic data), plus the real model."""

from __future__ import annotations

import json

import numpy as np
import pytest

from sillage.medias import embed, mesure, sujets

from test_medias_flux import art

NAMES = list("ABCDEFG")


def fake(vectors):
    return lambda titles: np.array([vectors[t] for t in titles], dtype=float)


def test_paraphrases_without_shared_words_are_grouped_by_meaning():
    titles = {"A": "Le scrutin avancé en avril", "B": "Présidentielle : les dates changent", "C": "Un vote plus tôt que prévu"}
    rng = np.random.default_rng(1)  # unrelated titles: the matcher centres the vectors on the window's mean
    other = {f"Autre sujet {n} qux{n}": list(rng.normal(size=32)) for n in range(40)}
    arts = [art(o, t, 8) for o, t in titles.items()] + [art("D", t, 9) for t in other]
    v = other | {"Le scrutin avancé en avril": [1, 0.1] + [0] * 30, "Présidentielle : les dates changent": [0.9, 0.2] + [0] * 30,
         "Un vote plus tôt que prévu": [1, 0, 0.1] + [0] * 29}
    stories = sujets.group(arts, NAMES, embed=fake(v), alpha=1)
    assert [sorted(s["articles"]) for s in stories] == [["A", "B", "C"]]
    assert sujets.group(arts, NAMES, embed=None) == []  # the words alone do not link them


def test_no_chaining_an_article_joins_through_the_centre():
    a = [art(o, f"Incendie usine {o}", 8) for o in "ABC"]
    b = [art(o, f"Tempête côte {o}", 9) for o in "DEF"]
    bridge = [art("G", "Incendie tempête mélangés", 9)]
    v = {t["title"]: [1, 0] for t in a} | {t["title"]: [0, 1] for t in b} | {"Incendie tempête mélangés": [0.7, 0.7]}
    stories = sujets.group(a + b + bridge, NAMES, embed=fake(v), alpha=1)
    assert sorted(sorted(s["articles"]) for s in stories if s["outletCount"] >= 3) == [["A", "B", "C", "G"], ["D", "E", "F"]] or \
        sorted(sorted(s["articles"]) for s in stories) == [["A", "B", "C"], ["D", "E", "F"]]
    assert all(not ({"A", "B", "C"} & set(s["articles"]) and {"D", "E", "F"} & set(s["articles"])) for s in stories)


def test_output_is_deterministic():
    arts = [art(o, "Crue de la Sorne : le pont de Vaucelles fermé", 7 + i) for i, o in enumerate("ABCD")]
    assert sujets.group(arts, NAMES, embed=None) == sujets.group(list(reversed(arts)), NAMES, embed=None)


def test_half_split_is_fixed_and_covers_both_halves(tmp_path):
    # a made-up reference (the real one is private and not in the repository): same shape, invented titles
    ref = {"note": "test", "topics": [], "articles": [
        {"n": i, "outlet": "ABC"[i % 3], "title": f"Titre inventé {i}", "published": "2026-12-01T08:00:00+00:00", "firstSeen": "2026-12-01T08:00:00+00:00",
         "topic": f"t{i % 40:02d}" if i % 5 else None} for i in range(200)]}
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(ref))
    arts, topic = mesure.load(path)
    topics = sorted({t for t in topic.values() if t})
    halves = {t: mesure.half(t) for t in topics}
    assert set(halves.values()) == {"tune", "test"} and halves == {t: mesure.half(t) for t in topics}
    assert mesure.half("b57352769740") == "test"  # pinned: changing the split would void every earlier number
    assert len(arts) == 200 and all(a["url"].startswith("ref:") for a in arts)


def test_without_the_private_reference_the_measure_stops_with_a_clear_message_and_nothing_else_needs_it(tmp_path):
    with pytest.raises(mesure.NoReference, match="absente"):
        mesure.load(tmp_path / "absent.json")
    assert not (mesure.ROOT / "curated" / "medias-sujets-reference.json").exists()  # never in the public tree


def test_topics_are_not_computed_when_fewer_than_ten_outlets_allow_reading():
    assert sujets.MIN_PANEL == 10
    panel = [{"id": f"m{i}", "access": "ouvert" if i < 9 else "ecarte"} for i in range(12)]
    assert sujets.enough(panel) is False
    assert sujets.enough(panel + [{"id": "m99", "access": "ouvert"}]) is True


def test_score_counts_pairs_split_and_merged():
    def story(i, urls_by_outlet):
        return {"id": i, "keywords": [], "articles": {o: [{"url": u} for u in us] for o, us in urls_by_outlet.items()}}
    arts = [{"url": f"u{i}", "outlet": o} for i, o in enumerate("AABBCCDDEE")]
    topic = {f"u{i}": t for i, t in enumerate(["x", "x", "x", "x", "x", "x", "x", "x", None, None])}
    # one story holds A, B, C (right) and E (an untopiced article): 3 of 4 pairs right; D is missed: recall 3/4
    res = mesure.score([story("s1", {"A": ["u0"], "B": ["u2"], "C": ["u4"], "E": ["u8"]})], arts, topic, 3)
    assert (res["pairsRight"], res["pairsShown"], res["pairsFound"], res["pairsReference"]) == (3, 4, 3, 4)
    # two stories carrying 2 outlets each of the same topic: a split topic
    two = [story("s1", {"A": ["u0"], "B": ["u2"]}), story("s2", {"C": ["u4"], "D": ["u6"]})]
    assert mesure.score(two, arts, topic, 3)["split"] == ["x"]


@pytest.mark.model
@pytest.mark.skipif(not (embed.model_path() / embed.MODEL["onnx"]).exists(), reason="model not downloaded")
def test_real_model_embeds_and_is_deterministic():
    e = embed.Embedder()
    v = e.encode(["La présidentielle avancée au 11 avril", "Le scrutin présidentiel avancé", "Recette de la tarte Tatin"])
    assert v.shape == (3, 384) and np.allclose(np.linalg.norm(v, axis=1), 1, atol=1e-3)
    assert v[0] @ v[1] > v[0] @ v[2] + 0.3
    assert (e.encode(["Le scrutin présidentiel avancé"]) == e.encode(["Le scrutin présidentiel avancé"])).all()
