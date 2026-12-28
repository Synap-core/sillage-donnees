"""`sillage votes`: the contract mirror, the rules « no deputy named, no score », the derivations on small inputs."""

from __future__ import annotations

import json
import re
import zipfile

import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import models_votes as m
from sillage import votes
from sillage.config import ROOT
from sillage.models_pages import PageSource
from sillage.snapshot import latest

# ─── The contract ──────────────────────────────────────────────────────────────


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "votes.ts").read_text())
    out = {}
    for hit in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = hit.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[hit.group(1)] = _fields(ts[hit.end():i - 1])
    return out


INLINE = {"Total", "MonthKind"}  # objects the TypeScript writes inline


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_votes_interface_mirrored(name):
    model = getattr(m, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


def test_contract_version_and_models():
    assert f"VOTES_VERSION = {m.VOTES_VERSION};" in (ROOT / "contract" / "votes.ts").read_text()
    own = {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
           and getattr(m, x).__module__ == m.__name__ and x != "Model"}
    assert own == set(_interfaces()) | INLINE


# ─── Fixtures: two tiny archives ───────────────────────────────────────────────

RN, EPR, LFI, NI, UDR1, UDR2 = "PO1", "PO2", "PO3", "PO4", "PO5", "PO6"
REFERENCE = {
    RN: ("Rassemblement National", "RN", "2024-07-18", None), EPR: ("Ensemble pour la République", "EPR", "2024-07-18", None),
    LFI: ("La France insoumise", "LFI", "2024-07-18", None), NI: ("Non inscrit", "NI", "2024-07-01", None),
    UDR1: ("UDR", "UDR", "2024-09-12", "2025-09-04"), UDR2: ("Union des droites pour la République", "UDR", "2025-09-05", None),
}


def _group(gid, seats, pour=0, contre=0, abst=0, nonv=0, position="pour"):
    return {"organeRef": gid, "nombreMembresGroupe": str(seats), "vote": {
        "positionMajoritaire": position, "decompteVoix": {"nonVotants": str(nonv), "pour": str(pour), "contre": str(contre),
                                                          "abstentions": str(abst), "nonVotantsVolontaires": "0"},
        "decompteNominatif": {"nonVotants": None, "pours": {"votant": [{"acteurRef": "PA1", "mandatRef": "PM1"}]}}}}


def _ballot(number, date, title, groups, sort="adopté", type_="SPO", dossier=None):
    dec = {"pour": 0, "contre": 0, "abstentions": 0, "nonVotants": 0}
    for g in groups:
        d = g["vote"]["decompteVoix"]
        for k in dec:
            dec[k] += int(d[k])
    return {"scrutin": {"numero": str(number), "dateScrutin": date, "titre": title, "typeVote": {"codeTypeVote": type_},
                        "sort": {"code": sort}, "objet": {"dossierLegislatif": dossier},
                        "syntheseVote": {"decompte": {k: str(v) for k, v in dec.items()}},
                        "ventilationVotes": {"organe": {"groupes": {"groupe": groups}}}}}


DOSSIER = {"libelle": "Le dossier de test", "dossierRef": "DLR1"}


def six_groups(rn=(100, 0, 0), epr=(0, 90, 0), lfi=(0, 60, 0), ni=(1, 1, 0), udr=(10, 0, 0), udr_id=UDR1, seats=(130, 100, 70, 10, 10)):
    """Groups holding 320 seats: the tests lower the plausibility floor."""
    return [_group(RN, seats[0], *rn), _group(EPR, seats[1], *epr, nonv=1), _group(LFI, seats[2], *lfi),
            _group(NI, seats[3], *ni, position="pour"), _group(udr_id, seats[4], *udr)]


BALLOTS = [
    _ballot(1, "2025-01-10", "l'ensemble du projet de loi de test (première lecture).", six_groups(), dossier=DOSSIER, type_="SPS"),
    _ballot(2, "2025-01-10", "l'amendement n° 12 de M. Jean Dupont à l'article 3 du projet de loi de test (première lecture).",
            six_groups(rn=(0, 80, 0), epr=(50, 0, 0), lfi=(0, 0, 30)), sort="rejeté", dossier=DOSSIER),
    _ballot(3, "2025-02-03", "l'article 3 du projet de loi sans dossier (première lecture).", six_groups(epr=(40, 0, 0), lfi=(30, 0, 0))),
    _ballot(4, "2025-02-04", "la motion de censure déposée en application de l'article 49, alinéa 2, de la Constitution par Mme Marie Martin et 60 députés.",
            six_groups(rn=(100, 0, 0), epr=(0, 0, 0), lfi=(60, 0, 0), ni=(0, 0, 0), udr=(10, 0, 0)), sort="rejeté", type_="MOC"),
    _ballot(5, "2025-10-01", "l'ensemble de la proposition de loi de test (nouvelle lecture).",
            six_groups(udr_id=UDR2, rn=(100, 0, 0), epr=(90, 0, 0), lfi=(0, 50, 0)), dossier={"libelle": "Autre dossier", "dossierRef": "DLR2"}),
    _ballot(6, "2025-10-02", "la demande de suspension de séance formulée par M. Paul Durand en application de l'article 58.",
            six_groups(udr_id=UDR2), sort="rejeté"),
]
# Ballot 7: the source writes the placeholder PO0 for the group reference.
BROKEN = _ballot(7, "2025-10-03", "l'amendement n° 1 à l'article 1 du projet de loi de test.",
                 [_group("PO0", 130, 100), _group("PO0", 100, 0, 90), _group("PO0", 70, 0, 60), _group("PO0", 10, 1, 1), _group("PO0", 10, 10)])


def raw_ballots(extra=()):
    """The parsed ballots, through the real reader (one archive, nothing on disk but the zip)."""
    return [{"scrutin": b["scrutin"]} for b in (*BALLOTS, BROKEN, *extra)]


@pytest.fixture
def archives(tmp_path):
    def make(ballots):
        path = tmp_path / "scrutins.zip"
        with zipfile.ZipFile(path, "w") as z:
            for i, b in enumerate(ballots):
                z.writestr(f"json/VTANR5L17V{i}.json", json.dumps(b))
        return path

    acteurs = tmp_path / "acteurs.zip"
    with zipfile.ZipFile(acteurs, "w") as z:
        for gid, (name, short, start, end) in REFERENCE.items():
            z.writestr(f"json/organe/{gid}.json", json.dumps({"organe": {
                "uid": gid, "codeType": "GP", "libelle": name, "libelleAbrev": short, "legislature": "17",
                "viMoDe": {"dateDebut": start, "dateFin": end}}}))
        z.writestr("json/organe/PO9.json", json.dumps({"organe": {"uid": "PO9", "codeType": "COMPER", "libelle": "x", "legislature": "17"}}))
        z.writestr("json/acteur/PA1.json", json.dumps({"acteur": {"uid": "PA1"}}))  # never read
    return make, acteurs


SRC = [PageSource(id="an-scrutins", label="S", publisher="P", date="2026-12-01", url=None, licence=None)]
STAMP = "2026-12-23T13:50:43Z"


@pytest.fixture(autouse=True)
def plausible_floor(monkeypatch):
    monkeypatch.setattr(votes, "MIN_SEATED", 300)  # fixtures hold 320 seats, not 577


def built(archives, ballots=None):
    make, acteurs = archives
    raw = list(votes.read_ballots(make(ballots or [*BALLOTS, BROKEN])))
    return votes.build(raw, votes.read_reference(acteurs), SRC, STAMP)


def failed(checks):
    return {n for n, ok, _ in checks if not ok}


# ─── Reading ───────────────────────────────────────────────────────────────────

def test_reference_keeps_only_groups_of_the_legislature(archives):
    ref = votes.read_reference(archives[1])
    assert set(ref) == set(REFERENCE) and ref[UDR1]["to"] == "2025-09-04" and ref[RN]["short"] == "RN"


def test_reader_drops_every_nominal_list(archives):
    raw = list(votes.read_ballots(archives[0]([*BALLOTS])))
    assert "PA1" not in json.dumps(raw) and "votant" not in json.dumps(raw)


# ─── Kinds: every title in one ─────────────────────────────────────────────────

@pytest.mark.parametrize("title, expected", [
    ("l'ensemble du projet de loi de finances pour 2026 (première lecture).", ("text", False)),
    ("l’ensemble de la proposition de loi X (nouvelle lecture).", ("text", False)),
    ("la proposition de résolution visant à X (article 34-1 de la Constitution).", ("text", False)),
    ("l'article 3 du projet de loi X (première lecture).", ("article", False)),
    ("l’article premier de la proposition de loi X.", ("article", False)),
    ("l'aticle 4 du projet de loi X.", ("article", False)),
    ("la première partie du projet de loi de finances pour 2026 (première lecture).", ("article", False)),
    ("l'amendement n° 4 de M. X à l'article 2 du projet de loi Y.", ("amendment", False)),
    ("l’amendement n° 4 de Mme X à l’article 2.", ("amendment", False)),
    ("l'amendemement n° 4 de M. X à l'article 2.", ("amendment", False)),
    ("le sous-amendement n° 4 de M. X à l'amendement n° 3 de M. Y.", ("amendment", False)),
    ("l'amendement de suppression n° 444 de M. X à l'article 25.", ("amendment", False)),
    ("la motion de rejet préalable, déposée par Mme X, de la proposition de loi Y.", ("motion", False)),
    ("la motion de censure déposée en application de l'article 49, alinéa 3, de la Constitution.", ("motion", True)),
    ("la demande de suspension de séance formulée par M. X.", ("other", False)),
    ("la déclaration du Gouvernement portant sur X.", ("other", False)),
])
def test_classify(title, expected):
    assert votes.classify(title) == expected


# ─── Names ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("title, expected", [
    ("l'amendement n° 15 de M. Rancoule à l'article premier de la proposition de loi X (première lecture).",
     "l'amendement n° 15 à l'article premier de la proposition de loi X (première lecture)."),
    ("l'amendement n° 40 de M.Jean-Pierre Vigier à l'article 6 de X.", "l'amendement n° 40 à l'article 6 de X."),
    ("l'amendement n° 835 de M Fournier et l'amendement identique suivant à l'article 15 de X.",
     "l'amendement n° 835 et l'amendement identique suivant à l'article 15 de X."),
    ("l'amendement n° 109 de M. Le Fur et les amendements identiques suivants à l'article 3.",
     "l'amendement n° 109 et les amendements identiques suivants à l'article 3."),
    ("le sous-amendement n° 8 de Mme Balage El Mariky à l'amendement n° 7 de M. Jean-Philippe Tanguy à l'article 2.",
     "le sous-amendement n° 8 à l'amendement n° 7 à l'article 2."),
    ("l'amendement n° 995 de Feld et l'amendement identique suivant après l'article 21 de X.",
     "l'amendement n° 995 et l'amendement identique suivant après l'article 21 de X."),
    ("l'amendement n° 3210 du Gouvernement à l'article 31 de X.", "l'amendement n° 3210 du Gouvernement à l'article 31 de X."),
    ("la motion de rejet préalable, déposée par MM. Julien Dive, Laurent Wauquiez et Paul Christophe de la proposition de loi X.",
     "la motion de rejet préalable de la proposition de loi X."),
    ("la motion de censure déposée en application de l'article 49, alinéa 3, de la Constitution par Mme Marine Le Pen, M. Éric Ciotti et 104 députés.",
     "la motion de censure déposée en application de l'article 49, alinéa 3, de la Constitution."),
    ("la demande de suspension de séance formulée par M. Boyard en application de l'article 58 du Règlement.",
     "la demande de suspension de séance en application de l'article 58 du Règlement."),
    ("l'ensemble de la proposition de loi appelant à élever Alfred Dreyfus au grade de général.",
     "l'ensemble de la proposition de loi appelant à élever Alfred Dreyfus au grade de général."),  # not a deputy: untouched
])
def test_mask_names(title, expected):
    assert votes.mask_names(title) == expected


# ─── Positions ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("f, c, a, expected", [(5, 1, 0, "for"), (1, 5, 0, "against"), (0, 0, 7, "abstention"),
                                               (0, 0, 0, None), (2, 2, 0, None), (3, 3, 4, "abstention")])
def test_position_comes_from_the_counts_not_the_published_field(f, c, a, expected):
    assert votes.position_of({"for": f, "against": c, "abstention": a, "position": "pour"}) == expected


# ─── The build on the fixtures ─────────────────────────────────────────────────

def test_build_counts_and_kinds(archives):
    main, shards, checks = built(archives)
    assert not failed(checks), checks
    b = main["ballots"]
    assert b["total"] == 7 and b["censure"] == 1
    assert {k["kind"]: k["count"] for k in b["byKind"]} == {"text": 2, "article": 1, "amendment": 2, "motion": 1, "other": 1}
    assert sum(k["count"] for k in b["byKind"]) == b["total"] == sum(len(s["ballots"]) for s in shards)
    assert b["groupDetail"] == {"known": 6, "total": 7}  # ballot 7 has no usable group reference
    assert [x["number"] for x in b["key"]] == [1, 4, 5]  # whole texts and the censure motion
    assert next(x for x in shards[0]["ballots"] if x["number"] == 7)["groups"] is None
    assert [x["month"] for x in b["byMonth"]] == ["2025-01", "2025-02", "2025-10"]


def test_subjects_only_from_the_official_file_and_unlinked_counted(archives):
    main, shards, _ = built(archives)
    s = main["subjects"]
    assert s["coverage"] == {"known": 3, "total": 7}
    assert {i["id"]: (i["ballots"], i["texts"]) for i in s["items"]} == {"DLR1": (2, 1), "DLR2": (1, 1)}
    assert sum(k["count"] for k in s["unlinked"]) == 4
    # the title of ballot 3 names a text but the source ties it to no file: it stays unlinked
    assert next(x for x in shards[0]["ballots"] if x["number"] == 3)["subject"] is None
    assert [i["label"] for i in s["items"]] == sorted(i["label"] for i in s["items"])


def test_titles_carry_no_name(archives):
    main, shards, _ = built(archives)
    titles = [x["title"] for s in shards for x in s["ballots"]]
    assert "l'amendement n° 12 à l'article 3 du projet de loi de test (première lecture)." in titles
    assert not any(re.search(r"Dupont|Martin|Durand|\bMme\b|\bM\.", t) for t in titles)


def test_groups_alphabetical_never_merged_and_dated(archives):
    main, _, _ = built(archives)
    names = [g["name"] for g in main["groups"]]
    assert names == sorted(names, key=votes.plain)
    udr = [g for g in main["groups"] if g["shortName"] == "UDR"]
    assert [g["id"] for g in udr] == [UDR1, UDR2] and udr[0]["to"] == "2025-09-04" and udr[1]["from"] == "2025-09-05"
    assert udr[0]["lastBallot"] == "2025-02-04" and udr[1]["firstBallot"] == "2025-10-01"
    assert next(g for g in main["groups"] if g["id"] == NI)["unaffiliated"]
    rn = next(g for g in main["groups"] if g["id"] == RN)
    assert [s["month"] for s in rn["seats"]] == ["2025-01", "2025-02", "2025-10"] and rn["seats"][0]["seats"] == 130


def test_agreement_is_a_share_of_ballots_with_its_denominator(archives):
    main, _, _ = built(archives)
    names = {g["id"]: g["shortName"] for g in main["groups"]}
    pairs = {sc["scope"]: {(names[p["a"]], names[p["b"]]) if (names[p["a"]], names[p["b"]]) != ("UDR", "UDR") else (p["a"], p["b"]): p
                           for p in sc["pairs"]} for sc in main["agreement"]}
    assert NI not in {g for sc in main["agreement"] for p in sc["pairs"] for g in (p["a"], p["b"])}  # unaffiliated left out
    # RN vs EPR: ballots 1 (for/against), 2 (against/for), 3 (for/for), 4 (for/none), 5 (for/for), 6 (for/against), 7 none
    rn_epr = pairs["all"][("EPR", "RN")] if ("EPR", "RN") in pairs["all"] else pairs["all"][("RN", "EPR")]
    assert (rn_epr["same"], rn_epr["both"], rn_epr["share"]) == (2, 5, 0.4)
    texts = next(sc for sc in main["agreement"] if sc["scope"] == "texts")
    assert texts["ballots"] == 2
    t = next(p for p in texts["pairs"] if {names[p["a"]], names[p["b"]]} == {"RN", "EPR"})
    assert (t["same"], t["both"]) == (1, 2)
    # the two UDR never sat together: no share, not 0
    twin = next(p for sc in main["agreement"] for p in sc["pairs"] if {p["a"], p["b"]} == {UDR1, UDR2})
    assert (twin["both"], twin["share"]) == (0, None)


def test_pairs_follow_the_group_order_not_the_value(archives):
    main, _, _ = built(archives)
    index = {g["id"]: i for i, g in enumerate(main["groups"])}
    for sc in main["agreement"]:
        keys = [(index[p["a"]], index[p["b"]]) for p in sc["pairs"]]
        assert keys == sorted(keys) and all(a < b for a, b in keys)


def test_turnout_counts_votes_cast_over_seats(archives):
    main, _, _ = built(archives)
    allb = next(t for t in main["turnout"] if t["scope"] == "all")
    rn = next(g for g in allb["groups"] if g["group"] == RN)
    assert (rn["ballots"], rn["seats"], rn["cast"]) == (6, 6 * 130, 100 + 80 + 100 + 100 + 100 + 100)
    assert rn["share"] == round(580 / 780, 4)
    epr = next(g for g in allb["groups"] if g["group"] == EPR)
    assert epr["cast"] < epr["seats"]  # the non-voting member is not a vote cast


def test_limits_say_the_hard_things(archives):
    main, _, _ = built(archives)
    text = " ".join(main["limits"])
    for fragment in ("main levée", "peu de députés présents", "pas sur des idées", "non rattaché", "jamais fusionnés", "Non-inscrits".lower()):
        assert fragment.lower() in text.lower() or fragment in text, fragment
    assert "SOURCE" not in text and not votes._SOFT.search(text)
    assert "null" not in text  # un mot de programmeur n'a rien à faire dans une phrase publiée


# ─── The checks that fail a run ────────────────────────────────────────────────

def test_groups_not_adding_up_fail(archives):
    bad = _ballot(8, "2025-10-04", "l'article 1 du projet de loi de test.", six_groups(), dossier=DOSSIER)
    bad["scrutin"]["syntheseVote"]["decompte"]["pour"] = "999"
    assert "votes:groupes ≠ total (pour, contre, abstention)" in failed(built(archives, [*BALLOTS, bad])[2])


def test_unknown_group_fails(archives):
    bad = _ballot(8, "2025-10-04", "l'article 1 du projet de loi de test.", [*six_groups(), _group("PO777", 5, 5)], dossier=DOSSIER)
    assert "votes:groupes-connus" in failed(built(archives, [*BALLOTS, bad])[2])


def test_group_outside_its_dates_fails(archives):
    bad = _ballot(8, "2026-01-04", "l'article 1 du projet de loi de test.", six_groups(udr_id=UDR1), dossier=DOSSIER)  # UDR1 closed 2025-09-04
    assert "votes:groupes-dates" in failed(built(archives, [*BALLOTS, bad])[2])


def test_implausible_seats_fail(archives, monkeypatch):
    monkeypatch.setattr(votes, "MIN_SEATED", 400)
    assert "votes:effectifs implausibles" in failed(built(archives)[2])
    monkeypatch.setattr(votes, "MIN_SEATED", 300)
    bad = _ballot(8, "2025-10-04", "l'article 1 du projet de loi de test.", six_groups(seats=(130, 100, 70, 10, 900)), dossier=DOSSIER)
    assert "votes:effectifs implausibles" in failed(built(archives, [*BALLOTS, bad])[2])


def test_duplicate_numbers_and_unknown_result_fail(archives):
    dup = _ballot(1, "2025-10-04", "l'article 1 du projet de loi de test.", six_groups(), dossier=DOSSIER)
    assert "votes:numeros" in failed(built(archives, [*BALLOTS, dup])[2])
    odd = _ballot(9, "2025-10-04", "l'article 1 du projet de loi de test.", six_groups(), sort="suspendu", dossier=DOSSIER)
    assert "votes:résultat inconnu" in failed(built(archives, [*BALLOTS, odd])[2])


def test_one_dossier_with_two_labels_fails(archives):
    other = _ballot(9, "2025-10-04", "l'article 1 du projet de loi de test.", six_groups(), dossier={"libelle": "Autre libellé", "dossierRef": "DLR1"})
    assert "votes:sujets-un-libelle" in failed(built(archives, [*BALLOTS, other])[2])


def test_the_known_gap_on_ballot_one_is_tolerated_only_there(archives):
    one = _ballot(1, "2025-01-10", "l'ensemble du projet de loi de test.", six_groups(), dossier=DOSSIER)
    one["scrutin"]["syntheseVote"]["decompte"]["nonVotants"] = "99"
    assert "votes:groupes ≠ total (non-votants)" not in failed(built(archives, [one, *BALLOTS[1:]])[2])
    two = _ballot(2, "2025-01-10", "l'ensemble du projet de loi de test.", six_groups(), dossier=DOSSIER)
    two["scrutin"]["syntheseVote"]["decompte"]["nonVotants"] = "99"
    assert "votes:groupes ≠ total (non-votants)" in failed(built(archives, [BALLOTS[0], two, *BALLOTS[2:]])[2])


# ─── verify: the bytes ─────────────────────────────────────────────────────────

def files(archives):
    main, shards, checks = built(archives)
    return votes.dump(main), {s["file"]: votes.dump(d) for s, d in zip(main["ballots"]["shards"], shards)}


def test_verify_passes_on_the_fixtures(archives):
    main, shards = files(archives)
    assert not failed(votes.verify(main, shards, previous=7))


def test_verify_refuses_fewer_ballots_than_last_run(archives):
    main, shards = files(archives)
    assert failed(votes.verify(main, shards, previous=8)) == {"votes:pas-moins-que-la-derniere-fois"}


def test_verify_refuses_a_name_a_list_a_shard_too_big_or_a_missing_shard(archives, monkeypatch):
    main, shards = files(archives)
    name = next(iter(shards))
    dirty = {name: shards[name].replace("l'amendement n° 12".encode(), "l'amendement n° 12 de M. Jean Dupont".encode())}
    assert "votes:personnes" in failed(votes.verify(main, dirty, None))
    left = {name: shards[name].replace("l'amendement n° 12".encode(), "l'amendement n° 12 de Dupont".encode())}
    assert "votes:personnes" in failed(votes.verify(main, left, None))
    extra = {name: shards[name][:-2] + b',"acteurRef":"PA1"}}'}
    assert "votes:contrat" in failed(votes.verify(main, extra, None))  # a field the contract does not name is refused
    monkeypatch.setattr(votes, "MAX_BYTES", 500)
    assert "votes:taille" in failed(votes.verify(main, shards, None))
    monkeypatch.undo()
    assert "votes:comptes" in failed(votes.verify(main, {}, None))


def test_verify_refuses_a_score_or_a_ranking_word(archives):
    main, shards = files(archives)
    doc = json.loads(main)
    doc["limits"].append("Classement des groupes par loyauté")
    assert "votes:vocabulaire" in failed(votes.verify(votes.dump(doc), shards, None))


def test_verify_refuses_pairs_sorted_by_value(archives):
    main, shards = files(archives)
    doc = json.loads(main)
    doc["agreement"][0]["pairs"].sort(key=lambda p: -(p["share"] or 0))
    assert "votes:accords" in failed(votes.verify(votes.dump(doc), shards, None))


def test_output_has_no_deputy_field_and_is_deterministic(archives):
    a, b = files(archives), files(archives)
    assert a == b
    assert not re.search(rb'"(?:acteurRef|mandatRef|votants?)"|PA\d{3}', a[0] + b"".join(a[1].values()))


def test_run_writes_nothing_when_a_check_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(votes, "build_files", lambda dest=None: (b"{}", {"votes/ballots-001.json": b"{}"}, [("votes:x", False, "no")]))
    results = votes.run(tmp_path)
    assert not all(ok for _, ok, _ in results) and not list(tmp_path.iterdir())


# ─── Real snapshots ────────────────────────────────────────────────────────────

@pytest.mark.real
@pytest.mark.skipif(latest("an-scrutins") is None or latest("an-acteurs") is None, reason="no an-scrutins / an-acteurs snapshot")
def test_real_votes_pass_stay_small_and_are_deterministic():
    main, shards, checks = votes.build_files()
    assert not failed(checks), [c for c in checks if not c[1]]
    assert not failed(votes.verify(main, shards, None)), [c for c in votes.verify(main, shards, None) if not c[1]]
    assert max(len(main), *map(len, shards.values())) < votes.MAX_BYTES
    doc = json.loads(main)
    assert doc["ballots"]["total"] >= 10_000
    assert {k["kind"] for k in doc["ballots"]["byKind"]} == {"text", "article", "amendment", "motion", "other"}
    assert [g["name"] for g in doc["groups"]] == sorted((g["name"] for g in doc["groups"]), key=votes.plain)
    assert main == votes.build_files()[0]
