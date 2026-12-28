"""`sillage pages`: the contract mirror, the rule « no natural person », and the two derivations on small inputs."""

from __future__ import annotations

import json
import re
import sys

import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import models_pages as m
from sillage import pages
from sillage.config import ROOT
from sillage.medias import rubriques
from sillage.personnes import Detector, first_names
from sillage.snapshot import latest

SOURCE = m.PageSource(id="s", label="S", publisher="P", date="2026-12-01", url=None, licence=None)


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "pages.ts").read_text())
    out = {}
    for hit in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = hit.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[hit.group(1)] = _fields(ts[hit.end():i - 1])
    return out


# Objects the TypeScript writes inline have their own model.
INLINE = {"DecisionsExcluded", "DecisionsMasked", "DecisionsCoverage", "KindCount", "HoldingsExcluded", "Panel", "TopicsCoverage",
          "MediaTypeOwnership", "OwnershipCoverage"}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_pages_interface_mirrored(name):
    model = getattr(m, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"PAGES_VERSION = {m.PAGES_VERSION};" in (ROOT / "contract" / "pages.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
            and x != "Model"} == set(_interfaces()) | INLINE


# ─── No natural person ─────────────────────────────────────────────────────────

WHO = Detector([("Jeanne", "DE L'EXEMPLE")], first_names(["Paul", "Camille"] * 20 + ["France"] * 20 + ["Rarissime"]))


@pytest.mark.parametrize("text", [
    "Cession par Monsieur Untel", "Cession à M. Untel", "Bail avec Mme Untel", "Cession aux consorts Untel",
    "Vente aux époux Untel", "Cession à M UNTEL d'un terrain", "Contrat avec Jeanne de l'Exemple",
    "Contrat avec DE L'EXEMPLE Jeanne", "Cession à Paul Untel", "Rue des Lilas - Cession à Paul Untel",
    "Vente du terrain rue des Lilas au profit de Camille UNTEL", "Autorisation donnée à UNTEL Paul",
])
def test_names_are_seen(text):
    assert WHO.reason(text)


@pytest.mark.parametrize("text", [
    "Cession d'un terrain rue Paul Untel", "Rues Camille Untel et Paul Autre - Cession",
    "Cession à la société H.L.M Untel", "Cession à la SCIC d'HLM Untel", "Convention au profit de la Société CELLNEX France pour l'occupation",
    "Hangars Paul Untel - Bail",
])
def test_places_and_companies_are_not(text):
    assert WHO.reason(text) is None


@pytest.mark.parametrize("text", [
    "Cession à la SCI UNTEL", "Bail avec la S.C.I. Untel", "Vente à la Société civile immobilière Untel",
    "Cession à la SOCIÉTÉ CIVILE Untel", "Cession à la SCCV Untel",
])
def test_property_companies_are_in_doubt(text):
    assert WHO.reason(text) == "property-company"
    d = pages.decisions({"bordeaux": [_row(text)]}, WHO, [SOURCE])
    assert (d.rows[0].object, d.rows[0].kind, d.rows[0].url) == (None, "sale" if "Bail" not in text else "lease",
                                                                 "https://example.org/1")
    assert (d.masked.person, d.masked.propertyCompany) == (0, 1)


# ─── Radar ─────────────────────────────────────────────────────────────────────

def _row(title, date="2024-05-01", result="Unanimité", note="", num="1"):
    return {"tech_delibs_dde_titre": title, "tech_delibs_dde_dt_vote": date, "tech_delibs_dde_resultat": result,
            "vote_complement": note, "tech_delibs_dde_numero": num, "delib_url": f"https://example.org/{num}"}


def test_decisions():
    d = pages.decisions({
        "bordeaux": [
            _row("Cession à Monsieur Untel", result="ADOPTE A LA MAJORITE", note="ABSTENTION DU GROUPE X", num="2"),
            _row("Bail d'un local", date="2022-01-02", result="ADOPTE A L'UNANIMITE DES VOTANTS", num="3"),
            _row("Modification du tableau des effectifs", num="4")],
        "bordeaux-metropole": [
            _row("Vente d'un terrain", date="2016-03-01", result="", num="5"),
            _row("Location-accession - Emprunt - Garantie", num="6"), _row("Cession", result="Affaire retirée", num="7"),
            _row("Cession", date="", num="8")]}, WHO, [SOURCE])
    assert (d.total, d.from_, d.to) == (3, "2016-03-01", "2024-05-01")
    assert d.excluded.model_dump() == {"loanGuarantees": 1, "withdrawnFromAgenda": 1, "withoutVoteDate": 1}
    assert [r.object for r in d.rows] == [None, "Bail d'un local", "Vente d'un terrain"]
    assert [r.result for r in d.rows] == ["majority", "unanimous-of-votes-cast", None]
    assert d.coverage.voteResult.known == 2 and d.coverage.object.known == 2 and d.coverage.groupPositions.known == 1
    assert [y.total for y in d.byYear if y.year in (2017, 2024)] == [0, 1]
    assert not any(y.complete for y in d.byYear if y.year <= 2022)  # the Ville starts in 2022


def test_holdings_name_nobody():
    row = {"millesime": "2026", "code_insee": "33063", "section": "AB", "numero_parcelle": "1", "prefixe": "",
           "numero_siren": "213300635", "code_droit": "P", "groupe_personne_code": "4", "denomination": "PAUL UNTEL",
           "forme_juridique": "7210", "numero_voirie": "1", "indice_de_repetition": "", "code_voie_majic": "1",
           "nature_voie": "RUE", "nom_voie": "PAUL UNTEL"}
    h = pages.holdings([row, row | {"numero_siren": "", "forme_juridique": "7113"}], SOURCE)
    assert [(x.ownerKind, x.premises, x.owners, x.parcels) for x in h.byKind] == [("commune", 1, 1, 1)]
    assert (h.coverage.known, h.coverage.total, h.excluded.noValidSiren) == (1, 2, 1)
    assert "UNTEL" not in h.model_dump_json()


# ─── Médias ────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _small_panels_have_topics(monkeypatch):
    monkeypatch.setattr(pages.sujets, "MIN_PANEL", 3)


def _article(outlet, title, n, published="2026-12-20T10:00:00Z"):
    url = f"https://example.org/{n}"
    return {"outlet": outlet, "title": title, "url": url, "canonical_url": url, "published": published,
            "first_seen": "2026-12-20T12:00:00Z", "section": "", "summary": "texte", "summary_hash": "x"}


def test_topics_and_spread():
    panel = [{"name": n, "type": "national presse", "access": "ouvert"} for n in "ABCD"]
    arts = [_article("A", "Volcan islandais eruption massive", 1), _article("B", "Eruption massive volcan islandais", 2, ""),
            _article("C", "Volcan islandais : eruption massive", 3),
            _article("D", "Budget municipal adopté", 5)]
    p, t, s = pages.topics(arts, panel)
    assert (p.size, p.coverage.known, t.total, s.articles) == (4, 4, 1, 4)
    topic = t.items[0]
    assert (topic.outletCount, topic.articleCount, len(topic.articles)) == (3, 3, 3)
    assert [a.published for a in topic.articles if a.outlet == "B"] == [None]  # missing stays null
    assert {b.label: b.articles for b in s.buckets}["1 média"] == 1 and sum(b.articles for b in s.buckets) == 4
    assert "texte" not in t.model_dump_json()


def test_ownership_by_type_without_names():
    def rows(*pairs):
        return [{"origine": a, "cible": b} for a, b in pairs]

    media = [{"Nom": n, "Type": "Radio", "Disparu": "", "Echelle": "", "Periodicite": ""} for n in ("R1", "R2", "R3")]
    tables = {"medias.tsv": media, "personnes.tsv": [{"Nom": "Paul Untel"}],
              "organisation-media.tsv": rows(("Holding", "R1"), ("Fondation X", "R2")),
              "organisation-organisation.tsv": rows(("Holding", "Holding")),
              "personne-organisation.tsv": rows(("Paul Untel", "Holding")), "personne-media.tsv": []}
    o = pages.ownership_block(tables, SOURCE)
    assert {x.type: x.outlets for x in o.byOwnerType} == {"personne-ou-famille": 1, "association-ou-fondation": 1,
                                                          "non-renseigne": 1}
    assert o.coverage.owner.known == 2 and "Untel" not in o.model_dump_json()


# ─── Fiches of the outlets ─────────────────────────────────────────────────────

PANEL = [{"id": i, "name": n, "type": "national presse", "site": f"https://{i}.example.org",
          "access": "ouvert", "accessWhy": "aucune réserve", "accessChecked": "2026-12-28"}
         for i, n in (("a", "Alpha"), ("b", "Bravo"), ("c", "Charlie"), ("d", "Delta"), ("e", "Écho"))]


def _fiche_articles():
    volcan = ("Volcan islandais eruption massive", "Eruption massive volcan islandais",
              "Volcan islandais : eruption massive")
    arts = [_article(o, t, n) | {"section": sec} for n, (o, t, sec) in enumerate([
        ("Alpha", volcan[0], "Monde"), ("Bravo", volcan[1], "international"), ("Charlie", volcan[2], ""),
        ("Alpha", "Budget municipal adopté", "Politique"), ("Alpha", "Concert de rentrée", "Rubrique inventée"),
        ("Delta", "Tournoi de pétanque local", "Faits divers"), ("Delta", "Fête du village", "")], start=1)]
    arts[1]["published"] = ""  # undated
    arts[2]["url"] = arts[2]["canonical_url"] = "https://example.org/sport/ligne-3"  # first segment of the URL
    return arts


CHECKED = m.OutletsCoverage(checked=True, precision=0.9, recall=0.8, sample=120, method="title-words-v1")


def _fiche_page(owners=None, coverage=pages.COVERAGE):
    arts = _fiche_articles()
    win = pages.window(arts, PANEL)
    panel, subjects, spread = pages.topics(arts, PANEL, win)
    cards, info = pages.outlets(win[0], win[2], PANEL, subjects, owners, coverage)
    page = m.MediasPage(version=m.PAGES_VERSION, generatedAt="2026-12-20T12:00:00Z", panel=panel, topics=subjects,
                        spread=spread, ownership=None,
                        outlets=cards, outletsInfo=info)
    return page


def test_every_article_is_counted_once():
    page = _fiche_page()
    by = {c.slug: c for c in page.outlets}
    assert [c.slug for c in page.outlets] == ["a", "b", "c", "d", "e"]  # alphabetical, Écho last
    assert sum(c.articles for c in page.outlets) == page.spread.articles == 7
    assert [c.articles for c in page.outlets] == [3, 1, 1, 2, 0]
    assert by["b"].dated == 0 and by["a"].dated == 3
    assert not pages.outlet_problems(page)
    dumped = page.model_dump_json()
    assert '"alone"' not in dumped and '"shared"' not in dumped  # not publishable: it measured the title matcher
    twice = _fiche_articles()
    twice.append(twice[0])
    with pytest.raises(ValueError):
        win = pages.window(twice, PANEL)
        pages.outlets(win[0], win[2], PANEL, pages.topics(twice, PANEL, win)[1], None)


def test_outlets_that_may_not_be_read_keep_a_card_and_nothing_else(monkeypatch):
    monkeypatch.setattr(pages, "_owner_names", lambda: [])
    monkeypatch.setattr(pages.sujets, "MIN_PANEL", 4)
    monkeypatch.setattr(pages.sujets, "group", lambda *a, **k: pytest.fail("no grouping under MIN_PANEL"))
    monkeypatch.setattr(sys.modules[__name__], "PANEL", [
        o | ({} if o["id"] in "ad" else {"access": "ecarte", "accessWhy": "fouille réservée"}) for o in PANEL])
    page = _fiche_page()
    by = {c.slug: c for c in page.outlets}
    assert (page.panel.size, page.panel.coverage.known, page.panel.coverage.total) == (5, 2, 2)
    assert [by[i].articles for i in "abcde"] == [3, 0, 0, 2, 0] and page.spread.articles == 5
    assert by["b"].access == "ecarte" and by["b"].accessWhy and by["b"].latest == [] and "n'est pas lu" in by["b"].sections.note
    t = page.topics
    assert (t.published, t.total, t.items, page.spread.buckets) == (False, 0, [], []) and "2 médias sur 5" in t.note
    assert not any("sujet est reconnu" in x for x in page.outletsInfo.limits)
    assert _verify_failed(page) == []
    leak = json.loads(pages.dump(page))
    leak["outlets"][0]["access"] = "a-demander"  # Alpha has articles
    assert "pages:medias:acces" in [n for n, ok, _ in pages.verify("medias", json.dumps(leak).encode()) if not ok]
    claim = json.loads(pages.dump(page))
    claim["topics"]["note"] = None
    assert "pages:medias:acces" in [n for n, ok, _ in pages.verify("medias", json.dumps(claim).encode()) if not ok]


def test_latest_dated_articles_and_first_article():
    by = {c.slug: c for c in _fiche_page().outlets}
    assert [a.title for a in by["a"].latest] == ["Budget municipal adopté", "Concert de rentrée",
                                                 "Volcan islandais eruption massive"]  # same minute: ties by title
    assert by["a"].firstArticle == "2026-12-20T10:00:00Z"
    assert by["b"].latest == [] and by["b"].firstArticle is None  # undated article: not listed, no first date
    assert by["e"].latest == [] and by["e"].firstArticle is None
    arts = [_article("Alpha", f"Titre {n}", n, f"2026-12-20T{n:02d}:00:00Z") for n in range(1, 15)]
    win = pages.window(arts, PANEL)
    card = pages.outlets(win[0], win[2], PANEL, pages.topics(arts, PANEL, win)[1], None)[0][0]
    assert len(card.latest) == 10 and card.latest[0].published > card.latest[-1].published
    assert card.latest[0].title == "Titre 14" and card.firstArticle == "2026-12-20T01:00:00Z"


def test_limits_say_a_topic_is_recognised_from_title_words():
    info = _fiche_page().outletsInfo
    assert any("mots des titres" in x and "sans être compté" in x for x in info.limits)
    assert not any("parmi les médias du panel" in x for x in info.limits)  # no more claim about being alone


def test_topic_totals_agree_with_the_topics_block():
    page = _fiche_page(coverage=CHECKED)
    ids = [t.id for t in page.topics.items]
    assert len(ids) == page.topics.total == 1
    for c in page.outlets:
        assert c.weekTopics.total == page.topics.total and c.weekTopics.covered == len(c.topicIds)
        assert set(c.topicIds) <= set(ids)
    by = {c.slug: c for c in page.outlets}
    assert [by[s].weekTopics.covered for s in "abcde"] == [1, 1, 1, 0, 0]
    assert [(x.slug, x.topics) for x in by["a"].sharesTopicsWith] == [("b", 1), ("c", 1)]  # ties alphabetical
    assert by["d"].sharesTopicsWith == []


def test_a_short_feed_is_shown_as_short_not_as_absent():
    by = {c.slug: c for c in _fiche_page(coverage=CHECKED).outlets}
    assert by["e"].articles == 0 and by["e"].weekTopics.covered == 0
    assert by["e"].sections.share is None and not by["e"].sections.enough
    assert by["e"].sections.note == "Aucun article lu dans la semaine."  # null, not a zero share
    assert by["d"].articles == 2 and by["d"].weekTopics.covered == 0


def test_sections_come_from_section_and_url_never_the_title():
    by = {c.slug: c for c in _fiche_page().outlets}
    assert {s.label: s.articles for s in by["a"].sections.items} == {"Monde": 1, "Politique": 1}
    assert by["a"].sections.unclassified == 1 and by["a"].sections.share == 0.667 and by["a"].sections.enough
    assert by["c"].sections.items[0].label == "Sport"  # first URL segment, no raw section
    d = by["d"].sections  # one of two classified: exactly half is enough, nothing here says otherwise
    assert (d.share, d.enough, d.unclassified) == (0.5, True, 1)
    assert rubriques.category("", "https://example.org/politique/un-titre-sur-le-sport") == "Politique"
    assert rubriques.category("Bernard Cazeneuve", "https://example.org/actualites/x") == rubriques.UNCLASSIFIED
    assert rubriques.category("Faits divers - Justice", "https://example.org/2026/x") == "Société"
    assert rubriques.category("", "https://example.org/election-presidentielle-2027/x") == "Politique"
    assert rubriques.category("", "https://example.org/seul-segment") == rubriques.UNCLASSIFIED


def test_below_half_classified_says_so_instead_of_a_breakdown():
    arts = [_article("Alpha", f"Titre {n}", n) | {"section": "inconnue"} for n in range(1, 4)]
    arts.append(_article("Alpha", "Dernier", 9) | {"section": "sport"})
    win = pages.window(arts, PANEL)
    _, subjects, _ = pages.topics(arts, PANEL, win)
    card = pages.outlets(win[0], win[2], PANEL, subjects, None)[0][0]
    assert (card.sections.items, card.sections.share, card.sections.enough) == ([], 0.25, False)
    assert card.sections.unclassified == 3 and "Moins de la moitié" in card.sections.note


def test_owner_type_only_on_an_exact_normalised_name():
    owners = {"alpha": {"personne-ou-famille"}, "bravo": {"etat", "autre-organisation"}, "charliee": {"etat"}}
    page = _fiche_page(owners)
    assert {c.slug: c.ownerType for c in page.outlets} == {
        "a": "personne-ou-famille", "b": "plusieurs", "c": None, "d": None, "e": None}
    assert page.outletsInfo.ownerUnmatched == 3
    assert {c.ownerType for c in _fiche_page().outlets} == {None} and _fiche_page().outletsInfo.ownerUnmatched == 5
    tables = {"medias.tsv": [{"Nom": "Alpha !", "Type": "Radio", "Disparu": "", "Echelle": "", "Periodicite": ""}],
              "personnes.tsv": [{"Nom": "Paul Untel"}], "organisation-media.tsv": [{"origine": "Paul Untel", "cible": "Alpha !"}],
              "organisation-organisation.tsv": [], "personne-organisation.tsv": [], "personne-media.tsv": []}
    assert pages.owner_types_by_name(tables) == {"alpha": {"personne-ou-famille"}}


def test_a_person_name_planted_in_the_outlets_is_refused(monkeypatch):
    monkeypatch.setattr(pages, "_owner_names", lambda: ["jean untel"])
    monkeypatch.setattr(pages, "detector", lambda: WHO)
    page = _fiche_page()
    assert all(ok for _, ok, _ in pages.verify("medias", pages.dump(page)))
    page.outlets[0].sections.note = "Rubriques du groupe de Jean Untel"
    page.outlets[1].name = "Bravo de Jean UNTEL"
    failed = [n for n, ok, _ in pages.verify("medias", pages.dump(page)) if not ok]
    assert failed == ["pages:medias:personnes"]
    quoted = _fiche_page()
    quoted.outlets[0].latest[-1].title = "Jean Untel candidat"  # a quoted headline stays allowed
    assert all(ok for _, ok, _ in pages.verify("medias", pages.dump(quoted)))


def test_the_gate_refuses_figures_that_do_not_add_up(monkeypatch):
    monkeypatch.setattr(pages, "_owner_names", lambda: [])
    page = _fiche_page()
    page.outlets[0].latest.reverse()  # not most-recent-first, ties by title
    assert [n for n, ok, _ in pages.verify("medias", pages.dump(page)) if not ok] == ["pages:medias:fiches"]
    page = _fiche_page()
    page.outlets[0].sections.items = [m.SectionCount(label="Monde", articles=1)]  # a breakdown that does not add up
    assert [n for n, ok, _ in pages.verify("medias", pages.dump(page)) if not ok] == ["pages:medias:fiches"]


def test_the_old_file_without_outlets_still_validates():
    doc = _fiche_page().model_dump(mode="json", by_alias=True)
    del doc["outlets"], doc["outletsInfo"]
    old = m.MediasPage.model_validate(doc)
    assert old.outlets is None and old.version == 1


def test_the_new_fields_are_optional_in_the_contract():
    ts = _interfaces()["MediasPage"]
    assert ts["outlets"][0] and ts["outletsInfo"][0]
    assert "factChecks" not in ts, "the fact-check lists are no longer part of the contract"


def test_a_published_file_that_still_has_the_fact_checks_is_never_made_again_and_only_compared_without_them():
    doc = _fiche_page().model_dump(mode="json", by_alias=True)
    assert "factChecks" not in doc, "a new file never carries the field"
    doc["factChecks"] = {"sources": [], "total": 79, "limits": [], "items": []}  # the file published before
    with pytest.raises(ValueError):
        m.MediasPage.model_validate(doc)  # the contract no longer knows it: a new file with it is refused
    assert "factChecks" not in pages.without_withdrawn(doc) and pages.without_withdrawn(doc) != doc
    # without the made-up outlets of the fixture: they are not in the real panel, so they would count as withdrawn too
    gone = {k: v for k, v in doc.items() if k not in ("factChecks", "outlets", "outletsInfo")}
    assert pages.without_withdrawn(gone) == gone, "once it is gone the exception wears out"


def _verify_failed(page, monkeypatch=None):
    return [n for n, ok, _ in pages.verify("medias", pages.dump(page)) if not ok]


def test_unchecked_matcher_exports_no_topic_field(monkeypatch):
    monkeypatch.setattr(pages, "_owner_names", lambda: [])
    page = _fiche_page()
    assert page.outletsInfo.coverage == pages.COVERAGE and not pages.COVERAGE.checked
    assert (pages.COVERAGE.precision, pages.COVERAGE.recall, pages.COVERAGE.sample) == (None, None, None)
    assert pages.COVERAGE.method == "title-embeddings-v2"
    doc = json.loads(pages.dump(page))
    assert all(k not in c for c in doc["outlets"] for k in pages.TOPIC_FIELDS)  # absent, not null
    assert doc["outletsInfo"]["coverage"]["checked"] is False and doc["outlets"][0]["latest"]
    assert _verify_failed(page) == []
    doc["outlets"][0]["topicIds"] = []  # a leak, even empty or null
    assert [n for n, ok, _ in pages.verify("medias", json.dumps(doc).encode()) if not ok] == ["pages:medias:fiches"]
    doc["outlets"][0]["topicIds"] = None
    assert [n for n, ok, _ in pages.verify("medias", json.dumps(doc).encode()) if not ok] == ["pages:medias:fiches"]
    doc = json.loads(pages.dump(page))
    doc["outletsInfo"]["coverage"]["precision"] = 0.9  # a measure without the check
    assert [n for n, ok, _ in pages.verify("medias", json.dumps(doc).encode()) if not ok] == ["pages:medias:fiches"]


def test_checked_matcher_exports_topic_fields_and_needs_all_three_measures(monkeypatch):
    monkeypatch.setattr(pages, "_owner_names", lambda: [])
    page = _fiche_page(coverage=CHECKED)
    doc = json.loads(pages.dump(page))
    assert all(k in c for c in doc["outlets"] for k in pages.TOPIC_FIELDS)
    assert _verify_failed(page) == []
    for measure in ("precision", "recall", "sample"):
        broken = _fiche_page(coverage=CHECKED.model_copy(update={measure: None}))
        assert _verify_failed(broken) == ["pages:medias:fiches"], measure
    assert _verify_failed(_fiche_page(coverage=CHECKED.model_copy(update={"precision": 1.5}))) == ["pages:medias:fiches"]
    doc["outlets"][0].pop("weekTopics")  # checked, yet a card lacks its topics
    assert [n for n, ok, _ in pages.verify("medias", json.dumps(doc).encode()) if not ok] == ["pages:medias:fiches"]


# ─── Gate ──────────────────────────────────────────────────────────────────────

def test_gate_refuses_a_name_and_an_oversize(monkeypatch):
    monkeypatch.setattr(pages, "detector", lambda: WHO)
    d = pages.decisions({"bordeaux": [_row("Bail d'un local")]}, WHO, [SOURCE])
    h = m.Holdings(
        sources=[SOURCE], asOf="2026-01-01", commune="Bordeaux", premises=1, coverage=m.Coverage(known=1, total=1),
        byKind=[m.HoldingLine(ownerKind="commune", label="Communes", premises=1, owners=1, parcels=1)],
        excluded=m.HoldingsExcluded(noValidSiren=0, individual=0, notPublicBody=0, otherRight=0), limits=[])
    page = m.RadarPage(version=1, generatedAt="2026-12-20T00:00:00Z", city="Bordeaux", decisions=d, holdings=h)
    assert all(ok for _, ok, _ in pages.verify("radar", pages.dump(page)))
    page.decisions.rows[0].object = "Bail à Paul Untel"
    failed = [n for n, ok, _ in pages.verify("radar", pages.dump(page)) if not ok]
    assert failed == ["pages:radar:personnes"]
    assert not pages.verify("radar", b" " * (pages.MAX_BYTES + 1))[0][1]


@pytest.mark.real
@pytest.mark.skipif(latest("bordeaux-deliberations") is None or latest("rne-conseillers-municipaux") is None,
                    reason="no radar snapshot")
def test_real_radar_is_deterministic_and_passes():
    a = pages.dump(pages.build_radar())
    assert a == pages.dump(pages.build_radar())
    failed = [f"{n}: {d}" for n, ok, d in pages.verify("radar", a) if not ok]
    assert not failed, "\n".join(failed)


@pytest.mark.real
@pytest.mark.skipif(latest("mdiplo-medias-francais") is None or not list((pages.flux.STORE / "articles").glob("*.parquet")),
                    reason="no medias store or ownership snapshot")
def test_real_medias_passes_and_stays_small():
    body = pages.dump(pages.build_medias())
    failed = [f"{n}: {d}" for n, ok, d in pages.verify("medias", body) if not ok]
    assert not failed, "\n".join(failed)
    assert len(body) < 1_500_000
