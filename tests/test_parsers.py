"""AN / AGORA parsing helpers on small fixtures."""

from __future__ import annotations

import json
import zipfile

import pytest

from sillage import warehouse as w
from sillage.aggregates import plf2027
from sillage.config import connect


@pytest.mark.parametrize("raw, label", [
    ("APRÈS ART. 15", "Après l'art. 15"),
    ("AVANT ART. 2", "Avant l'art. 2"),
    ("ART. 58", "Art. 58"),
    ("ART. LIMINAIRE", "Art. liminaire"),
    ("", "Article non précisé"),
])
def test_article_label(raw, label):
    assert plf2027.article_label(raw) == label


def test_summary_strips_boilerplate_and_caps_length():
    s = plf2027.summary("Cet amendement du Groupe socialistes vise à abaisser le plafond du CIR. Suite.", "")
    assert s == "Abaisser le plafond du CIR."
    long = plf2027.summary("Le présent amendement propose " + "x" * 400, "")
    assert len(long) <= 160 and long.endswith("…")


@pytest.mark.parametrize("text, theme", [
    ("modifier le crédit d'impôt recherche (article 244 quater B)", "recherche-innovation"),
    ("une surtaxe d'impôt sur les sociétés", "entreprises"),
    ("la taxe Zucman sur le patrimoine", "patrimoine"),
    ("le barème de l'impôt sur le revenu", "menages"),
    ("rien de tout cela", None),
])
def test_themes(text, theme):
    assert plf2027.theme_of(text) == theme


@pytest.mark.parametrize("obj, hit", [
    ("Crédit d'impôt recherche : maintenir le dispositif", True),
    ("credit d’impot innovation pour les PME", True),
    ("Sécuriser le CIR", True),
    ("Réforme du CII", True),
    ("Circulation des poids lourds", False),
])
def test_cir_pattern(obj, hit):
    assert bool(w.CIR_PATTERN.search(obj)) is hit


def _amendement(uid, number, order, sort, group="PO1", author="PA1", typ="Député"):
    nil = {"@xsi:nil": "true"}
    return {"amendement": {
        "uid": uid, "examenRef": f"EXANR5L17PO838901B3210P1D1",
        "identification": {"numeroLong": number, "numeroOrdreDepot": str(order)},
        "signataires": {"auteur": {"typeAuteur": typ, "acteurRef": author if typ != "Gouvernement" else nil,
                                   "groupePolitiqueRef": group if typ != "Gouvernement" else nil}},
        "pointeurFragmentTexte": {"division": {"articleDesignationCourte": "APRÈS ART. 15"}},
        "corps": {"contenuAuteur": {"dispositif": "<p>I. – Le code&#160;général</p>",
                                    "exposeSommaire": "<p>Cet amendement vise &#224; taxer les multinationales.</p>"}},
        "cycleDeVie": {"dateDepot": "2026-10-09", "dateSort": "2026-10-27T22:00:00+01:00",
                       "sort": sort if sort else nil,
                       "etatDesTraitements": {"etat": {"libelle": "Discuté" if sort else "Irrecevable 40"},
                                              "sousEtat": nil}},
    }}


def test_amendements_and_scrutins_link(tmp_path):
    am = tmp_path / "am.zip"
    with zipfile.ZipFile(am, "w") as z:
        z.writestr("json/DLR5L17N54629/PRJLANR5L17B3210/A1.json", json.dumps(_amendement("A1", "I-3945", 3945, "Adopté")))
        z.writestr("json/DLR5L17N54629/PRJLANR5L17B3210/A2.json", json.dumps(_amendement("A2", "I-12", 12, None)))
        z.writestr("json/DLR5L17N1/PRJLANR5L17B9999/A3.json", json.dumps(_amendement("A3", "1", 1, "Rejeté")))
    sc = tmp_path / "sc.zip"
    scrutin = {"scrutin": {"numero": "9142", "dateScrutin": "2026-10-27", "sort": {"code": "adopté"},
                           "titre": "l'amendement n° 3945 de M. Sansu après l'article 15 du projet de loi de finances pour 2027 (première lecture).",
                           "objet": {"dossierLegislatif": {"dossierRef": "DLR5L17N54629"}},
                           "syntheseVote": {"decompte": {"pour": "74", "contre": "72", "abstentions": "56"}}}}
    with zipfile.ZipFile(sc, "w") as z:
        z.writestr("json/VTANR5L17V9142.json", json.dumps(scrutin))
    con = connect()
    assert w.load_amendements(con, am, "PRJLANR5L17B3210") == 2
    assert w.load_scrutins(con, sc, "DLR5L17N54629") == 1
    rows = con.execute(
        """SELECT a.number, a.sort, a.irrecevable, s.numero, s.pour FROM an_amendements a
           LEFT JOIN an_scrutins s ON s.amendment_order = CAST(a."order" AS VARCHAR) ORDER BY 1""").fetchall()
    assert rows == [("I-12", None, True, None, None), ("I-3945", "adopte", False, 9142, 74)]
    assert con.execute("SELECT expose FROM an_amendements WHERE uid = 'A1'").fetchall()[0][0] == \
        "Cet amendement vise à taxer les multinationales."
