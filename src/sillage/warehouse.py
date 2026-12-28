"""DuckDB warehouse: raw snapshots -> normalised, deduplicated, flagged tables.

Every loader takes the connection and the snapshot path, so tests run the same code on fixtures.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
import zipfile
from pathlib import Path

import duckdb
import pyarrow as pa

from . import quality

WINDOW_FROM = "2024-01-01"
# Year-by-year history (contract v3) starts with the first full year of DECP publication (obligation since
# 1 October 2018); every dataset of a company page shares this span.
HISTORY_FROM = 2019
# The PLF 2025 jaune « associations » lists subsidies paid in 2023 (column objet_2023), without a date.
JAUNE_YEAR = 2023
# An amount repeated under several contracts is a shared maximum only with this many distinct holder companies.
AGREEMENT_HOLDERS_MIN = 4
# An aid's year (SQL over the `aids` table): its date's year, or the year the source covers when it has no date
# (`source_year`: the jaune's 2023, an FTS commitment's year).
AID_YEAR = "coalesce(year(date), source_year)"


# ─── DECP ──────────────────────────────────────────────────────────────────────

def load_decp(con: duckdb.DuckDBPyConnection, parquet: Path | str, as_of: str) -> dict:
    """Load DECP into `decp`: one row per contract x titulaire, deduplicated and flagged.

    Dedupe rule: a contract is (id, acheteur SIRET). Only its latest modification is kept (its amount); the contract is dated by its FIRST valid
    notification, never by an avenant's date (`modified_on` keeps that). Within the latest modification,
    one row per titulaire (latest publication wins, then source name, amount, then every other column, so a
    rebuild keeps the same row whatever order the file is read in).

    Multi-winner contracts: when a contract has more than one titulaire, its published amount is in
    practice a maximum shared between them (multi-attributaire, bons de commande), not money each one
    received. Every row of such a contract is 'ceiling' (reason 'plusieurs-titulaires'), unless the
    amount is already aberrant or the contract an accord-cadre. `contract_amount` counts the contract
    once when its rows repeat the same amount (for contract-level sums of excluded amounts).
    """
    quality.install(con)
    con.execute(
        f"""
        CREATE OR REPLACE TABLE decp AS
        WITH src AS (
            SELECT id, acheteur_id AS buyer_siret, acheteur_nom AS buyer_name,
                   titulaire_id, titulaire_typeIdentifiant AS titulaire_type, titulaire_nom,
                   -- one blank between words, none at the ends: titles are compared, and a trailing blank made two of one
                   nullif(trim(regexp_replace(objet, '[\\s\\x{{00a0}}]+', ' ', 'g')), '') AS objet,
                   CAST(montant AS DOUBLE) AS montant, codeCPV AS cpv, procedure, nature, techniques,
                   CAST(offresRecues AS INTEGER) AS offers, CAST(dateNotification AS DATE) AS modified_on,
                   -- DECP puts the MODIFICATION date in dateNotification on each avenant row: a contract is
                   -- dated by its first valid notification, whatever modification is kept for the amount.
                   coalesce(min(CASE WHEN date_ok(CAST(dateNotification AS DATE), DATE '{as_of}')
                                     THEN CAST(dateNotification AS DATE) END)
                                OVER (PARTITION BY id, acheteur_id),
                            CAST(dateNotification AS DATE)) AS notified,
                   CAST(datePublicationDonnees AS DATE) AS published,
                   coalesce(CAST(modification_id AS INTEGER), 0) AS modification_id,
                   montant_anomalie, sourceDataset AS source_dataset,
                   -- Contract-level facts the chart catalogue reads (aggregates/charts.py), the same on every row of
                   -- a contract: min() so a rebuild picks the same value whatever order the file is read in.
                   -- The buyer's département as geocoded by the DECP consolidation (from the buyer's SIRET).
                   min(acheteur_departement_code) OVER (PARTITION BY id, acheteur_id) AS buyer_dept,
                   -- The accord-cadre a contract declares itself under (a marché subséquent or an order points to it).
                   min(idAccordCadre) OVER (PARTITION BY id, acheteur_id) AS framework_ref,
                   -- 'Solidaire' / 'Conjoint': the holders are the members of one joint contract (groupement)
                   min(typeGroupementOperateurs) OVER (PARTITION BY id, acheteur_id) AS grouping,
                   -- Amount and publication date as first notified (modification 0), before any avenant.
                   min(CASE WHEN coalesce(CAST(modification_id AS INTEGER), 0) = 0 THEN CAST(montant AS DOUBLE) END)
                       OVER (PARTITION BY id, acheteur_id) AS initial_amount,
                   min(CASE WHEN coalesce(CAST(modification_id AS INTEGER), 0) = 0
                            THEN CAST(datePublicationDonnees AS DATE) END)
                       OVER (PARTITION BY id, acheteur_id) AS first_published
            FROM read_parquet('{parquet}')
            WHERE id IS NOT NULL AND acheteur_id IS NOT NULL
              AND NOT {quality.is_test_sql("acheteur_id", "objet")}
        ),
        latest AS (
            SELECT * FROM src
            QUALIFY modification_id = max(modification_id) OVER (PARTITION BY id, buyer_siret)
        ),
        per_titulaire AS (
            SELECT * FROM latest
            QUALIFY row_number() OVER (
                PARTITION BY id, buyer_siret, coalesce(titulaire_id, '')
                ORDER BY published DESC NULLS LAST, source_dataset, montant DESC NULLS LAST,
                         notified DESC NULLS LAST, modified_on DESC NULLS LAST, objet NULLS LAST, cpv NULLS LAST, offers DESC NULLS LAST,
                         procedure NULLS LAST, nature NULLS LAST, techniques NULLS LAST, titulaire_nom NULLS LAST,
                         buyer_name NULLS LAST, montant_anomalie NULLS LAST) = 1
        ),
        -- The holder as a company: its SIREN (two establishments of one company are one holder), else its identifier.
        keyed AS (
            SELECT *, coalesce(nullif(to_siren(CASE WHEN titulaire_type IS NULL OR upper(titulaire_type) = 'SIRET'
                                                    THEN titulaire_id END), '000000000'),
                               nullif(titulaire_id, '')) AS holder
            FROM per_titulaire
        ),
        -- One contract published twice under two identifiers (two sources, two spellings of the id): same buyer
        -- (SIREN, so two establishments of one entity), same holder company, same title, same amount, same
        -- notification day. Kept once. A copy published WITHOUT holder next to a row that has one (same buyer, title,
        -- amount, day) is dropped, the row with the holder is kept. Rows without title, amount or day are never merged.
        -- Same-source pairs are merged only when one id contains the other (truncated or padded copies: 2025044500 and
        -- 20250445); two unrelated ids of one source (202418, 202419) may be two lots.
        shortest AS (
            SELECT *, count(DISTINCT source_dataset) OVER dup AS dup_sources,
                   arg_min(id, length(id)) OVER dup AS dup_shortest
            FROM keyed
            WINDOW dup AS (PARTITION BY left(buyer_siret, 9), holder, objet, montant, notified)
        ),
        related AS (
            SELECT *, bool_and(contains(lower(id), lower(dup_shortest))) OVER dup AS dup_nested
            FROM shortest
            WINDOW dup AS (PARTITION BY left(buyer_siret, 9), holder, objet, montant, notified)
        ),
        deduped AS (
            SELECT * EXCLUDE (dup_sources, dup_shortest, dup_nested) FROM related
            QUALIFY row_number() OVER (
                PARTITION BY left(buyer_siret, 9),
                             coalesce(CASE WHEN dup_sources > 1 OR dup_nested THEN holder END, 'x' || id || buyer_siret),
                             coalesce(objet, 'x' || id || buyer_siret),
                             coalesce(CAST(montant AS VARCHAR), 'x' || id || buyer_siret),
                             coalesce(CAST(notified AS VARCHAR), 'x' || id || buyer_siret)
                ORDER BY published DESC NULLS LAST, source_dataset, id, buyer_siret) = 1
        ),
        no_orphans AS (
            SELECT * FROM deduped
            QUALIFY NOT (holder IS NULL AND objet IS NOT NULL AND montant IS NOT NULL AND notified IS NOT NULL
                         AND bool_or(holder IS NOT NULL) OVER (
                             PARTITION BY left(buyer_siret, 9), objet, montant, notified))
        )
        SELECT *,
               nullif(to_siren(CASE WHEN titulaire_type IS NULL OR upper(titulaire_type) = 'SIRET'
                                    THEN titulaire_id END), '000000000') AS siren,
               CASE WHEN regexp_full_match(coalesce(buyer_siret, ''), '\\d{{14}}') THEN left(buyer_siret, 9) END
                   AS buyer_siren,
               decp_reason(montant, nature, techniques, montant_anomalie, objet) AS reason,
               reason_quality(decp_reason(montant, nature, techniques, montant_anomalie, objet)) AS quality,
               date_ok(notified, DATE '{as_of}') AS date_valid,
               count(*) OVER contract AS n_titulaires,
               count(*) OVER contract AS id_rows,
               count(DISTINCT montant) OVER contract = 1 AND count(*) OVER contract > 1 AS shared_amount,
               -- the agreement: one buyer entity, one title, one amount, one calendar year, at least FOUR distinct holder companies (three read as a joint team in 3 of 8 groups)
               -- (two or three are as likely a joint contract published per member: flagged, not excluded); not under a procédure adaptée,
               -- where equal amounts for several companies read as often a team or equal lots (7 of 11 on a 30-group reading)
               count(DISTINCT holder) OVER agreement >= {AGREEMENT_HOLDERS_MIN}
                AND NOT bool_or(coalesce(procedure, '') = 'Procédure adaptée') OVER agreement AS agreement_shared,
               count(*) OVER agreement AS agreement_rows,
               bool_or(coalesce(grouping, '') IN ('Solidaire', 'Conjoint')) OVER agreement AS joint_group
        FROM no_orphans
        WINDOW contract AS (PARTITION BY id, buyer_siret),
               agreement AS (PARTITION BY left(buyer_siret, 9), objet, montant, year(notified))
        """
    )
    # An agreement published as several contracts carrying one amount (one per holder or per lot): the amount is the
    # agreement's maximum, repeated; when one of its rows says the holders form a groupement (solidaire, conjoint) the
    # rows are the members of one joint contract: 'plusieurs-titulaires', as the same-id rows of such a contract already are. Same for the rows of one contract with several titulaires.
    con.execute(
        """
        CREATE OR REPLACE TABLE decp AS
        -- no id of the agreement carries several holders: a contract with several holders on one id is a joint contract
        -- (the same-id rule below handles it), its copies under other ids are not a shared maximum
        WITH t AS (SELECT *, agreement_shared AND montant IS NOT NULL AND objet IS NOT NULL
                             AND NOT bool_or(id_rows > 1) OVER (PARTITION BY left(buyer_siret, 9), objet, montant,
                                                                year(notified)) AS agr FROM decp)
        SELECT * EXCLUDE (agreement_shared, agreement_rows, agr, n_titulaires, shared_amount),
               CASE WHEN agr THEN agreement_rows ELSE n_titulaires END AS n_titulaires,
               shared_amount OR agr AS shared_amount,
               agr AS in_agreement,
               CASE WHEN shared_amount OR agr THEN montant / CASE WHEN agr THEN agreement_rows ELSE n_titulaires END
                    ELSE montant END AS contract_amount
        FROM t
        """
    )
    con.execute(
        """
        UPDATE decp SET quality = 'ceiling', reason = 'montant-d-un-accord-cadre'
        WHERE quality = 'declared' AND reason IS NULL AND montant IS NOT NULL AND objet IS NOT NULL
          AND NOT regexp_matches(lower(coalesce(nature, '')), 'subs[ée]quent')
          AND (left(buyer_siret, 9), objet, montant) IN (
              SELECT (left(buyer_siret, 9), objet, montant) FROM decp
              WHERE reason = 'accord-cadre' AND montant IS NOT NULL AND objet IS NOT NULL)
    """
    )
    con.execute(
        """
        UPDATE decp SET quality = 'ceiling',
            reason = CASE WHEN in_agreement AND id_rows = 1 AND NOT joint_group THEN 'montant-partage'
                          ELSE 'plusieurs-titulaires' END
        WHERE n_titulaires > 1 AND quality <> 'aberrant'
          AND coalesce(reason, '') NOT IN ('accord-cadre', 'montant-d-un-accord-cadre')
        """
    )
    _flag_doubts(con)
    window_to = con.execute(
        "SELECT max(notified) FROM decp WHERE date_valid"
    ).fetchall()[0][0]
    window_to = str(window_to) if window_to else as_of
    con.execute(
        f"""
        CREATE OR REPLACE TABLE decp_window AS
        SELECT * FROM decp
        WHERE date_valid AND notified BETWEEN DATE '{WINDOW_FROM}' AND DATE '{window_to}'
        """
    )
    raw = con.execute(f"SELECT count(*) FROM read_parquet('{parquet}')").fetchall()[0][0]
    used = con.execute("SELECT count(*) FROM decp").fetchall()[0][0]
    return {"rows": raw, "rowsUsed": used, "window": {"from": WINDOW_FROM, "to": window_to}}


NOTICES = Path(__file__).resolve().parents[2] / "curated" / "avis-montants.yaml"


def _flag_doubts(con: duckdb.DuckDBPyConnection) -> None:
    """Rows kept in the totals but shown with a flag (`doubt`), and the official notice when one was read (`notice_id`,
    curated/avis-montants.yaml: a link only, it changes no amount and no class)."""
    import yaml

    con.execute("ALTER TABLE decp ADD COLUMN doubt VARCHAR")
    con.execute(
        """CREATE OR REPLACE TABLE decp AS
           SELECT *, count(DISTINCT holder) OVER agr AS same_amount_holders, count(DISTINCT id) OVER agr AS same_amount_ids,
                  count(DISTINCT id) OVER day AS same_day_ids
           FROM decp
           WINDOW agr AS (PARTITION BY left(buyer_siret, 9), objet, montant, year(notified)),
                  day AS (PARTITION BY left(buyer_siret, 9), objet, montant, notified)""")
    con.execute("ALTER TABLE decp ADD COLUMN notice_id VARCHAR")
    con.execute(
        f"""UPDATE decp SET doubt = CASE
                WHEN montant_anomalie = 'suspect' THEN 'atypique-consolidation'
                WHEN same_amount_holders >= 2 AND same_amount_ids > 1 AND objet IS NOT NULL THEN 'meme-montant-plusieurs-titulaires'
                WHEN holder IS NULL AND objet IS NOT NULL AND notified IS NOT NULL AND same_day_ids > 1 THEN 'meme-montant-sans-titulaire'
                WHEN regexp_matches(lower(coalesce(objet, '')),
                     'concession|d[ée]l[ée]gation de service public|\\bdsp\\b') THEN 'concession'
                WHEN montant >= {quality.DOUBT_AMOUNT_MIN} THEN 'montant-eleve' END
            WHERE quality = 'declared' AND montant IS NOT NULL""")
    con.execute("ALTER TABLE decp DROP COLUMN same_amount_holders")
    con.execute("ALTER TABLE decp DROP COLUMN same_amount_ids")
    con.execute("ALTER TABLE decp DROP COLUMN same_day_ids")
    if NOTICES.exists():
        rows = [(a["id"], a["buyer"], a["notice"]) for a in yaml.safe_load(NOTICES.read_text())["avis"]]
        con.executemany("UPDATE decp SET notice_id = ? WHERE id = ? AND buyer_siret = ?",
                        [(n, i, b) for i, b, n in rows])


def decp_flag_counts(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """Flag counts over the window: rows (contract x titulaire), contracts, amounts counted once per contract."""
    return [
        dict(zip(("quality", "reason", "rows", "contracts", "amount"), r))
        for r in con.execute(
            """SELECT quality, coalesce(reason, ''), count(*), count(DISTINCT (id, buyer_siret)),
                      coalesce(sum(contract_amount), 0)
               FROM decp_window GROUP BY ALL ORDER BY 1, 2"""
        ).fetchall()
    ]


# ─── Aids ──────────────────────────────────────────────────────────────────────

# The NATURE of an aid's amount: amounts of different natures are never added together (contract v4).
#   montant-attribue      : a grant, the amount awarded (ADEME, jaune « associations », TAM grants, EU grants)
#   equivalent-subvention : a loan, repayable advance, guarantee or equity aid: its grant equivalent (TAM aid element)
#   avantage-fiscal       : a tax advantage or a reduction of social contributions; often published as a range
#                           (amount NULL, amount_low/amount_high), a range is never summed
#   esb-minimis           : a de minimis aid, its gross grant equivalent (ESB) whatever the instrument
NATURES = {
    "montant-attribue": "Montant attribué",
    "equivalent-subvention": "Équivalent-subvention",
    "avantage-fiscal": "Avantage fiscal",
    "esb-minimis": "Équivalent-subvention brut (de minimis)",
}
# kind -> source id (meta.json, SourceRef)
AID_SOURCES = {"de-minimis": "de-minimis", "ademe": "ademe", "subvention-association": "jaune-assos",
               "aide-etat": "eu-tam", "subvention-ue": "eu-fts"}

AIDS_COLUMNS = """kind VARCHAR, siren VARCHAR, beneficiary VARCHAR, grantor VARCHAR, object VARCHAR, date DATE,
    amount DOUBLE, nature VARCHAR, amount_low DOUBLE, amount_high DOUBLE, source_year INTEGER, ref VARCHAR"""


def load_aids(con: duckdb.DuckDBPyConnection, de_minimis: Path, ademe: Path, jaune: Path) -> dict:
    """`aids`: one row per aid with SIREN, grantor, object, date, amount, nature and quality.

    `source_year` is the year the source covers when a row has no date (jaune: 2023, FTS: the commitment year).
    `also_in` lists the other sources where the same aid was found and dropped (see `dedup_tam_ademe`).
    """
    quality.install(con)
    con.execute(
        f"""
        CREATE OR REPLACE TABLE aids AS
        WITH a AS (
            SELECT 'de-minimis' AS kind, to_siren(identifiant_beneficiaire) AS siren,
                   nom_beneficiaire AS beneficiary,
                   coalesce(autorite, 'Autorité non renseignée')
                       || CASE WHEN operateur IS NOT NULL THEN ' (opérateur : ' || operateur || ')' ELSE '' END
                       AS grantor,
                   concat_ws(' — ', instrument_aide, secteur_aide) AS object,
                   CAST(date_octroi AS DATE) AS date, CAST(montant_esb AS DOUBLE) AS amount,
                   'esb-minimis' AS nature, NULL::DOUBLE AS amount_low, NULL::DOUBLE AS amount_high,
                   NULL::INTEGER AS source_year, NULL::VARCHAR AS ref
            FROM read_parquet('{de_minimis}')
            UNION ALL
            SELECT 'ademe', to_siren(lpad(idBeneficiaire, 14, '0')), nomBeneficiaire,
                   coalesce("Nom de l attribuant", 'ADEME'), objet,
                   try_cast(dateConvention AS DATE), try_cast(montant AS DOUBLE),
                   'montant-attribue', NULL, NULL, NULL, NULL
            FROM read_csv('{ademe}', header=true, all_varchar=true)
            UNION ALL
            SELECT 'subvention-association', to_siren(siren), denomination,
                   'État, programme budgétaire ' || programme, coalesce(objet_2023, 'Subvention'),
                   NULL, CAST(montant AS DOUBLE), 'montant-attribue', NULL, NULL, {JAUNE_YEAR}, NULL
            FROM read_parquet('{jaune}')
        )
        SELECT *, amount_reason(amount) AS reason, reason_quality(amount_reason(amount)) AS quality,
               []::VARCHAR[] AS also_in, NULL::VARCHAR AS also_ref
        FROM a
        """
    )
    return {
        k: {"rows": n, "withSiren": s}
        for k, n, s in con.execute("SELECT kind, count(*), count(siren) FROM aids GROUP BY 1").fetchall()
    }


# ─── EU aids: TAM (state aid transparency) and FTS (EU grants in direct management) ─

TAM_COLS = {
    "National ID": "national_id", "Name of the beneficiary": "beneficiary", "Aid Measure Title": "measure",
    "SA.Number": "sa_number", "Ref-no.": "ref", "Beneficiary Type": "beneficiary_type", "Region": "region",
    "Aid Instrument": "instrument", "Objectives of the Aid": "objective",
    "Nominal Amount, expressed as full amount": "nominal_raw", "Aid element, expressed as full amount": "aid_raw",
    "Currency": "currency", "Date of granting": "granted_raw", "Granting Authority Name": "grantor",
    "Published Date": "published_raw", "Entrusted Entity": "entrusted", "Financial Intermediaries": "intermediaries",
}
_NUM = re.compile(r"\d[\d,. ]*")


def _number(s: str) -> float | None:
    s = s.replace(",", "").replace(" ", "").rstrip(".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_tam_amount(raw: str | None) -> tuple[float | None, float | None, float | None]:
    """'907756' -> (907756, None, None); '500,000 - 1,000,000' -> (None, 500000, 1000000);
    '> 1,000,000 - 2,000,000' -> (None, 1e6, 2e6); '> 30,000,000' or '30,000,000 and more' -> (None, 3e7, None).
    TAM writes thousands with commas and exact amounts without separators."""
    s = (raw or "").strip()
    if not s:
        return None, None, None
    nums = [n for n in (_number(m) for m in _NUM.findall(s)) if n is not None]
    is_range = "-" in s.lstrip("-") or ">" in s or "<" in s or "more" in s.lower() or "plus" in s.lower()
    if not is_range and len(nums) == 1:
        return nums[0], None, None
    if len(nums) >= 2:
        return None, nums[0], nums[1]
    if len(nums) == 1:
        return (None, None, nums[0]) if "<" in s else (None, nums[0], None)
    return None, None, None


def tam_nature(instrument: str | None) -> str:
    """Nature of a TAM amount from its « Aid Instrument »."""
    i = (instrument or "").lower()
    if "tax" in i or "social security" in i or "fiscal" in i:
        return "avantage-fiscal"
    if "grant" in i and "loan" not in i and "repayable" not in i:
        return "montant-attribue"  # « Direct grant », « Direct grant/ Interest rate subsidy »
    return "equivalent-subvention"  # loans, repayable advances, guarantees, equity, other: the aid element


def _tam_date(s: str | None) -> str | None:
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", (s or "").strip())
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def tam_rows(folder: Path, files: dict) -> list[dict]:
    """Every row of the per-SIREN TAM exports listed in the manifest (`files`: siren -> [sha256, rows])."""
    import csv

    out = []
    for siren in sorted(files):
        if not files[siren][1]:
            continue
        with open(folder / f"{siren}.csv", encoding="utf-8-sig", newline="") as fh:
            for line, r in enumerate(csv.DictReader(fh), 2):
                row = {v: (r.get(k) or "").strip() or None for k, v in TAM_COLS.items()}
                value, low, high = parse_tam_amount(row["aid_raw"])
                nominal = parse_tam_amount(row["nominal_raw"])[0]
                nature = tam_nature(row["instrument"])
                if value is None and low is None and nature == "montant-attribue" and nominal is not None:
                    value = nominal  # a grant's aid element is its nominal amount
                nid = re.sub(r"\s", "", row["national_id"] or "")
                out.append({**row, "query_siren": siren, "line": line, "file": f"{siren}.csv",
                            "row_siren": nid[:9] if re.fullmatch(r"\d{9}|\d{14}", nid) else None,
                            "amount": value, "amount_low": low, "amount_high": high, "nominal": nominal,
                            "nature": nature, "date": _tam_date(row["granted_raw"]),
                            "published": _tam_date(row["published_raw"])})
    return out


TAM_SCHEMA = pa.schema([(c, pa.string()) for c in [*TAM_COLS.values(), "query_siren", "file", "row_siren",
                                                    "nature", "date", "published"]]
                       + [("line", pa.int64()), ("amount", pa.float64()), ("amount_low", pa.float64()),
                          ("amount_high", pa.float64()), ("nominal", pa.float64())])


def load_tam(con: duckdb.DuckDBPyConnection, folder: Path | None, files: dict | None) -> int:
    """`eu_tam`: every exported row as served (+ parsed amounts). Rows enter `aids` only when their National ID
    is the SIREN that was asked (`load_eu_aids`)."""
    rows = tam_rows(folder, files) if folder is not None else []
    con.register("_t", pa.Table.from_pylist(rows, schema=TAM_SCHEMA))
    con.execute("""CREATE OR REPLACE TABLE eu_tam AS
                   SELECT * REPLACE (CAST(date AS DATE) AS date, CAST(published AS DATE) AS published) FROM _t""")
    con.unregister("_t")
    return len(rows)


# « Type of contract* » of the FTS rows: grants are aids; the other types are either purchases by the Commission
# (IT, advisory, communication, buildings…: EU contracts) or neither (budget support to the State, contribution
# agreements with agencies, prizes, financial instruments, untyped « - » rows): kept apart from both.
FTS_GRANTS = ("Action Grant", "Operating Grant")
FTS_OTHER = ("-", "Contribution Agreements", "Prizes", "Non-repayable support", "Membership fees", "External experts",
             "Operational expenses of the agencies", "Other Operational Expense")
FTS_TYPE = (
    "CASE WHEN \"Type of contract*\" IN (" + ", ".join(f"'{t}'" for t in FTS_GRANTS) + ") THEN 'subvention' "
    "WHEN coalesce(\"Type of contract*\", '-') IN (" + ", ".join(f"'{t}'" for t in FTS_OTHER) + ") "
    "OR \"Type of contract*\" LIKE 'Recovery and Resilience%' OR \"Type of contract*\" LIKE 'Financial Instr%' "
    "THEN 'autre' ELSE 'marche' END")


def load_fts(con: duckdb.DuckDBPyConnection, files: str | None) -> dict:
    """`eu_fts`: the France rows of the FTS yearly files, with a SIREN when one can be read from an identifier.

    SIREN: the 9 digits of a French VAT number (FR + 2 check characters + SIREN); otherwise the main registration
    number when it is 9 or 14 digits AND passes the SIREN checksum (Luhn). Never from the name.
    Amount: the beneficiary's own contracted share (never the commitment total, shared by a consortium);
    when it is 0 or absent, the estimated contracted share; otherwise unknown (NULL).
    `fts_type` (see FTS_TYPE): 'subvention' rows enter `aids`; 'marche' rows (purchases by the Commission) are
    copied to `eu_contracts`; 'autre' rows stay in `eu_fts` only. Neither ever enters `aids`.
    """
    quality.install(con)
    if files is None:
        con.execute("""CREATE OR REPLACE TABLE eu_fts (year INTEGER, siren VARCHAR, siren_from VARCHAR,
                       fts_type VARCHAR, amount DOUBLE)""")
        con.execute("CREATE OR REPLACE TABLE eu_contracts AS SELECT * FROM eu_fts")
        return {"rows": 0, "withSiren": 0, "grants": 0, "contracts": 0, "other": 0}
    amt = lambda c: f"""try_cast(replace(nullif(trim("{c}"), ''), ',', '') AS DOUBLE)"""  # noqa: E731
    con.execute(
        f"""
        CREATE OR REPLACE TABLE eu_fts AS
        WITH src AS (
            SELECT *, regexp_replace(upper(coalesce("VAT number of beneficiary", '')), '[^0-9A-Z]', '', 'g') AS vat,
                      regexp_replace(coalesce("Main registration number of beneficiary", ''), '[^0-9]', '', 'g') AS reg
            FROM (SELECT DISTINCT *  -- an identical line repeated in one yearly file counts once
                  FROM read_csv('{files}', header=true, all_varchar=true, union_by_name=true, filename=true,
                                quote='"', escape='"'))
        )
        SELECT *, CAST("Year" AS INTEGER) AS year,
               CASE WHEN regexp_full_match(vat, 'FR[0-9A-Z]{{2}}[0-9]{{9}}') THEN right(vat, 9)
                    WHEN length(reg) IN (9, 14) AND siren_checksum(left(reg, 9)) THEN left(reg, 9) END AS siren,
               CASE WHEN regexp_full_match(vat, 'FR[0-9A-Z]{{2}}[0-9]{{9}}') THEN 'tva'
                    WHEN length(reg) IN (9, 14) AND siren_checksum(left(reg, 9)) THEN 'immatriculation' END AS siren_from,
               {FTS_TYPE} AS fts_type,
               coalesce(nullif({amt("Beneficiary’s contracted amount (EUR)")}, 0),
                        nullif({amt("Beneficiary’s estimated contracted amount (EUR)")}, 0)) AS amount
        FROM src
        """
    )
    con.execute("CREATE OR REPLACE TABLE eu_contracts AS SELECT * FROM eu_fts WHERE fts_type = 'marche'")
    r = con.execute("""SELECT count(*), count(siren), count(*) FILTER (WHERE fts_type = 'subvention'),
                              count(*) FILTER (WHERE fts_type = 'marche'), count(*) FILTER (WHERE fts_type = 'autre')
                       FROM eu_fts""").fetchall()[0]
    return dict(zip(("rows", "withSiren", "grants", "contracts", "other"), r))


def load_eu_aids(con: duckdb.DuckDBPyConnection) -> dict:
    """Append TAM rows (National ID = the SIREN asked) and FTS grants to `aids`, then de-duplicate TAM vs ADEME.

    Quality: the DECP rules, except the all-9 placeholder (`motif-9`): the Commission's amounts come from its
    accounting systems, where 99 999,99 € or 999 999,99 € are real call ceilings, not placeholders.
    """
    con.execute("CREATE OR REPLACE TEMP MACRO eu_reason(a) AS nullif(amount_reason(a), 'motif-9')")
    con.execute(
        """
        INSERT INTO aids BY NAME
        SELECT 'aide-etat' AS kind, query_siren AS siren, beneficiary,
               coalesce(grantor, 'Autorité non renseignée') AS grantor,
               concat_ws(' — ', measure, objective)
                   || CASE WHEN coalesce(entrusted, intermediaries) IS NOT NULL
                           THEN ' (via ' || concat_ws(', ', entrusted, intermediaries) || ')' ELSE '' END AS object,
               date, amount, nature, amount_low, amount_high, NULL AS source_year, ref,
               CASE WHEN amount IS NULL AND amount_low IS NOT NULL THEN 'fourchette' ELSE eu_reason(amount) END
                   AS reason,
               CASE WHEN amount IS NULL AND amount_low IS NOT NULL THEN 'declared'
                    ELSE reason_quality(eu_reason(amount)) END AS quality,
               []::VARCHAR[] AS also_in, NULL AS also_ref
        FROM eu_tam
        WHERE row_siren = query_siren
        QUALIFY row_number() OVER (PARTITION BY ref ORDER BY query_siren, line) = 1 OR ref IS NULL
        """
    )
    con.execute(
        """
        INSERT INTO aids BY NAME
        SELECT 'subvention-ue' AS kind, siren, "Name of beneficiary" AS beneficiary,
               'Commission européenne' || coalesce(' — ' || nullif("Responsible department", ''), '') AS grantor,
               concat_ws(' — ', nullif("Subject of grant or contract", ''), nullif("Programme name", '')) AS object,
               NULL AS date, amount, 'montant-attribue' AS nature, NULL AS amount_low, NULL AS amount_high,
               year AS source_year, "Reference (Budget)" AS ref,
               eu_reason(amount) AS reason, reason_quality(eu_reason(amount)) AS quality,
               []::VARCHAR[] AS also_in, NULL AS also_ref
        FROM eu_fts WHERE fts_type = 'subvention' AND siren IS NOT NULL
        """
    )
    dup = dedup_tam_ademe(con)
    stats = {k: {"rows": n, "withSiren": s} for k, n, s in con.execute(
        "SELECT kind, count(*), count(siren) FROM aids WHERE kind IN ('aide-etat', 'subvention-ue') GROUP BY 1"
    ).fetchall()}
    stats["dedup"] = dup
    stats["tamMismatch"] = con.execute(
        "SELECT count(*) FROM eu_tam WHERE row_siren IS DISTINCT FROM query_siren").fetchall()[0][0]
    return stats


def dedup_tam_ademe(con: duckdb.DuckDBPyConnection) -> int:
    """A TAM row that is an ADEME aid already published by ADEME is kept once, as the ADEME row.

    Match: same SIREN, amounts within 1 €, and the same date or a TAM measure (aid scheme) title naming ADEME.
    One-to-one: each TAM row and each ADEME row is used at most once (closest amount, same date first, then
    deterministic tie-breaks). The ADEME row records the TAM reference (`also_in`, `also_ref`); the TAM row moves
    to `aids_duplicates`.
    """
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _ademe AS
        SELECT rowid AS row_id, *,
               row_number() OVER (ORDER BY siren, date, amount, grantor, object, beneficiary, rowid) AS rid
        FROM aids WHERE kind = 'ademe' AND siren IS NOT NULL AND amount IS NOT NULL
        """
    )
    con.execute("CREATE OR REPLACE TEMP TABLE _pairs (tam_ref VARCHAR, rid BIGINT, same_date BOOLEAN, diff DOUBLE)")
    while True:  # greedy rounds: n identical TAM rows pair with n identical ADEME rows
        before = con.execute("SELECT count(*) FROM _pairs").fetchall()[0][0]
        con.execute(
            """
            INSERT INTO _pairs
            WITH c AS (
                SELECT t.ref AS tam_ref, a.rid, a.date = t.date AS same_date, abs(a.amount - t.amount) AS diff
                FROM aids t JOIN _ademe a ON a.siren = t.siren AND abs(a.amount - t.amount) <= 1
                WHERE t.kind = 'aide-etat' AND t.amount IS NOT NULL AND t.ref IS NOT NULL
                  AND (a.date = t.date OR upper(t.object) LIKE '%ADEME%')
                  AND t.ref NOT IN (SELECT tam_ref FROM _pairs) AND a.rid NOT IN (SELECT rid FROM _pairs)
            ),
            best_t AS (SELECT * FROM c QUALIFY row_number() OVER (
                         PARTITION BY tam_ref ORDER BY same_date DESC, diff, rid) = 1)
            SELECT * FROM best_t
            QUALIFY row_number() OVER (PARTITION BY rid ORDER BY same_date DESC, diff, tam_ref) = 1
            """
        )
        if con.execute("SELECT count(*) FROM _pairs").fetchall()[0][0] == before:
            break
    con.execute(
        """
        CREATE OR REPLACE TABLE aids_duplicates AS
        SELECT t.*, 'ademe' AS kept_kind, a.object AS kept_object, a.date AS kept_date, a.amount AS kept_amount,
               p.same_date
        FROM aids t JOIN _pairs p ON t.kind = 'aide-etat' AND t.ref = p.tam_ref JOIN _ademe a ON a.rid = p.rid
        """
    )
    con.execute(
        """
        UPDATE aids SET also_in = ['eu-tam'], also_ref = x.tam_ref
        FROM (SELECT a.row_id, p.tam_ref FROM _pairs p JOIN _ademe a USING (rid)) x
        WHERE aids.rowid = x.row_id
        """
    )
    con.execute("DELETE FROM aids WHERE kind = 'aide-etat' AND ref IN (SELECT tam_ref FROM _pairs)")
    return con.execute("SELECT count(*) FROM _pairs").fetchall()[0][0]


# ─── Budget ────────────────────────────────────────────────────────────────────

def load_budget(con: duckdb.DuckDBPyConnection, destination: Path, green: Path, smb: Path) -> None:
    con.execute(f"CREATE OR REPLACE TABLE plf_destination AS SELECT * FROM read_parquet('{destination}')")
    con.execute(f"CREATE OR REPLACE TABLE budget_vert AS SELECT * FROM read_parquet('{green}')")
    con.execute(
        f"CREATE OR REPLACE TABLE smb AS SELECT * FROM read_csv('{smb}', delim=';', header=true)"
    )


# ─── AGORA ─────────────────────────────────────────────────────────────────────

CIR_PATTERN = re.compile(
    r"cr[ée]dit.{0,5}d.imp[ôo]ts?.{0,30}(?:recherche|innovation)|\bCIR\b|\bCII\b", re.I
)


def _agora_day(value: str | None) -> str | None:
    # "01-01-2025" or "15/03/2024 à 15:58:39"
    if not value:
        return None
    m = re.match(r"(\d{2})[-/](\d{2})[-/](\d{4})", value)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def load_agora(con: duckdb.DuckDBPyConnection, path: Path) -> dict:
    """Organisations and their activities. No natural persons: dirigeants/collaborateurs are dropped."""
    with open(path, "rb") as fh:
        doc = json.load(fh)
    orgs, acts = [], []
    for p in doc["publications"]:
        ident = p.get("identifiantNational")
        orgs.append({
            "id": ident,
            "id_type": p.get("typeIdentifiantNational"),
            "siren": ident if p.get("typeIdentifiantNational") == "SIREN" and re.fullmatch(r"\d{9}", ident or "") else None,
            "name": p.get("denomination"),
            "category": (p.get("categorieOrganisation") or {}).get("label"),
            # « Travailleur indépendant », « Avocat indépendant » : a natural person, never named by Sillage
            "person": "indépendant" in ((p.get("categorieOrganisation") or {}).get("label") or "").lower(),
        })
        for e in p.get("exercices") or []:
            pc = e.get("publicationCourante") or {}
            start, end = _agora_day(pc.get("dateDebut")), _agora_day(pc.get("dateFin"))
            for a in pc.get("activites") or []:
                ap = a.get("publicationCourante") or {}
                obj = ap.get("objet") or ""
                acts.append({
                    "org_id": ident,
                    "activity_id": ap.get("identifiantFiche"),
                    "year": int(start[:4]) if start else None,
                    "exercise_start": start,
                    "exercise_end": end,
                    "object": obj,
                    "domains": ap.get("domainesIntervention") or [],
                    "cir_cii": bool(CIR_PATTERN.search(obj)),
                })
    con.register("_orgs", pa.Table.from_pylist(orgs))
    con.execute("CREATE OR REPLACE TABLE agora_orgs AS SELECT * FROM _orgs")
    con.register("_acts", pa.Table.from_pylist(acts))
    con.execute("CREATE OR REPLACE TABLE agora_activities AS SELECT * FROM _acts")
    con.unregister("_orgs")
    con.unregister("_acts")
    return {"organisations": len(orgs), "activities": len(acts)}


# ─── Assemblée nationale ───────────────────────────────────────────────────────

def _nil(v):
    return None if isinstance(v, dict) and v.get("@xsi:nil") == "true" else v


def _text(v) -> str:
    v = _nil(v)
    if not v:
        return ""
    s = re.sub(r"<[^>]+>", " ", str(v))
    s = html.unescape(html.unescape(s)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def load_an_reference(con: duckdb.DuckDBPyConnection, acteurs_zip: Path) -> dict:
    """Organes (groups) and deputies' names + group mandates (dates) from the AMO30 reference."""
    organes, acteurs, mandats = [], [], []
    with zipfile.ZipFile(acteurs_zip) as z:
        for n in z.namelist():
            if not n.endswith(".json"):
                continue
            d = json.loads(z.read(n))
            if "organe" in d:
                o = d["organe"]
                organes.append({
                    "uid": o["uid"], "type": o.get("codeType"), "abbrev": _nil(o.get("libelleAbrev")),
                    "label": _nil(o.get("libelle")), "legislature": _nil(o.get("legislature")),
                })
            elif "acteur" in d:
                a = d["acteur"]
                ident = a["etatCivil"]["ident"]
                acteurs.append({
                    "uid": a["uid"]["#text"] if isinstance(a["uid"], dict) else a["uid"],
                    "civ": ident.get("civ"), "prenom": ident.get("prenom"), "nom": ident.get("nom"),
                })
                ms = (a.get("mandats") or {}).get("mandat") or []
                for m in ms if isinstance(ms, list) else [ms]:
                    if m.get("typeOrgane") != "GP":
                        continue
                    org = (m.get("organes") or {}).get("organeRef")
                    mandats.append({
                        "acteur": acteurs[-1]["uid"], "organe": org if isinstance(org, str) else None,
                        "start": _nil(m.get("dateDebut")), "end": _nil(m.get("dateFin")),
                    })
    for name, rows in (("an_organes", organes), ("an_acteurs", acteurs), ("an_gp_mandats", mandats)):
        con.register("_t", pa.Table.from_pylist(rows))
        con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM _t")
        con.unregister("_t")
    return {"organes": len(organes), "acteurs": len(acteurs)}


SORTS = {"Adopté": "adopte", "Rejeté": "rejete", "Retiré": "retire", "Tombé": "tombe",
         "Non soutenu": "non-soutenu"}


def load_amendements(con: duckdb.DuckDBPyConnection, zip_path: Path, text_ref: str) -> int:
    """Amendments to one text (e.g. 'PRJLANR5L17B3210'): number, article, author, group ref, sort, text."""
    rows = []
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if f"/{text_ref}/" not in n or not n.endswith(".json"):
                continue
            a = json.loads(z.read(n))["amendement"]
            ident, cv = a["identification"], a["cycleDeVie"]
            sig = a["signataires"]
            auteur = sig.get("auteur") or {}
            div = (a.get("pointeurFragmentTexte") or {}).get("division") or {}
            etat = cv.get("etatDesTraitements") or {}
            etat_label = ((etat.get("etat") or {}).get("libelle")) or ""
            sous = _nil(etat.get("sousEtat")) or {}
            sort_raw = _nil(cv.get("sort"))
            sort = SORTS.get(sort_raw or "")
            if sort is None and etat_label == "Retiré":
                sort = "retire"
            corps = (a.get("corps") or {}).get("contenuAuteur") or {}
            rows.append({
                "uid": a["uid"],
                "number": ident["numeroLong"],
                "order": int(ident["numeroOrdreDepot"]) if str(ident.get("numeroOrdreDepot", "")).isdigit() else None,
                "organe_examen": a["examenRef"][a["examenRef"].find("PO"):].split("B")[0],
                "article": _nil(div.get("articleDesignationCourte")) or _nil(div.get("titre")) or "",
                "author_type": auteur.get("typeAuteur"),
                "author_ref": _nil(auteur.get("acteurRef")),
                "group_ref": _nil(auteur.get("groupePolitiqueRef")),
                "sort": sort,
                "etat": etat_label,
                "sous_etat": sous.get("libelle") if isinstance(sous, dict) else None,
                "irrecevable": etat_label.startswith("Irrecevable"),
                "date_depot": _nil(cv.get("dateDepot")),
                "date_sort": (_nil(cv.get("dateSort")) or "")[:10] or None,
                "dispositif": _text(corps.get("dispositif")),
                "expose": _text(corps.get("exposeSommaire")),
            })
    con.register("_t", pa.Table.from_pylist(rows))
    con.execute("CREATE OR REPLACE TABLE an_amendements AS SELECT * FROM _t")
    con.unregister("_t")
    return len(rows)


AMENDMENT_TITLE = re.compile(r"^(?:l'|l’)amendement n° ?(\S+)|^le sous-amendement n° ?(\S+)")


def load_scrutins(con: duckdb.DuckDBPyConnection, zip_path: Path, dossier: str) -> int:
    rows = []
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if not n.endswith(".json"):
                continue
            s = json.loads(z.read(n))["scrutin"]
            dl = _nil((s.get("objet") or {}).get("dossierLegislatif"))
            if not isinstance(dl, dict) or dl.get("dossierRef") != dossier:
                continue
            dec = s["syntheseVote"]["decompte"]
            m = AMENDMENT_TITLE.match(s["titre"])
            rows.append({
                "numero": int(s["numero"]),
                "date": s["dateScrutin"],
                "sort": s["sort"]["code"],
                "title": s["titre"],
                "is_amendment": bool(m),
                "is_subamendment": bool(m and m.group(2)),
                "amendment_order": (m.group(1) or m.group(2)).rstrip(",.") if m else None,
                "pour": int(dec["pour"]), "contre": int(dec["contre"]), "abstention": int(dec["abstentions"]),
            })
    con.register("_t", pa.Table.from_pylist(rows))
    con.execute("CREATE OR REPLACE TABLE an_scrutins AS SELECT * FROM _t")
    con.unregister("_t")
    return len(rows)


def today() -> str:
    return dt.date.today().isoformat()
