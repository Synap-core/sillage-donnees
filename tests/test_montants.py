"""Implausible amounts at the top of the ranking, each cause measured on the real DECP file (window 2024+) and fixed by
one general rule. Rows use real organisation names only; amounts are the published ones."""

from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from conftest import _row
from sillage import warehouse as w
from sillage.aggregates import companies, top_buyers_by_siren
from sillage.config import connect

D = dt.date
APHP_AGEPS = "26750045200672"      # AP-HP, Agence générale des équipements et produits de santé
APHP_SIEGE = "26750045201928"      # same SIREN 267500452, another establishment
SAD = "Système d'acquisition dynamique"
BIOSIM = "Fourniture de spécialités pharmaceutiques biosimilaires"


def build(tmp_path, rows):
    path = tmp_path / "decp.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    con = connect()
    stats = w.load_decp(con, path, "2026-12-24")
    return con, stats


def r(id, buyer, tit, montant, objet, name=None, **kw):
    row = _row(id, buyer, tit, montant, notified=kw.pop("notified", D(2025, 11, 6)), **kw)
    row["objet"] = objet
    if name:
        row["titulaire_nom"] = name
    return row


def get(con, sql, *params):
    return con.execute(sql, list(params)).fetchall()


def test_sad_estimate_repeated_for_each_holder_is_a_shared_maximum(tmp_path):
    """AP-HP biosimilars: 700 M EUR is the value of the whole dynamic purchasing system (BOAMP 23-145155), repeated
    for Lilly France, Advanz Pharma, Arrow Génériques and Cevidra Healthcare. Caught by the repeated amount (four
    holders), not by the SAD technique alone."""
    holders = [("2833152", "10000000100011", "Lilly France"), ("2833232", "20000000200022", "Advanz Pharma"),
               ("2839097", "30000000300033", "Arrow Génériques"), ("202630973F", "40000000400044", "Cevidra Healthcare")]
    rows = [r(i, APHP_AGEPS, t, 700e6, BIOSIM, n, techniques=SAD) for i, t, n in holders]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality, reason FROM decp") == [("ceiling", "montant-partage")]


def test_one_order_under_a_sad_stays_declared(tmp_path):
    """The technique alone does not make a ceiling: CHRU de Tours / Stephanix 'marché spécifique relatif au SAD
    MAINTIM' (340 000 EUR) and the Pontault-Combault purchase of two vehicles are orders (read on a 30-row sample:
    4 of 30 SAD rows were orders, so the SAD-technique rule was removed)."""
    rows = [r("T1", "26370001000000", "10000000100011", 340_000.0,
              "Marché spécifique relatif au SAD MAINTIM 2020 portant sur la maintenance", "Stephanix", techniques=SAD),
            r("P1", "21770001000000", "20000000200022", 489_600.0, "Acquisition de 2 véhicules neufs", "Clement Bayard",
              techniques=SAD)]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality FROM decp") == [("declared",)]


def test_same_source_ids_that_are_not_copies_of_each_other_stay_two_contracts(tmp_path):
    """Commune du Tampon, denrées alimentaires, 400 000 EUR: ids 202418 and 202419 of one source are two lots.
    Ids that contain each other (2025044500 and 20250445, Département des Hauts-de-Seine) are one contract."""
    t = "10000000100011"
    rows = [r("202418", "21974000000000", t, 400_000.0, "Fourniture de denrées alimentaires", "Eleveurs"),
            r("202419", "21974000000000", t, 400_000.0, "Fourniture de denrées alimentaires", "Eleveurs"),
            r("2025044500", "22920001000000", t, 5.6e6, "Exploitation et maintenance", "Reolian", source="scrap_marches-publics.info"),
            r("20250445", "22920001000000", t, 5.6e6, "Exploitation et maintenance", "Reolian", source="aws_marches-publics.info")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT count(*) FROM decp WHERE montant = 400000") == [(2,)]
    assert get(con, "SELECT count(*) FROM decp WHERE montant = 5.6e6") == [(1,)]


def test_accord_cadre_title_does_not_catch_an_order_made_under_one(tmp_path):
    """'Les prestations ... s'inscrivent dans l'accord cadre' (Agence nationale pour la gestion des déchets
    radioactifs, 147 607 EUR) is an order."""
    rows = [r("O1", "21750001000000", "10000000100011", 147_607.0,
              "Les prestations à réaliser s'inscrivent dans l'accord cadre « Expertise »", "Bureau")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT quality FROM decp") == [("declared",)]


def test_same_title_and_amount_across_years_is_not_one_agreement(tmp_path):
    """Saint-Etienne Métropole, papier, 64 000 EUR in three different years for three holders: yearly tenders, not
    one shared maximum."""
    rows = [r(f"Y{k}", "24420001000000", f"{k}0000000{k}00055", 64_000.0, "Achat de papiers vierges",
              notified=D(2024 + k, 3, 1)) for k in (1, 2, 3)]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality FROM decp") == [("declared",)]


def test_same_amount_under_several_contracts_with_four_holders_is_a_shared_maximum(tmp_path):
    """DIR Ouest, accord-cadre of road maintenance published without nature: one contract per holder, each at the
    agreement's 150 M EUR. Four or more distinct holder companies on one amount: a shared maximum. The two AP-HP
    establishments (same SIREN) are one buyer."""
    objet = "Travaux d'entretien des chaussées sur le territoire de la direction"
    holders = [("20242024T0145200", "10000000100011"), ("20242024T0145900", "20000000200022"),
               ("20242024T0145400", "30000000300033"), ("20242024T0145700", "40000000400044")]
    rows = [r(i, "13000000000000", t, 150e6, objet, nature=None) for i, t in holders]
    rows += [r(f"B{k}", APHP_SIEGE if k % 2 else APHP_AGEPS, f"{k}0000000{k}00055", 700e6, BIOSIM, nature=None)
             for k in (1, 2, 3, 4)]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality, reason, n_titulaires FROM decp ORDER BY 3") == [
        ("ceiling", "montant-partage", 4)]
    assert get(con, "SELECT sum(contract_amount) FROM decp WHERE montant = 150e6")[0][0] == pytest.approx(150e6)
    assert get(con, "SELECT sum(contract_amount) FROM decp WHERE montant = 700e6")[0][0] == pytest.approx(700e6)


def test_one_company_under_two_establishments_is_one_holder(tmp_path):
    """Three SIRET of two companies on one amount are two holders, not three: not a shared maximum."""
    objet = "Maintenance des ascenseurs"
    rows = [r("M1", "13000000000000", "55208131700011", 90_000.0, objet, "Électricité de France"),
            r("M2", "13000000000000", "55208131700029", 90_000.0, objet, "Électricité de France"),
            r("M3", "13000000000000", "40000000400044", 90_000.0, objet, "Autre société")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality FROM decp") == [("declared",)]
    assert get(con, "SELECT DISTINCT doubt FROM decp") == [("meme-montant-plusieurs-titulaires",)]


def test_copy_without_holder_next_to_a_row_with_holder_is_dropped(tmp_path):
    """Grenoble-Alpes-Métropole, travaux de réhabilitation, 5 959 387 EUR: published twice the same day, the second
    time without holder. One row stays, the one with the holder, declared. Same for Alençon, Caussade, Sytral."""
    rows = []
    for k, (buyer, objet, montant) in enumerate([
            ("24380001800000", "Travaux de réhabilitation", 5_959_387.0), ("21610001000000", "AMO", 40_350.0),
            ("21820001000000", "Assurances", 70_218.07), ("25690001000000", "Marché T10", 8_206_529.20)]):
        rows.append(r(f"A{k}", buyer, "10000000100011", montant, objet, "Titulaire"))
        c = r(f"Z{k}", buyer, None, montant, objet)
        c["titulaire_id"] = None
        rows.append(c)
    con, stats = build(tmp_path, rows)
    assert get(con, "SELECT count(*), count(titulaire_id), min(quality), max(quality) FROM decp") == [
        (4, 4, "declared", "declared")]


def test_rows_without_any_holder_stay_declared_and_flagged_when_several_ids_agree(tmp_path):
    """No holder anywhere (Mérignac 'Lot n° 02 Séjour été' 50 000 EUR alone; Syaden three ids at 109.7 M EUR): kept as
    declared. Several ids with the same title, amount and day are not decided: flagged, not merged."""
    lone = r("L1", "20000000000000", None, 50_000.0, "Lot n° 02 Séjour été")
    twins = [r(i, "20000000000000", None, 109_709_000.0, "Fourniture et acheminement en électricité")
             for i in ("2024F0301", "2024F0302", "2024F0303")]
    for x in [lone, *twins]:
        x["titulaire_id"] = None
    con, _ = build(tmp_path, [lone, *twins])
    assert get(con, "SELECT id, quality, doubt FROM decp ORDER BY 1") == [
        ("2024F0301", "declared", "meme-montant-sans-titulaire"), ("2024F0302", "declared", "meme-montant-sans-titulaire"),
        ("2024F0303", "declared", "meme-montant-sans-titulaire"), ("L1", "declared", None)]


def test_two_holders_two_ids_same_day_is_flagged_not_excluded(tmp_path):
    """Val de Cher, 152 980 EUR for two holders under two ids: nothing in the data (procedure adaptée, no technique, no
    nature of agreement) says maximum or joint contract. Kept as declared, flagged."""
    objet = "Travaux de voirie"
    rows = [r("V1", "24410001000000", "10000000100011", 152_980.0, objet, procedure="Procédure adaptée"),
            r("V2", "24410001000000", "20000000200022", 152_980.0, objet, procedure="Procédure adaptée")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality, doubt FROM decp") == [("declared", "meme-montant-plusieurs-titulaires")]


def test_one_contract_published_twice_is_kept_once(tmp_path):
    """Région Grand Est, RN4 Saint-Dizier, Aximum: the same contract under 2026M00780 (one source) and 2026M007
    (another), same holder, title, amount and notification day. It counts once, as declared."""
    objet = "RN4 - Déviation de Saint Dizier : Équipements"
    rows = [r("2026M00780", "30000000000000", "58208178200000", 171_154_415.0, objet, "Aximum", source="scrap_marches-publics.info"),
            r("2026M007", "30000000000000", "58208178200000", 171_154_415.0, objet, "Aximum", source="aws_marches-publics.info")]
    con, stats = build(tmp_path, rows)
    assert get(con, "SELECT count(*), min(quality) FROM decp") == [(1, "declared")]
    assert stats["rowsUsed"] == 1 and stats["rows"] == 2


def test_same_holder_same_amount_on_another_day_is_another_contract(tmp_path):
    """A yearly renewal at the same price is not a duplicate: only the same notification day merges."""
    objet = "Nettoyage des locaux"
    rows = [r("N1", "30000000000000", "58208178200000", 120_000.0, objet, notified=D(2024, 3, 1)),
            r("N2", "30000000000000", "58208178200000", 120_000.0, objet, notified=D(2025, 3, 1))]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT DISTINCT quality FROM decp") == [("declared",)]


def test_accord_cadre_announced_by_its_title_is_a_ceiling_but_a_subsequent_order_is_not(tmp_path):
    """CWT France (BOAMP 24-87889: accord-cadre of travel agencies, 544 M EUR for two lots) is published with no
    nature and no technique. The Mutuelle des affaires étrangères' 'marché subséquent sur l'accord-cadre' stays an order."""
    rows = [r("2023S27331", "13001334500017", "69203692400000", 540e6,
              "L'accord-cadre a pour objet des prestations de services d'agence de voyages", "CWT France", nature=None),
            r("2915398", "12000601000074", "77566633200000", 900e6,
              "Marché subséquent sur l'accord-cadre MEAE_23036_DRH", "Mutuelle des affaires étrangères",
              techniques="Sans objet")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT id, quality, reason FROM decp ORDER BY 1") == [
        ("2023S27331", "ceiling", "accord-cadre"), ("2915398", "declared", None)]


def test_doubt_flags_keep_the_amount_and_carry_the_notice(tmp_path):
    """Kept in the totals, flagged. Montpellier Méditerranée Métropole / Urba Méditerranée: a 15-year waste concession
    (BOAMP 25-100567). Hospices civils de Lyon / LFB: 460 M EUR confirmed by BOAMP 25-48607. A 40 M EUR contract: no flag."""
    rows = [r("2025M4D0069DE", "24340001700022", "99240892200000", 618_939_393.0,
              "DSP traitement des déchets ménagers et assimilés", "Urba Méditerranée", anomalie="suspect"),
            r("2716348", "26690027300019", "49137116700000", 460_257_600.0, "Médicaments dérivés du sang",
              "LFB Biomedicaments"),
            r("2025X", "26690027300019", "49137116700000", 40e6, "Médicaments", "LFB Biomedicaments"),
            r("2025Y", "24340001700022", "88888888800000", 30e6, "Concession de service public de transports",
              "Opali")]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT id, quality, doubt, notice_id FROM decp ORDER BY 1") == [
        ("2025M4D0069DE", "declared", "atypique-consolidation", "25-100567"),
        ("2025X", "declared", None, None),
        ("2025Y", "declared", "concession", None),
        ("2716348", "declared", "montant-eleve", "25-48607")]
    con.execute("CREATE TABLE scope AS SELECT '992408922' AS siren")
    d = companies.company_doubts(con)
    assert d["992408922"].label == "montant jugé atypique, 1 seul contrat, à vérifier"
    assert d["992408922"].notice.url.endswith("idweb:25-100567")
    assert "491371167" in d and d["491371167"].share > 0.9


def test_buyers_ranking_by_legal_entity_keeps_the_establishments(tmp_path):
    """Assistance Publique Hôpitaux de Paris appears under its head office and its purchasing agency, one SIREN."""
    rows = [r("1", APHP_SIEGE, "10000000100011", 30e6, "Médicaments A", "X"),
            r("2", APHP_AGEPS, "20000000200022", 20e6, "Médicaments B", "Y"),
            r("3", "30000000000000", "10000000100011", 40e6, "Travaux", "X")]
    rows[0]["acheteur_nom"] = "Assistance Publique Hôpitaux de Paris"
    rows[1]["acheteur_nom"] = "Assistance Publique Hôpitaux de Paris (Agence Générale Équipements Produits Santé - Ageps)"
    con, _ = build(tmp_path, rows)
    top = top_buyers_by_siren(con)
    assert [(t.siren, t.name, t.total, t.contracts) for t in top] == [
        ("267500452", "Assistance Publique Hôpitaux de Paris", 50e6, 2), ("300000000", "Acheteur 0", 40e6, 1)]
    assert [(e.siret, e.total) for e in top[0].establishments] == [(APHP_SIEGE, 30e6), (APHP_AGEPS, 20e6)]


def test_cross_id_copies_of_a_joint_contract_are_not_a_shared_maximum(tmp_path):
    """Eau47, station d'épuration de Croquelardit, 2 802 277 EUR: three companies in a groupement solidaire, published
    under the contract's id and again under copy ids. The members of one joint contract: 'plusieurs-titulaires'
    like the original, never 'montant-partage'."""
    objet = "STEP de Croquelardit"
    rows = [r("2021024-2020", "25470001000000", t, 2_802_277.0, objet, grouping="Solidaire")
            for t in ("10000000100011", "20000000200022", "30000000300033")]
    rows += [r("2021024-202002", "25470001000000", t, 2_802_277.0, objet)
             for t in ("10000000100011", "20000000200022", "30000000300033")]
    con, _ = build(tmp_path, rows)
    assert {x[0] for x in get(con, "SELECT DISTINCT reason FROM decp")} == {"plusieurs-titulaires"}


def test_three_holders_on_one_amount_under_a_procedure_adaptee_is_only_flagged(tmp_path):
    """Commune de Romans-sur-Isère, étude de programmation, 169 950 EUR for three people, and Commune de Lyon, extension
    of a school (Martel companies, Paillas): under a procédure adaptée equal amounts read as a team or equal lots, not as
    a maximum. Kept as declared, flagged. Four under an appel d'offres ouvert are a shared maximum (three are flagged: Cantal, Ariège, Préfecture Grand Est read as joint teams)."""
    objet = "Étude de programmation"
    rows = [r(f"R{k}", "21260001000000", f"{k}0000000{k}00055", 169_950.0, objet, procedure="Procédure adaptée")
            for k in (1, 2, 3)]
    rows += [r(f"S{k}", "21260001000000", f"{k}0000000{k}00066", 7_000_000.0, "Peinture-sols", procedure="Appel d'offres ouvert")
             for k in (1, 2, 3, 4)]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT montant, quality, reason, doubt FROM decp GROUP BY ALL ORDER BY 1") == [
        (169_950.0, "declared", None, "meme-montant-plusieurs-titulaires"),
        (7_000_000.0, "ceiling", "montant-partage", None)]


def test_agreement_with_a_multi_holder_id_is_a_joint_contract_not_a_shared_maximum(tmp_path):
    """Département de l'Ariège (adduction Touyre/Montbel, 9 999 799 EUR) and Commune de Bergerac (concours de maîtrise
    d'oeuvre): one id carries several holders (a team), other ids repeat the amount. Not 'montant-partage'."""
    objet = "Conduite d'adduction"
    rows = [r("A1", "20090001000000", t, 9_999_799.0, objet, procedure="Appel d'offres ouvert")
            for t in ("10000000100011", "20000000200022")]
    rows += [r("A2", "20090001000000", t, 9_999_799.0, objet, procedure="Appel d'offres ouvert")
             for t in ("30000000300033", "40000000400044")]
    con, _ = build(tmp_path, rows)
    assert {x[0] for x in get(con, "SELECT DISTINCT reason FROM decp")} == {"plusieurs-titulaires"}


def test_same_title_and_amount_as_an_accord_cadre_of_another_year_is_its_repeated_maximum(tmp_path):
    """AP-HP biosimilars again: the 2023 contracts are accords-cadres by their nature, Organon (2024), Lilly (2025) and a
    holder with another amount repeat the title (BOAMP 23-145155). Same title and same 700 M EUR as an accord-cadre:
    the framework's maximum. Another amount stays declared."""
    rows = [r("F1", APHP_SIEGE, "10000000100011", 700e6, BIOSIM, "Roche", nature="Accord-cadre", notified=D(2023, 11, 22)),
            r("F2", APHP_SIEGE, "20000000200022", 700e6, BIOSIM, "Sandoz", nature="Accord-cadre", notified=D(2023, 11, 22)),
            r("F3", APHP_SIEGE, "30000000300033", 700e6, BIOSIM, "Organon France", nature=None, notified=D(2024, 3, 14)),
            r("F4", APHP_AGEPS, "40000000400044", 700e6, BIOSIM, "Lilly France", notified=D(2025, 11, 6)),
            r("F5", APHP_AGEPS, "50000000500055", 5e6, BIOSIM, "Autre montant", notified=D(2025, 11, 6))]
    con, _ = build(tmp_path, rows)
    assert get(con, "SELECT id, quality, reason FROM decp ORDER BY 1") == [
        ("F1", "ceiling", "accord-cadre"), ("F2", "ceiling", "accord-cadre"),
        ("F3", "ceiling", "montant-d-un-accord-cadre"), ("F4", "ceiling", "montant-d-un-accord-cadre"),
        ("F5", "declared", None)]


def test_a_trailing_or_double_blank_does_not_make_two_titles(tmp_path):
    """Cevidra's row carried « ... BIOSIMILAIRES » plus a trailing blank: it escaped the rule that caught the other holders."""
    holders = [("2833152", "10000000100011", BIOSIM), ("2833232", "20000000200022", BIOSIM), ("2839097", "30000000300033", BIOSIM),
               ("202630973F", "40000000400044", BIOSIM.replace(" ", "\u00a0 ", 1) + " ")]
    con, _ = build(tmp_path, [r(i, APHP_AGEPS, t, 700e6, o) for i, t, o in holders])
    assert get(con, "SELECT DISTINCT objet FROM decp") == [(BIOSIM,)]
    assert get(con, "SELECT count(*) FROM decp WHERE quality = 'declared'") == [(0,)]
