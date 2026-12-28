"""EU aids (contract v4): TAM parsing, the FTS France filter, de-duplication against ADEME, natures never summed."""

from __future__ import annotations

import csv
import gzip
import io
import json
import typing

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sillage import check, cli, models, probe, runlog
from sillage import warehouse as w
from sillage.aggregates import companies
from sillage.collectors import eu_fts, eu_tam
from sillage.config import connect

S1, S2 = "552081317", "850415290"
TAM_HEADER = ["Country", *w.TAM_COLS]


@pytest.mark.parametrize("raw, parsed", [
    ("907756", (907756.0, None, None)),
    ("1243800.5", (1243800.5, None, None)),
    ("500,000 - 1,000,000", (None, 500000.0, 1000000.0)),
    ("> 1,000,000 - 2,000,000", (None, 1000000.0, 2000000.0)),
    ("> 30,000,000", (None, 30000000.0, None)),
    ("30,000,000 and more", (None, 30000000.0, None)),
    ("", (None, None, None)),
    (None, (None, None, None)),
])
def test_parse_tam_amount(raw, parsed):
    assert w.parse_tam_amount(raw) == parsed


@pytest.mark.parametrize("instrument, nature", [
    ("Direct grant", "montant-attribue"),
    ("Direct grant/ Interest rate subsidy", "montant-attribue"),
    ("Loan/ Repayable advances", "equivalent-subvention"),
    ("Guarantee", "equivalent-subvention"),
    ("Tax advantage or tax exemption", "avantage-fiscal"),
    ("Reduction of social security contributions", "avantage-fiscal"),
    ("Other", "equivalent-subvention"),
])
def test_tam_nature(instrument, nature):
    assert w.tam_nature(instrument) == nature


def test_natures_mirror_the_contract():
    assert set(w.NATURES) == set(typing.get_args(models.AidNature))
    assert set(w.AID_SOURCES) == set(typing.get_args(models.AidKind))
    assert set(w.AID_SOURCES.values()) <= set(typing.get_args(models.SourceId))


def _tam_csv(rows: list[dict]) -> bytes:
    out = io.StringIO()
    wr = csv.DictWriter(out, fieldnames=TAM_HEADER)
    wr.writeheader()
    for r in rows:
        wr.writerow({k: r.get(k, "") for k in TAM_HEADER})
    return ("﻿" + out.getvalue()).encode()


def _tam(ref, nid, instrument, aid, date, measure="Régime cadre RDI", nominal=""):
    return {"Ref-no.": ref, "National ID": nid, "Name of the beneficiary": "X", "Aid Measure Title": measure,
            "Aid Instrument": instrument, "Aid element, expressed as full amount": aid,
            "Nominal Amount, expressed as full amount": nominal, "Date of granting": date,
            "Granting Authority Name": "Ministère", "Country": "France", "Currency": "EUR"}


TAM_S1 = [
    _tam("TM-1", S1, "Direct grant", "100000", "02/01/2025"),                       # = ADEME row (same date)
    _tam("TM-2", S1, "Direct grant", "50000", "15/06/2021", measure="Régime d'aides de l'ADEME"),  # = ADEME (scheme)
    _tam("TM-3", S1, "Direct grant", "70005", "01/03/2024"),                        # 5 € off: not the ADEME aid
    _tam("TM-4", S1, "Loan/ Repayable advances", "242849", "08/07/2022", nominal="1243800"),
    _tam("TM-5", S1, "Tax advantage or tax exemption", "500,000 - 1,000,000", "03/05/2018"),
    _tam("TM-6", S1, "Tax advantage or tax exemption", "> 1,000,000 - 2,000,000", "02/05/2019"),
    _tam("TM-7", "999999999", "Direct grant", "1", "01/01/2020"),                   # not the SIREN asked
]


@pytest.fixture
def tam_folder(tmp_path):
    def fetch(siren):
        return _tam_csv(TAM_S1 if siren == S1 else [])
    sleeps = []
    m = eu_tam.run([S1, S2], tmp_path / "tam", scope_from="test", fetch=fetch, sleep=sleeps.append)
    return tmp_path / "tam", m


def test_tam_run_manifest_and_resume(tam_folder):
    folder, m = tam_folder
    assert m.extra["complete"] and m.rows == len(TAM_S1) and m.extra["sirensWithRows"] == 1
    assert m.extra["files"][S2][1] == 0
    calls = []
    m2 = eu_tam.run([S1, S2], folder, fetch=lambda s: calls.append(s) or b"", sleep=lambda s: None)
    assert calls == [] and m2.sha256 == m.sha256  # resumed: nothing asked again, same snapshot digest
    m3 = eu_tam.run([S2, "383474814"], folder, fetch=lambda s: calls.append(s) or _tam_csv([]), sleep=lambda s: None)
    assert calls == ["383474814"] and m3.extra["sirensAsked"] == 3 and m3.extra["complete"]  # scope grew: only the new one
    assert json.loads((folder / "manifest.json").read_text())["extra"]["complete"]


def test_tam_refuses_a_non_csv_export(tmp_path):
    def blocked(_):
        raise eu_tam.TamError("export is not a CSV")
    m = eu_tam.run([S1], tmp_path / "t", fetch=blocked, sleep=lambda s: None)
    assert not m.extra["complete"] and S1 in m.extra["errors"] and not (tmp_path / "t" / "sirens" / f"{S1}.csv").exists()


@pytest.fixture
def aids_con(tmp_path, tam_folder):
    folder, m = tam_folder
    dm = tmp_path / "dm.parquet"
    pq.write_table(pa.Table.from_pylist([
        {"identifiant_beneficiaire": S1, "nom_beneficiaire": "X", "autorite": "DGE", "operateur": None,
         "instrument_aide": "Prêt", "secteur_aide": "Industrie", "date_octroi": "2026-02-01", "montant_esb": 1000.0},
    ]), dm)
    ademe = tmp_path / "ademe.csv"
    ademe.write_text("Nom de l attribuant,idBeneficiaire,dateConvention,objet,montant,nomBeneficiaire\n"
                     f"ADEME,{S1}00011,2025-01-02,Chaleur renouvelable,100000.4,X\n"
                     f"ADEME,{S1}00011,2021-09-30,Études,50000,X\n"
                     f"ADEME,{S1}00011,2024-03-01,Autre,70000,X\n")
    jaune = tmp_path / "j.parquet"
    pq.write_table(pa.Table.from_pylist([{"siren": S1, "denomination": "X", "programme": "176",
                                          "objet_2023": "Fonctionnement", "montant": 2_000.0}]), jaune)
    fts = tmp_path / "fts"
    fts.mkdir()
    _fts_gz(fts / "fts_fr_2023.csv.gz")
    con = connect()
    w.load_aids(con, dm, ademe, jaune)
    w.load_tam(con, folder / "sirens", m.extra["files"])
    w.load_fts(con, str(fts / "fts_fr_*.csv.gz"))
    stats = w.load_eu_aids(con)
    return con, stats


FTS_HEADER = ["Year", "Reference (Budget)", "Name of beneficiary", "Main registration number of beneficiary",
              "VAT number of beneficiary", "Beneficiary country", "Beneficiary’s contracted amount (EUR)",
              "Beneficiary’s estimated contracted amount (EUR)", "Commitment  total amount (EUR) (A+B)",
              "Subject of grant or contract", "Responsible department", "Programme name", "Type of contract*"]
FTS_ROWS = [
    ["2023", "G1", "X", "N/A", f"FR40{S1}", "France", "57,531.11", "57,531.11", "161,978.00", "101 - P", "EACEA",
     "Erasmus+", "Action Grant"],
    ["2023", "G2", "X", "N/A", f"FR40{S1}", "France", "0.00", "12,000.00", "3,936,000.00", "102 - Q", "REA",
     "Horizon Europe", "Action Grant"],                      # own share 0: the estimated share, never the total
    ["2023", "G3", "Y", f"{S2}00012", "", "France", "1,000.00", "", "1,000.00", "103", "DG X", "LIFE",
     "Operating Grant"],                                     # SIREN from the registration number (checksum ok)
    ["2023", "G4", "Z", "123456789", "", "France", "1,000.00", "", "1,000.00", "104", "DG X", "LIFE",
     "Action Grant"],                                        # 9 digits failing the SIREN checksum: no SIREN
    ["2023", "C1", "X", "N/A", f"FR40{S1}", "France", "80,000.00", "", "80,000.00", "IT", "DIGIT", "Admin",
     "IT: Operational Support & Maintenance"],              # an EU contract: never an aid
    ["2023", "O1", "X", "N/A", f"FR40{S1}", "France", "9,000.00", "", "9,000.00", "-", "DG X", "Admin", "-"],
    ["2023", "G5", "Y", f"{S2}00012", "", "France", "999,999.99", "", "999,999.99", "105", "CINEA", "LIFE",
     "Action Grant"],                                        # a call ceiling, not a DECP-style placeholder
]


def _fts_gz(path):
    with gzip.open(path, "wt", encoding="utf-8", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(FTS_HEADER)
        wr.writerows(FTS_ROWS)
        wr.writerow(FTS_ROWS[0])  # an identical line repeated in the file counts once


def test_fts_filter_stream_keeps_france_only():
    src = io.StringIO()
    wr = csv.writer(src)
    wr.writerow(["﻿Year", "Name of beneficiary", "VAT number of beneficiary", "Beneficiary country"])
    wr.writerow(["2023", "A", "FR40552081317", "France"])
    wr.writerow(["2023", "B", "DE123", "Germany"])
    wr.writerow(["2023", "C, \"multi\nline\"", "FR11111111111", "Belgium"])
    out = io.StringIO()
    counts = eu_fts.filter_stream(io.StringIO(src.getvalue()), out)
    rows = list(csv.reader(io.StringIO(out.getvalue())))
    assert rows[0][0] == "Year" and [r[1] for r in rows[1:]] == ["A"]
    assert counts == {"rowsUpstream": 3, "rowsKept": 1, "shortRows": 0, "frVatOtherCountry": 1, "columns": 4}


def test_fts_sirens_types_and_amounts(aids_con):
    con, _ = aids_con
    got = dict((r[0], r[1:]) for r in con.execute(
        'SELECT "Reference (Budget)", siren, siren_from, fts_type, amount FROM eu_fts').fetchall())
    assert got["G1"] == (S1, "tva", "subvention", 57531.11)
    assert got["G2"] == (S1, "tva", "subvention", 12000.0)
    assert got["G3"] == (S2, "immatriculation", "subvention", 1000.0)
    assert got["G4"][0] is None
    assert got["C1"][2] == "marche" and got["O1"][2] == "autre"
    assert con.execute("SELECT count(*) FROM eu_fts").fetchall()[0][0] == len(FTS_ROWS)
    ue = con.execute("SELECT ref, source_year, nature FROM aids WHERE kind = 'subvention-ue' ORDER BY ref").fetchall()
    assert ue == [("G1", 2023, "montant-attribue"), ("G2", 2023, "montant-attribue"), ("G3", 2023, "montant-attribue"),
                  ("G5", 2023, "montant-attribue")]
    assert con.execute("SELECT quality FROM aids WHERE ref = 'G5'").fetchall() == [("declared",)]
    assert con.execute("SELECT count(*) FROM eu_contracts").fetchall()[0][0] == 1


def test_tam_rows_national_id_and_dedup_with_ademe(aids_con):
    con, stats = aids_con
    assert stats["tamMismatch"] == 1
    tam = {r[0]: r[1:] for r in con.execute(
        "SELECT ref, nature, amount, amount_low, amount_high, quality, reason FROM aids WHERE kind = 'aide-etat'"
    ).fetchall()}
    # TM-1 (same date, 0.40 € apart) and TM-2 (ADEME scheme title) are the ADEME aids: kept once, as ADEME
    assert sorted(tam) == ["TM-3", "TM-4", "TM-5", "TM-6"] and stats["dedup"] == 2
    assert tam["TM-4"][:2] == ("equivalent-subvention", 242849.0)
    assert tam["TM-5"] == ("avantage-fiscal", None, 500000.0, 1000000.0, "declared", "fourchette")
    marked = con.execute("SELECT also_ref, also_in FROM aids WHERE kind = 'ademe' ORDER BY date").fetchall()
    assert marked == [("TM-2", ["eu-tam"]), (None, []), ("TM-1", ["eu-tam"])]
    assert sorted(r[0] for r in con.execute("SELECT ref FROM aids_duplicates").fetchall()) == ["TM-1", "TM-2"]


def test_identical_rows_pair_one_to_one(tmp_path):
    con = connect()
    w.quality.install(con)
    con.execute(f"CREATE TABLE aids ({w.AIDS_COLUMNS}, reason VARCHAR, quality VARCHAR, also_in VARCHAR[], also_ref VARCHAR)")
    for kind, ref in (("ademe", None), ("ademe", None), ("aide-etat", "TM-A"), ("aide-etat", "TM-B")):
        con.execute("INSERT INTO aids (kind, siren, grantor, object, date, amount, nature, ref, also_in) VALUES "
                    "(?, ?, 'G', 'O', DATE '2024-01-01', 1000, 'montant-attribue', ?, [])", [kind, S1, ref])
    assert w.dedup_tam_ademe(con) == 2
    assert con.execute("SELECT count(*) FROM aids WHERE kind = 'aide-etat'").fetchall()[0][0] == 0
    assert con.execute("SELECT count(DISTINCT also_ref) FROM aids WHERE kind = 'ademe'").fetchall()[0][0] == 2


def _refs():
    ref = models.SourceRef(source="ademe", label="x", publisher="p", date="2026-11-03")
    return {k: ref.model_copy(update={"source": sid}) for k, sid in w.AID_SOURCES.items()}


def test_company_aids_never_sum_natures(aids_con):
    con, _ = aids_con
    a = companies.company_aids(con, S1, _refs())
    # montant-attribue only: ADEME 100000.4 + 50000 + 70000, jaune 2000, TAM TM-3 70005, FTS 57531.11 + 12000
    assert a.total == pytest.approx(100000.4 + 50000 + 70000 + 2000 + 70005 + 57531.11 + 12000)
    nat = {n.nature: n for n in a.byNature}
    assert set(nat) == {"montant-attribue", "equivalent-subvention", "avantage-fiscal", "esb-minimis"}
    assert nat["equivalent-subvention"].total == 242849.0
    assert nat["esb-minimis"].total == 1000.0
    # the two ranged tax advantages are counted, never summed (no low/high total anywhere)
    assert (nat["avantage-fiscal"].total, nat["avantage-fiscal"].count, nat["avantage-fiscal"].ranged) == (0, 2, 2)
    assert nat["montant-attribue"].label == "Montant attribué"
    assert a.count == sum(n.count for n in a.byNature) == sum(k.count for k in a.byKind)
    assert len({(k.kind, k.nature) for k in a.byKind}) == len(a.byKind)
    for n in a.byNature:
        assert n.total == pytest.approx(sum(k.total for k in a.byKind if k.nature == n.nature))
    ranged = [i for i in a.items if i.range is not None]
    assert len(ranged) == 2 and all(i.amount.value is None for i in ranged)
    assert {(i.range.low, i.range.high) for i in ranged} == {(500000.0, 1000000.0), (1000000.0, 2000000.0)}
    also = [i for i in a.items if i.alsoIn]
    assert len(also) == 2 and all(i.kind == "ademe" and i.alsoIn[0].source == "eu-tam" for i in also)
    dumped = models.dump(a)
    models.CompanyAids.model_validate(dumped)
    assert all("range" not in i for i in dumped["items"] if i["kind"] != "aide-etat")


def test_fts_encoding_sniff():
    assert eu_fts.sniff_encoding("\ufeffYear,Beneficiary’s".encode()) == "utf-8-sig"
    assert eu_fts.sniff_encoding("Year,Beneficiary’s contracted amount, SOCIÉTÉ".encode()) == "utf-8-sig"
    assert eu_fts.sniff_encoding("Year,Beneficiary’s contracted amount, SOCIÉTÉ".encode("cp1252")) == "cp1252"


@pytest.mark.parametrize("complete", [True, False])
def test_check_refuses_a_partial_tam_snapshot(aids_con, tam_folder, monkeypatch, complete):
    con, _ = aids_con
    folder, m = tam_folder
    m.extra["complete"] = complete
    monkeypatch.setattr(check, "latest", lambda sid: (folder / "sirens", m) if sid == "eu-tam" else None)
    ok = {r.name: r.ok for r in check.check_eu_aids(con)}
    assert ok["eu-tam:complet"] is complete


def test_partial_tam_collect_fails(monkeypatch, tmp_path):
    """The collector records the hole and `sillage collect` exits 1: an unattended run stops there."""
    def blocked(s):
        raise eu_tam.TamError("refused")

    monkeypatch.setattr(eu_tam, "RAW", tmp_path)
    monkeypatch.setattr(runlog, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(eu_tam, "scope_sirens", lambda: [S1])
    real = eu_tam.run
    monkeypatch.setattr(eu_tam, "run", lambda *a, **kw: real(*a, **kw, fetch=blocked, sleep=lambda s: None))
    assert cli.main(["collect", "eu-tam"]) == 1


@pytest.mark.parametrize("answered", [True, False])
def test_check_refuses_companies_without_an_answer(answered):
    con = connect()
    con.execute("""CREATE TABLE decp_window AS SELECT '1' AS id, '1' AS buyer_siret, ? AS siren, 'declared' AS quality,
                   10.0 AS montant, '72000000' AS cpv, 1 AS offers, DATE '2025-01-01' AS notified""", [S1])
    con.execute("CREATE TABLE agora_orgs (siren VARCHAR, person BOOLEAN)")
    con.execute("CREATE TABLE identities (siren VARCHAR)")
    if answered:
        con.execute("INSERT INTO identities VALUES (?)", [S1])
    assert [r.ok for r in check.check_identities(con)] == [answered]


@pytest.mark.parametrize("exc, code, word", [
    (eu_tam.TamClosed("announced maintenance"), 0, "::warning"),
    (eu_tam.TamError("no CSRFTOKEN in the page"), 1, "FAIL"),
])
def test_probe_forgives_only_an_announced_maintenance(monkeypatch, capsys, exc, code, word):
    def fetch(siren):
        raise exc

    monkeypatch.setattr(probe, "refresh_sources", lambda: ["eu-tam"])
    monkeypatch.setattr(eu_tam, "fetch_one", fetch)
    assert probe.main() == code
    assert word in capsys.readouterr().out


@pytest.mark.parametrize("url, error", [
    (eu_tam.SHUTDOWN + "/", eu_tam.TamClosed),
    ("https://webgate.ec.europa.eu/elsewhere", eu_tam.TamError),
])
def test_tam_shutdown_page_is_recognised(monkeypatch, url, error):
    def answer(request):
        if str(request.url).startswith(eu_tam.BASE):
            return httpx.Response(302, headers={"Location": url})
        return httpx.Response(200, text="<html></html>")

    monkeypatch.setattr(eu_tam, "client", lambda timeout: httpx.Client(
        transport=httpx.MockTransport(answer), follow_redirects=True))
    with pytest.raises(eu_tam.TamError) as e:
        eu_tam.fetch_one(S1)
    assert type(e.value) is error


def test_a_closed_register_stops_the_collection_at_once(tmp_path):
    asked = []

    def fetch(siren):
        asked.append(siren)
        raise eu_tam.TamClosed("announced maintenance")

    with pytest.raises(eu_tam.TamClosed):
        eu_tam.run([S1, S2], tmp_path, fetch=fetch, sleep=lambda s: None)
    assert asked == [S1]
    assert json.loads((tmp_path / "manifest.json").read_text())["extra"]["complete"] is False
