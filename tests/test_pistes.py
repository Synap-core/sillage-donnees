"""The lead rules: every file is valid, no accusing word, a lead is a stable situation with its proof, a missing table is not « nothing »."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sillage import check, maison, pistes

S = pa.string()
ORG = pa.schema([("siren", S), ("nom", S), ("departement", S), ("acheteur", pa.bool_()), ("titulaire", pa.bool_()), ("commune", pa.bool_()),
                 ("beneficiaire_aide", pa.bool_()), ("representant_interets", pa.bool_()), ("mots", S)])
ARGENT = pa.schema([("payeur_siren", S), ("payeur_nom", S), ("receveur_siren", S), ("annee", pa.int16()), ("titre", S), ("nature", S),
                    ("domaine", S), ("departement", S), ("source", S), ("lignes", pa.int64()), ("montant_fiable", pa.float64()),
                    ("lignes_non_additionnees", pa.int64()), ("montant_montre_max", pa.float64())])
PROP = pa.schema([(c, S) for c in maison.PROPRIETE_COLUMNS])
CONTROL = {c: None for c in maison.PROPRIETE_COLUMNS} | {"relation": "directe", "source": "gleif"}  # a row of accounting control (GLEIF)
DIRECTION = {c: None for c in maison.PROPRIETE_COLUMNS} | {"relation": "dirigee-par", "source": "annuaire", "qualite": "Président"}  # a row of direction
TODAY = dt.date(2026, 12, 28)
ADDR = {"decp": "https://decp.test", "ademe": "https://ademe.test", "ofgl": "https://ofgl.test"}


def org(siren, nom):
    return {"siren": siren, "nom": nom, "departement": None, "acheteur": False, "titulaire": False, "commune": False, "beneficiaire_aide": False,
            "representant_interets": False, "mots": nom.lower()}


def money(payeur, receveur, annee, lignes, fiable, *, titre="contrat", domaine="45", source="decp", non_add=0, nom=None):
    return {"payeur_siren": payeur, "payeur_nom": nom, "receveur_siren": receveur, "annee": annee, "titre": titre, "nature": "montant-de-contrat",
            "domaine": domaine, "departement": "33", "source": source, "lignes": lignes, "montant_fiable": fiable, "lignes_non_additionnees": non_add,
            "montant_montre_max": None}


def folder(tmp_path: Path, argent=(), organisations=(), lieux=(), propriete=None) -> Path:
    """The tables of a house, as the rules read them (Parquet files in a folder)."""
    pq.write_table(pa.Table.from_pylist(list(organisations), schema=ORG), tmp_path / "organisations.parquet")
    pq.write_table(pa.Table.from_pylist(list(argent), schema=ARGENT), tmp_path / "argent.parquet")
    pq.write_table(pa.Table.from_pylist(list(lieux), schema=maison.LIEUX_SCHEMA), tmp_path / "lieux.parquet")
    if propriete is not None:
        pq.write_table(pa.Table.from_pylist(propriete, schema=PROP), tmp_path / "propriete.parquet")
    return tmp_path


def rule(name):
    return next(r for r in pistes.load_rules() if r.id == name)


def test_every_rule_file_is_valid_and_each_threshold_says_where_it_comes_from():
    rules = pistes.load_rules()
    assert len(rules) >= 4
    for r in rules:
        assert r.explications, r.id
        assert all(s["origine"].strip() for s in r.seuils.values()), r.id
        assert (pistes.RULES_DIR / f"{r.id}.toml").exists()


def test_the_accusing_words_are_the_ones_of_the_check_and_more():
    assert pistes.FORBIDDEN_WORDS.pattern == check.FORBIDDEN_WORDS.pattern
    for word in ("fraude", "corruption", "suspect", "favoritisme", "collusion", "note de risque", "score"):
        assert pistes.FORBIDDEN_WORDS.search(word) or pistes.ACCUSING.search(word), word


BASE = """id = "essai-regle"
titre = "Essai"
cherche = "Une situation d'essai."
explications = ["Une explication ordinaire."]
phrase = "Phrase {x}."
sql = "SELECT 'a' AS cle, NULL::VARCHAR AS siren, NULL::VARCHAR AS lieu, $s AS x"
preuves = "SELECT cle, '{}' AS ligne, 'https://x.test' AS adresse FROM pistes"
[seuils.s]
valeur = 3
origine = "choix d'essai"
"""


def test_a_rule_is_refused_with_an_accusing_word_a_threshold_without_origin_or_sql_that_writes():
    assert pistes.parse(BASE).id == "essai-regle"
    for bad, why in ((BASE.replace("Une situation d'essai.", "Une fraude."), "accusing"), (BASE.replace('origine = "choix d\'essai"', ""), "origine"),
                     (BASE.replace("SELECT 'a'", "DROP TABLE argent; SELECT 'a'"), "only reads"), (BASE.replace("$s AS x", "$zz AS x"), "not a threshold"),
                     (BASE.replace("[seuils.s]", 'besoin = ["inconnue"]\n[seuils.s]'), "unknown table")):
        with pytest.raises(pistes.RuleError, match=why):
            pistes.parse(bad)
    with pytest.raises(pistes.RuleError, match="named after"):
        pistes.parse(BASE, Path("autre-nom.toml"))


def test_a_sentence_with_an_accusing_word_stops_the_run(tmp_path):
    r = pistes.parse(BASE.replace("$s AS x", "'une fraude' AS x"))
    with pytest.raises(pistes.RuleError, match="accusing word in the sentence"):
        pistes.run(folder(tmp_path), [r], {}, TODAY)


def test_a_rule_that_returns_far_too_many_situations_fails_it_is_not_cut(tmp_path):
    r = pistes.parse(BASE.replace("SELECT 'a' AS cle,", "SELECT i::VARCHAR AS cle,").replace("$s AS x", "$s AS x FROM range(6000) t(i)"))
    leads, reports = pistes.run(folder(tmp_path), [r], {}, TODAY)
    assert leads == [] and reports[0]["statut"] == "trop large"


def test_a_rule_whose_table_is_missing_is_not_evaluated_which_is_not_nothing(tmp_path):
    leads, reports = pistes.run(folder(tmp_path), [rule("meme-groupe-chez-un-acheteur")], ADDR, TODAY)
    assert leads == [] and reports == [{"regle": "meme-groupe-chez-un-acheteur", "statut": "non evaluee", "pourquoi": "table absente : propriete", "nombre": None}]


# One buyer places 97 % of a domain at a supplier it used on 20 contracts over two years; another placed 99 % at one single big contract.
DEPENDANCE = ([money("100000001", "300000001", 2024, 10, 4_000_000.0), money("100000001", "300000001", 2025, 10, 4_000_000.0)]
              + [money("100000001", f"30000001{i}", 2024, 1, 50_000.0) for i in range(4)]
              + [money("100000002", "300000001", 2025, 1, 9_000_000.0)] + [money("100000002", f"30000002{i}", 2025, 20, 10_000.0) for i in range(4)])


def test_a_dependence_is_a_situation_with_its_arithmetic_proof_and_explanations(tmp_path):
    f = folder(tmp_path, DEPENDANCE, [org("100000001", "Ville de Liège-sur-Mer"), org("300000001", "Alpha Bâtiment")])
    leads, reports = pistes.run(f, [rule("dependance-fournisseur")], ADDR, TODAY)
    assert [r["nombre"] for r in reports] == [1]  # the buyer with ONE big contract is not a dependence
    lead = leads[0]
    assert lead["siren"] == "100000001" and re.fullmatch(r"dependance-fournisseur-[0-9a-f]{12}", lead["id"])
    assert "Ville de Liège-sur-Mer" in lead["phrase"] and "Alpha Bâtiment" in lead["phrase"] and "98" in lead["phrase"]
    assert lead["calcul"]["part"] == pytest.approx(8_000_000 / 8_200_000) and lead["calcul"]["fournisseurs"] == 5
    assert {p["ligne"]["annee"] for p in lead["preuves"]} == {2024, 2025}
    assert all(p["adresse"] == "https://decp.test" for p in lead["preuves"]) and lead["explications"] and lead["seuils"]["part_min"] == 0.9
    assert not pistes.ACCUSING.search(lead["phrase"]) and not pistes.FORBIDDEN_WORDS.search(lead["phrase"])


def test_a_lead_keeps_its_identifier_from_one_week_to_the_next_and_is_new_once(tmp_path):
    f = folder(tmp_path, DEPENDANCE, [org("100000001", "Ville de Liège-sur-Mer"), org("300000001", "Alpha Bâtiment")])
    first = pistes.run(f, [rule("dependance-fournisseur")], ADDR, TODAY)[0]
    again = pistes.run(f, [rule("dependance-fournisseur")], ADDR, TODAY + dt.timedelta(days=7))[0]
    assert [x["id"] for x in first] == [x["id"] for x in again]
    seen = pistes.mark_new(first, {}, TODAY)
    assert first[0]["nouvelle"] is True and first[0]["vue_depuis"] == TODAY.isoformat()
    pistes.mark_new(again, seen, TODAY + dt.timedelta(days=7))
    assert again[0]["nouvelle"] is False and again[0]["vue_depuis"] == TODAY.isoformat()




def test_a_group_with_three_companies_at_one_buyer_is_a_situation_with_its_mother_and_country(tmp_path):
    rows = [money("100000003", h, 2025, 2, 1_000_000.0) for h in ("300000001", "300000002", "300000003")] + [money("100000003", "300000004", 2025, 2, 1_000_000.0)]
    prop = [CONTROL | {"siren": h, "mere_siren": "900000001", "mere_nom": "Mère SA", "mere_pays": "DE", "date": "2026-12-01"}
            for h in ("300000001", "300000002", "300000003")]
    f = folder(tmp_path, rows, [org("100000003", "Acheteur Trois")], propriete=prop)
    leads, _ = pistes.run(f, [rule("meme-groupe-chez-un-acheteur")], ADDR, TODAY)
    assert len(leads) == 1 and "Mère SA" in leads[0]["phrase"] and "(DE)" in leads[0]["phrase"] and leads[0]["calcul"]["societes"] == 3
    assert len(leads[0]["preuves"]) == 3


def test_a_company_that_only_directs_is_not_a_group_mother_and_has_its_own_view(tmp_path):
    rows = [money("100000003", h, 2025, 2, 1_000_000.0) for h in ("300000001", "300000002", "300000003")]
    prop = [DIRECTION | {"siren": h, "mere_siren": "900000001", "mere_nom": "Dirigeante SA", "mere_pays": "FR", "date": "2026-12-01"}
            for h in ("300000001", "300000002", "300000003")]
    f = folder(tmp_path, rows, [org("100000003", "Acheteur Trois")], propriete=prop)
    con = duckdb.connect()
    pistes.attach(con, f, ADDR)
    assert con.execute("SELECT count(*) FROM groupes").fetchone()[0] == 0  # direction is not control
    assert con.execute("SELECT count(*) FROM directions WHERE dirigeant = '900000001' AND qualite = 'Président'").fetchone()[0] == 3
    leads, _ = pistes.run(f, [rule("meme-groupe-chez-un-acheteur")], ADDR, TODAY)
    assert leads == []
    # both kinds for one company: each view keeps only its own
    both = prop[:1] + [CONTROL | {"siren": "300000001", "mere_siren": "900000002", "mere_nom": "Mère SA", "mere_pays": "DE"}]
    con2 = duckdb.connect()
    (tmp_path / "both").mkdir()
    pistes.attach(con2, folder(tmp_path / "both", rows, [org("100000003", "A")], propriete=both), ADDR)
    assert con2.execute("SELECT groupe FROM groupes").fetchall() == [("900000002",)]
    assert con2.execute("SELECT dirigeant FROM directions").fetchall() == [("900000001",)]


def test_aids_and_contracts_at_a_company_with_a_foreign_mother_only(tmp_path):
    rows = [money("100000003", h, 2025, 5, 12_000_000.0) for h in ("300000001", "300000002")]
    rows += [money(None, h, 2025, 1, 1_000_000.0, titre="aide", domaine=None, source="ademe", nom="ADEME") for h in ("300000001", "300000002")]
    prop = [CONTROL | {"siren": "300000001", "mere_siren": "900000001", "mere_nom": "Mère US", "mere_pays": "US"},
            CONTROL | {"siren": "300000002", "mere_siren": "900000002", "mere_nom": "Mère FR", "mere_pays": "FR"}]
    f = folder(tmp_path, rows, [org("300000001", "Alpha"), org("300000002", "Beta")], propriete=prop)
    leads, _ = pistes.run(f, [rule("aides-et-contrats")], ADDR, TODAY)
    assert [x["siren"] for x in leads] == ["300000001"] and "US" in leads[0]["phrase"]
    assert {p["ligne"]["titre"] for p in leads[0]["preuves"]} == {"aide", "contrat"}
    assert {p["adresse"] for p in leads[0]["preuves"]} == {"https://decp.test", "https://ademe.test"}


def commune(i, spent2024, spent2025, population=1000):
    base = {"departement": "33", "population": population, "depenses": spent2025, "equipement": 0, "personnel": 0, "dette": 0, "strate": "3",
            "siren": None, "epci_siren": None, "epci_nom": None, "fusion": False}
    return [base | {"code": f"33{i:03d}", "nom": f"Commune {i}", "annee": 2024, "fonctionnement": spent2024},
            base | {"code": f"33{i:03d}", "nom": f"Commune {i}", "annee": 2025, "fonctionnement": spent2025}]


def test_a_commune_whose_current_spending_per_head_moves_far_more_than_its_size_class_is_a_situation(tmp_path):
    lieux = [r for i in range(30) for r in commune(i, 1_000_000 + 1000 * i, round((1_000_000 + 1000 * i) * (1 + (i % 7 - 3) * 0.01)))]
    lieux += commune(99, 1_000_000, 3_000_000)  # three times last year's per-head figure, in a class where nobody moves by more than 3 %
    f = folder(tmp_path, lieux=lieux)
    leads, _ = pistes.run(f, [rule("depenses-commune-par-habitant")], ADDR, TODAY)
    assert [x["lieu"] for x in leads] == ["33099"] and "3,0" in leads[0]["phrase"] and len(leads[0]["preuves"]) == 2
    # a commune that merged, or whose population doubled, is a different territory: never compared
    merged = [dict(r, fusion=True) if r["code"] == "33099" else r for r in lieux]
    (tmp_path / "merged").mkdir()
    assert pistes.run(folder(tmp_path / "merged", lieux=merged), [rule("depenses-commune-par-habitant")], ADDR, TODAY)[0] == []


def test_the_leads_never_leave_through_the_public_commands():
    cli = (Path(__file__).resolve().parents[1] / "src" / "sillage" / "cli.py").read_text()
    publish_section = cli.split('args.cmd == "publish-maison"')[1].split('args.cmd == "pistes"')[0]
    assert "pistes" not in publish_section
