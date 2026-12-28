"""`sillage aides-presse`: the contract mirror, the source checks, the derivations on small CSV fixtures, the rule « no
natural person », the publish group, and a real read of the Ministry's files (marked real)."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import aides_presse as ap
from sillage import models_aides as m
from sillage import publish
from sillage.config import ROOT
from sillage.manifest import load_sources
from sillage.models import Model
from sillage.personnes import Detector, first_names
from sillage.snapshot import Manifest, latest

T_COLS = load_sources()[ap.SRC_TITLES].expected_columns
G_COLS = load_sources()[ap.SRC_GROUPS].expected_columns
WHO = Detector([], first_names(["Marie", "Paul"] * 20))
PANEL = [{"id": "lemonde", "name": "Le Monde"}, {"id": "dna", "name": "Dernières Nouvelles d'Alsace"},
         {"id": "mediapart", "name": "Mediapart"}, {"id": "causeur", "name": "Causeur"}, {"id": "atlantico", "name": "Atlantico"},
         {"id": "slate", "name": "Slate.fr"}]
STATED = {"year": 2022, "amount": 1_000_000, "label": "Total d'aides directes versé en 2022, d'après la description du jeu"}


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "aides-presse.ts").read_text())
    out = {}
    for hit in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = hit.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[hit.group(1)] = _fields(ts[hit.end():i - 1])
    return out


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_interface_mirrored(name):
    model = getattr(m, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


def test_contract_version_and_no_orphan_model():
    assert f"AIDES_PRESSE_VERSION = {m.AIDES_PRESSE_VERSION};" in (ROOT / "contract" / "aides-presse.ts").read_text()
    own = {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), Model) and x != "Model"}
    assert own - {"Coverage", "PageSource"} == set(_interfaces())


# ─── Fixtures ──────────────────────────────────────────────────────────────────

KIND_COLS = {k: c for k, _, c, _ in ap.KINDS}


def t_row(id, name, year, *, kinds=None, total=None, circulation="", per_copy="", group="", direct=None):
    """A row of the titles file; `kinds` is {kind: amount}; the total and the direct aid are derived unless given."""
    kinds = kinds or {"pluralism": 1000}
    direct = sum(v for k, v in kinds.items() if k in ("pluralism", "carried-copy", "posted-copy", "fsdp", "fseip")) if direct is None else direct
    row = {c: "" for c in T_COLS} | {ap.C_ID: id, ap.C_NAME: name, ap.C_YEAR: year, ap.C_CIRC: circulation, ap.C_PER_COPY: per_copy,
                                      ap.C_GROUP: group, ap.C_DIRECT: str(direct), ap.C_TOTAL: str(sum(kinds.values()) if total is None else total)}
    return row | {KIND_COLS[k]: str(v) for k, v in kinds.items()}


def g_row(name, year, direct=100, dist=0, third=0, total=None):
    return {c: "" for c in G_COLS} | {ap.G_NAME: name, ap.G_YEAR: year, ap.G_DIRECT: str(direct), ap.G_DIST: str(dist),
                                       ap.G_THIRD: str(third), ap.G_TOTAL: str(direct + dist + third if total is None else total)}


def write_csv(path: Path, cols: list[str], rows: list[dict]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(cols)
        w.writerows([[r[c] for c in cols] for r in rows])
    return path


def manifest(sid: str, rows: int | None = None) -> Manifest:
    return Manifest(source=sid, url="https://example.org", file="x.csv", fetchedAt="2026-12-24T10:00:00Z", sha256="0", bytes=1,
                    rows=rows, lastUpdated="2025-08-27")


BASE = [
    t_row("1", "LE MONDE / lemonde.fr", "2021", kinds={"pluralism": 1000, "distribution": 4000}, circulation="100000", group="GROUPE LE MONDE"),
    t_row("1", "LE MONDE / lemonde.fr", "2022", kinds={"pluralism": 2000, "distribution": 4000}, circulation="200000", group="GROUPE LE MONDE"),
    t_row("2", "LES DERNIERES NOUVELLES D'ALSACE / Dna.fr", "2022", kinds={"fsdp": 500}, circulation="0", group="GROUPE EBRA"),
    t_row("3", "Mediapart", "2022", kinds={"fseip": 300}),                        # no circulation: no aid per copy
    t_row("4", "LA VOIX DE L'AIN", "2022", kinds={"pluralism": 10}, circulation="1000", per_copy="0.01"),
    t_row("5", "MARIE CLAIRE", "2022", kinds={"pluralism": 200}, group="GROUPE MARIE CLAIRE"),  # could be a person
    t_row("6", "SLATE.FR", "2022", kinds={"fsdp": 40}),
]
GROUPS = [g_row("GROUPE LE MONDE", "2019", 1000, 4000, 100), g_row("GROUPE PAUL DUPONT", "2019", 50)]


def make(titles=BASE, groups=GROUPS, **kw):
    names = ap.Names(WHO, kw.pop("allowed", set()))
    rows, grows = ap.title_rows(titles_as_read(titles)), ap.group_rows(groups_as_read(groups))
    page = ap.build(rows, grows, [m.PageSource(id="s", label="S", publisher="P", date="2025-08-27", url=None, licence=None)],
                    "2026-12-24T10:00:00Z", PANEL, names, kw.pop("stated", STATED))
    return page, names


def titles_as_read(rows):
    return [{c: r[c] for c in T_COLS} for r in rows]


def groups_as_read(rows):
    return [{c: r[c] for c in G_COLS} for r in rows]


def checks(titles=BASE, groups=GROUPS, previous=None, rows=(None, None)):
    return {n: (ok, d) for n, ok, d in ap.source_checks(
        ap.title_rows(titles_as_read(titles)), ap.group_rows(groups_as_read(groups)), previous,
        {ap.SRC_TITLES: manifest(ap.SRC_TITLES, rows[0]), ap.SRC_GROUPS: manifest(ap.SRC_GROUPS, rows[1])})}


@pytest.fixture(autouse=True)
def small_catalog(monkeypatch):
    """The catalogue minimums are the real files' sizes: the fixtures are tiny."""
    real = load_sources()
    fake = {k: v for k, v in real.items()}
    for sid in (ap.SRC_TITLES, ap.SRC_GROUPS):
        fake[sid] = type(real[sid])(**{**real[sid].__dict__, "reconciliation": {}})
    monkeypatch.setattr(ap, "load_sources", lambda: fake)


# ─── Reading ───────────────────────────────────────────────────────────────────

def test_columns_changed_is_refused(tmp_path):
    ok = write_csv(tmp_path / "a.csv", T_COLS, BASE)
    assert len(ap.read_table(ok, T_COLS)) == len(BASE)
    for cols in (T_COLS[:-1], [*T_COLS, "Nouvelle"], [T_COLS[1], T_COLS[0], *T_COLS[2:]], [*T_COLS[:-1], "Annee"]):
        bad = tmp_path / "b.csv"
        bad.write_text(";".join(cols) + "\n", encoding="utf-8-sig")
        with pytest.raises(ValueError, match="colonnes"):
            ap.read_table(bad, T_COLS)


def test_header_whitespace_is_ignored(tmp_path):
    """The real file has a line break inside one header and a double space in another."""
    cols = [c.replace("Aide filière (", "Aide filière \n(") for c in T_COLS]
    p = tmp_path / "a.csv"
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, delimiter=";").writerow(cols)
    assert ap.read_table(p, T_COLS) == []


@pytest.mark.parametrize("raw, want", [("", None), (" 12.0 ", 12), ("1234.5", 1234.5), ("0", 0), ("1.255", 1.25)])
def test_amount(raw, want):
    assert ap.amount(raw, "x") == want


@pytest.mark.parametrize("raw", ["N.c.", "nan", "inf", "1 000", "abc"])
def test_amount_unreadable_stops(raw):
    with pytest.raises(ValueError, match="illisible"):
        ap.amount(raw, "x")


# ─── Source checks ─────────────────────────────────────────────────────────────

def test_good_source_passes():
    res = checks(rows=(len(BASE), len(GROUPS)))
    assert all(ok for ok, _ in res.values()), res


def test_negative_and_absurd_amounts_fail():
    assert not checks([*BASE, t_row("9", "NEG", "2022", kinds={"pluralism": -5})])["aides-presse:montants"][0]
    assert not checks([*BASE, t_row("9", "BIG", "2022", kinds={"pluralism": 200_000_000})])["aides-presse:montants"][0]
    assert not checks([*BASE, t_row("9", "CIRC", "2022", circulation="5000000000")])["aides-presse:montants"][0]
    assert not checks([*BASE, t_row("9", "PC", "2022", per_copy="-1")])["aides-presse:montants"][0]
    assert not checks(groups=[g_row("G", "2019", total=-1, direct=-1)])["aides-presse:montants"][0]
    assert not checks([*BASE, t_row("9", "NOTOTAL", "2022") | {ap.C_TOTAL: ""}])["aides-presse:montants"][0]


def test_duplicates_in_one_year_fail():
    assert not checks([*BASE, t_row("1", "AUTRE NOM", "2022")])["aides-presse:doublons"][0]            # same id
    assert not checks([*BASE, t_row("99", "Le Monde", "2022")])["aides-presse:doublons"][0]            # same normalised name
    assert checks([*BASE, t_row("99", "LE MONDE", "2030")])["aides-presse:doublons"][0]                 # another year is fine
    assert not checks(groups=[*GROUPS, g_row("Groupe le Monde", "2019")])["aides-presse:doublons"][0]


def test_total_must_match_its_parts():
    assert not checks([*BASE, t_row("9", "X", "2022", kinds={"pluralism": 100}, total=150)])["aides-presse:totaux"][0]
    assert checks([*BASE, t_row("9", "X", "2022", kinds={"pluralism": 100}, total=101)])["aides-presse:totaux"][0]  # 1 € of rounding
    assert not checks([*BASE, t_row("9", "X", "2022", kinds={"pluralism": 100}, direct=50)])["aides-presse:totaux"][0]
    assert not checks(groups=[g_row("G", "2019", 100, 0, 0, total=500)])["aides-presse:totaux"][0]


def test_fewer_rows_than_before_fail():
    assert checks(previous={"counts": {"titleRows": len(BASE), "groupRows": len(GROUPS)}})["aides-presse:lignes"][0]
    ok, detail = checks(previous={"counts": {"titleRows": len(BASE) + 1, "groupRows": 0}})["aides-presse:lignes"]
    assert not ok and "dernière exécution" in detail
    ok, detail = checks(rows=(len(BASE) + 5, None))["aides-presse:lignes"]
    assert not ok and "comptées à la collecte" in detail


def test_catalog_minimum(monkeypatch):
    real = load_sources()[ap.SRC_TITLES]
    fake = dict(load_sources())
    fake[ap.SRC_TITLES] = type(real)(**{**real.__dict__, "reconciliation": {"min_rows": 100}})
    monkeypatch.setattr(ap, "load_sources", lambda: fake)
    assert not checks()["aides-presse:lignes"][0]


# ─── Derivations ───────────────────────────────────────────────────────────────

def test_split_totals_and_national():
    page, _ = make()
    monde = next(t for t in page.titles if t.id == "1")
    y = monde.years[1]
    assert [(k.kind, k.amount) for k in y.kinds] == [("pluralism", 2000), ("distribution", 4000)] and y.total == 6000
    n = {x.year: x for x in page.national}
    assert (n[2022].titles, n[2022].total, n[2022].kindsSum, n[2022].difference) == (6, 7050, 7050, 0)
    assert n[2021].total == 5000 and page.years == [2021, 2022] and page.latestYear == 2022
    assert [k.years for k in page.kinds if k.kind == "pluralism"] == [[2021, 2022]]
    assert [k.years for k in page.kinds if k.kind == "overseas-exceptional"] == [[]]
    f = page.stated[0]
    assert (f.stated, f.rows, f.difference) == (1_000_000, 7050, 1_000_000 - 7050)


def test_per_copy_only_with_both_numbers_and_a_circulation_above_zero():
    page, _ = make()
    by = {(t.id, y.year): y for t in page.titles for y in t.years}
    assert by["1", 2022].perCopy == 0.03 and by["1", 2021].perCopy == 0.05
    assert by["2", 2022].circulation == 0 and by["2", 2022].perCopy is None   # zero: no division
    assert by["3", 2022].circulation is None and by["3", 2022].perCopy is None  # no circulation
    assert by["4", 2022].perCopy == 0.01
    assert page.perCopy.known == 3 and page.perCopy.total == len(BASE)


def test_outlet_match_exact_normalised_name_and_aliases():
    page, _ = make()
    slugs = {t.id: t.outletSlug for t in page.titles}
    assert slugs["1"] == "lemonde"       # « LE MONDE / lemonde.fr »: the site after « / » is not part of the name
    assert slugs["2"] == "dna"           # alias
    assert slugs["3"] == "mediapart" and slugs["6"] == "slate"
    assert slugs["4"] is None
    assert page.outlets.matched == 4 and page.outlets.panel == len(PANEL)
    assert page.outlets.unmatched == ["atlantico", "causeur"]
    assert [a.slug for a in page.outlets.aliases] == ["dna"] and page.outlets.aliases[0].why
    assert all(ap.outlet_key(name) not in {ap.outlet_key(o["name"]) for o in PANEL} for name, _ in ap.ALIASES.values())


def test_a_similar_name_is_not_a_match():
    page, _ = make([t_row("7", "LE MONDE DIPLOMATIQUE / monde-diplomatique.fr", "2022"), t_row("8", "LE MONDE DES ADOS", "2022")])
    assert page.outlets.matched == 0


def test_two_titles_for_one_outlet_stop_the_run():
    with pytest.raises(ValueError, match="deux titres"):
        make([t_row("7", "LE MONDE", "2022"), t_row("8", "Le Monde / lemonde.fr", "2021")])


def test_one_id_with_two_spellings_is_one_title():
    page, _ = make([t_row("7", "ATLANTICO", "2021"), t_row("7", "atlantico.fr", "2022")])
    t = page.titles[0]
    assert len(page.titles) == 1 and t.name == "atlantico.fr" and t.otherNames == ["ATLANTICO"] and t.outletSlug == "atlantico"


def test_groups_published_line_then_sum_of_titles():
    page, _ = make()
    g = {x.name: x for x in page.groups}
    monde = g["GROUPE LE MONDE"]
    assert [(y.year, y.total, y.titles, y.origin) for y in monde.years] == [
        (2019, 5100, None, "groupes"), (2021, 5000, 1, "titres"), (2022, 6000, 1, "titres")]
    assert g["GROUPE EBRA"].years[0].total == 500
    assert "GROUPE PAUL DUPONT" not in g and "GROUPE MARIE CLAIRE" not in g


def test_group_spellings_are_one_group_and_the_published_line_wins():
    page, _ = make([t_row("1", "A", "2019", group="SIPA - OUEST France"), t_row("2", "B", "2020", group="SIPA OUEST France"),
                    t_row("3", "C", "2019", group="UN GROUPE")], [g_row("UN GROUPE", "2019", 7)])
    g = {x.name: x for x in page.groups}
    assert [(y.year, y.total, y.origin) for y in g["SIPA OUEST France"].years] == [(2019, 1000, "titres"), (2020, 1000, "titres")]
    assert [(y.year, y.total, y.origin) for y in g["UN GROUPE"].years] == [(2019, 7, "groupes")]


# ─── No natural person ─────────────────────────────────────────────────────────

def test_doubtful_names_are_withheld_and_listed_not_dropped():
    page, names = make()
    marie = next(t for t in page.titles if t.id == "5")
    assert marie.name is None and marie.otherNames == [] and marie.years[0].group is None and marie.years[0].total == 200
    assert page.counts.withheldTitles == 1 and page.counts.withheldGroups == 2  # MARIE CLAIRE group, GROUPE PAUL DUPONT
    assert {n for (_, n) in names.review} == {"MARIE CLAIRE", "GROUPE MARIE CLAIRE", "GROUPE PAUL DUPONT"}
    assert [n for n in page.national if n.year == 2022][0].total == 7050  # the amount stays in the totals
    body = ap.dump(page)
    assert b"MARIE" not in body and b"DUPONT" not in body


def test_a_name_cleared_by_a_human_is_published():
    page, names = make(allowed={"MARIE CLAIRE", "GROUPE MARIE CLAIRE"})
    assert next(t for t in page.titles if t.id == "5").name == "MARIE CLAIRE"
    assert "GROUPE MARIE CLAIRE" in {g.name for g in page.groups}
    assert {n for (_, n) in names.review} == {"GROUPE PAUL DUPONT"}
    assert [n for n, ok, _ in ap.verify(ap.dump(page), WHO, {"MARIE CLAIRE", "GROUPE MARIE CLAIRE"}, PANEL) if not ok] == []


def test_civility_is_withheld():
    page, _ = make([t_row("1", "LE JOURNAL DE MADAME UNTEL", "2022")])
    assert page.titles[0].name is None


@pytest.mark.parametrize("label, held", [
    ("A. DUPONT / GROUPE TEST", True), ("J.-P. DUPONT", True), ("GROUPE TEST (89% Dupont-11% ABC)", True),
    ("S.N.C. L'EQUIPE", False), ("SFA PAR (L'OBS)", False), ("GROUPE L'HUMANITE", False)])
def test_an_initial_or_a_label_read_by_a_human_is_withheld(label, held):
    names = ap.Names(WHO, set(), {"GROUPE TEST (89% Dupont-11% ABC)"})
    assert names.withheld(label, "groupe") is held


def test_the_gate_catches_an_initial():
    page, _ = make()
    page.titles[0].name = "A. UNTEL / GROUPE TEST"
    assert [n for n, ok, _ in ap.verify(ap.dump(page), WHO, set(), PANEL) if not ok] == ["aides-presse:personnes"]


def test_the_gate_catches_a_name_the_build_let_through():
    page, _ = make()
    page.titles[0].name = "Cession de Marie Untel"
    bad = [n for n, ok, _ in ap.verify(ap.dump(page), WHO, set(), PANEL) if not ok]
    assert bad == ["aides-presse:personnes"]


# ─── Gate ──────────────────────────────────────────────────────────────────────

def failed(page, **kw):
    return [n for n, ok, _ in ap.verify(ap.dump(page) if not isinstance(page, bytes) else page, WHO, set(), PANEL, **kw) if not ok]


def test_clean_page_passes_and_is_deterministic():
    page, _ = make()
    assert failed(page) == []
    assert ap.dump(page) == ap.dump(make()[0])
    assert not any(isinstance(v, float) and v.is_integer() for v in _walk(json.loads(ap.dump(page))) if not isinstance(v, bool))
    assert b'.0,' not in ap.dump(page)


def _walk(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from _walk(x)
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x)
    else:
        yield v


def test_gate_refuses_a_total_that_no_longer_adds_up():
    page, _ = make()
    page.national[-1].total += 500
    assert failed(page) == ["aides-presse:comptes"]
    page, _ = make()
    page.titles[0].years[0].kinds[0].amount += 3
    assert failed(page) == ["aides-presse:comptes"]
    page, _ = make()
    page.titles[0].years[-1].perCopy = 9.0
    assert failed(page) == ["aides-presse:comptes"]


def test_gate_refuses_fewer_rows_than_the_previous_run():
    page, _ = make()
    assert failed(page, previous={"counts": {"titleRows": len(BASE)}}) == []
    assert failed(page, previous={"counts": {"titleRows": len(BASE) + 1}}) == ["aides-presse:comptes"]


def test_gate_refuses_ranking_words_and_oversize():
    page, _ = make()
    page.limits.append("Les titres les plus aidés : un classement.")
    assert failed(page) == ["aides-presse:vocabulaire"]
    page, _ = make()
    page.limits.append("suspicion")
    assert failed(page) == ["aides-presse:vocabulaire"]
    assert failed(b" " * (ap.MAX_BYTES + 1))[0] == "aides-presse:taille"


def test_gate_refuses_a_bad_outlet_slug():
    page, _ = make()
    next(t for t in page.titles if t.id == "4").outletSlug = "lemonde"   # two titles for one outlet
    assert failed(page) == ["aides-presse:medias"]


def test_sorted_by_name_not_by_amount():
    page, _ = make()
    names = [ap.plain(t.name) if t.name else "~" for t in page.titles]
    assert names == sorted(names)
    assert [g.name for g in page.groups] == sorted((g.name for g in page.groups), key=ap.plain)


# ─── Whole run on fixture files ────────────────────────────────────────────────

@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    t = write_csv(tmp_path / "titres.csv", T_COLS, BASE)
    g = write_csv(tmp_path / "groupes.csv", G_COLS, GROUPS)
    found = {ap.SRC_TITLES: (t, manifest(ap.SRC_TITLES, len(BASE))), ap.SRC_GROUPS: (g, manifest(ap.SRC_GROUPS, len(GROUPS)))}
    monkeypatch.setattr(ap, "require", lambda sid: found[sid])
    monkeypatch.setattr(ap, "detector", lambda: WHO)
    monkeypatch.setattr(ap, "allowed_names", lambda *a: set())
    monkeypatch.setattr(ap.flux, "load_panel", lambda *a: PANEL)
    return found, tmp_path


def test_run_writes_the_file_and_the_review_list(snapshots):
    _, tmp = snapshots
    dest = tmp / "out" / "aides-presse.json"
    results = ap.run(dest)
    assert all(ok for _, ok, _ in results), results
    assert m.AidesPresse.model_validate_json(dest.read_bytes()).counts.titleRows == len(BASE)
    review = json.loads((tmp / "out" / ap.REVIEW.name).read_text())
    assert {r["name"] for r in review} == {"MARIE CLAIRE", "GROUPE MARIE CLAIRE", "GROUPE PAUL DUPONT"}
    # a second run with the same inputs: same bytes, and fewer rows than the file now there is refused
    first = dest.read_bytes()
    assert all(ok for _, ok, _ in ap.run(dest)) and dest.read_bytes() == first


def test_run_writes_nothing_when_a_check_fails(snapshots):
    found, tmp = snapshots
    write_csv(found[ap.SRC_TITLES][0], T_COLS, [*BASE, t_row("9", "NEG", "2022", kinds={"pluralism": -1})])
    found[ap.SRC_TITLES] = (found[ap.SRC_TITLES][0], manifest(ap.SRC_TITLES, len(BASE) + 1))
    dest = tmp / "out" / "aides-presse.json"
    results = ap.run(dest)
    assert not dest.exists() and [n for n, ok, _ in results if not ok] == ["aides-presse:montants"]


def test_run_refuses_a_shorter_file_than_the_last_run(snapshots):
    found, tmp = snapshots
    dest = tmp / "out" / "aides-presse.json"
    assert all(ok for _, ok, _ in ap.run(dest))
    kept = dest.read_bytes()
    write_csv(found[ap.SRC_TITLES][0], T_COLS, BASE[:-1])
    found[ap.SRC_TITLES] = (found[ap.SRC_TITLES][0], manifest(ap.SRC_TITLES, len(BASE) - 1))
    assert [n for n, ok, _ in ap.run(dest) if not ok] == ["aides-presse:lignes"] and dest.read_bytes() == kept


def test_run_stops_on_changed_columns(snapshots):
    found, tmp = snapshots
    write_csv(found[ap.SRC_GROUPS][0], G_COLS[:-1], GROUPS)
    assert [(n, ok) for n, ok, _ in ap.run(tmp / "x.json")] == [("aides-presse:colonnes", False)]


# ─── Publish group ─────────────────────────────────────────────────────────────

def test_aides_presse_is_its_own_publish_group():
    assert "aides-presse" in publish.GROUPS and "aides-presse" in publish.PAGE_GROUPS
    assert publish.group_of("aides-presse.json") == "aides-presse" and publish.group_of("medias.json") == "medias"
    assert publish.lost_counts("aides-presse", {"counts": {"titleRows": 10, "groupRows": 5}},
                               {"counts": {"titleRows": 9, "groupRows": 5}}) == ["counts.titleRows 10 -> 9"]


# ─── Real files ────────────────────────────────────────────────────────────────

@pytest.mark.real
@pytest.mark.skipif(latest(ap.SRC_TITLES) is None or latest(ap.SRC_GROUPS) is None or latest("rne-conseillers-municipaux") is None,
                    reason="no aides-presse snapshot")
def test_real_files_pass_and_total_is_the_sum_of_the_rows(tmp_path, monkeypatch):
    monkeypatch.undo()  # the autouse catalogue fixture shrinks the minimums: the real run uses the real ones
    dest = tmp_path / "aides-presse.json"
    results = ap.run(dest)
    assert all(ok for _, ok, _ in results), "\n".join(f"{n}: {d}" for n, ok, d in results if not ok)
    body = dest.read_bytes()
    assert len(body) < 1_500_000 and ap.dump(m.AidesPresse.model_validate_json(body)) == body
    page = m.AidesPresse.model_validate_json(body)
    assert page.years == list(range(2015, 2024)) and page.latestYear == 2023 and page.counts.titleRows >= 3988
    # independent read of the raw file: the national total of each year is the sum of its rows
    path, _ = ap.require(ap.SRC_TITLES)
    sums: dict[int, float] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            y = int(r["Année"])
            sums[y] = sums.get(y, 0) + float(next(v for k, v in r.items() if k.startswith("Total des aides individuelles")))
    assert {n.year: n.total for n in page.national} == pytest.approx(sums)
    assert all(n.difference == 0 or abs(n.difference) <= 10 for n in page.national)
    assert page.outlets.matched >= 15 and "lemonde" not in page.outlets.unmatched


def test_a_public_ci_log_never_shows_the_examples_of_a_failed_check(monkeypatch):
    from sillage import sobre

    monkeypatch.setenv("CI", "true")
    assert sobre.shown(["Quelqu'un", "Un autre"]) == sobre.WITHHELD and "Quelqu'un" not in sobre.shown(["Quelqu'un"])
    monkeypatch.delenv("CI")
    assert sobre.shown(["a", "b", "c", "d"]) == "['a', 'b', 'c']"
