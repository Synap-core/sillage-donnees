"""`sillage maison`: the data house. The outputs already made (contracts, aids, accounts of the communes, council and
parliament votes, lobbying) -> five compact Parquet tables with the same keys, in out/maison/.

  organisations  one row per SIREN
  argent         who pays whom, per year, with what title (contract, aid, subsidy)
  lieux          one row per commune and year: its accounts
  decisions      a vote, a deliberation, a declared lobbying action
  propriete      who controls whom (made by another job: read if the file exists, skipped without error if not)

Rules kept from the contracts file: a ceiling or an aberrant amount is never added (`montant_fiable` holds only declared
amounts, `montant_montre_max` the largest figure shown and not added); no natural person is named (a holder or a
beneficiary keeps its name only if its SIREN is a public company: a holder verified by the register in the contracts
file, or a SIREN the register vouches for here); a title that seems to name someone is withheld.
Tidy-up checks stop the run in error: invalid keys, a total that differs from its source, a table that loses more than 5 %
of its rows against the live copy. The share of rows without a key is measured and written in maison.json.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import duckdb
import pyarrow as pa

from . import contrats as contrats_mod
from . import pistes
from . import publish as store
from .config import OUT, USER_AGENT, WAREHOUSE, connect
from .manifest import load_sources
from .snapshot import now_iso

DIR = OUT / "maison"
INFO = DIR / "maison.json"
POINTER = "maison.json"
TABLES = ("organisations", "argent", "lieux", "decisions", "propriete")
OBJECT = re.compile(rf"maison/(?:{'|'.join(TABLES)})-[0-9a-f]{{16}}\.parquet")  # the tables and nothing else: a file of leads has no name here
MAX_LOSS = 0.05
MEMORY = os.environ.get("MAISON_MEMORY", "2GB")
PROPRIETE_COLUMNS = ("siren", "lei", "nom", "relation", "mere_lei", "mere_nom", "mere_pays", "mere_siren", "raison_absence", "date", "qualite", "source")
# What the ownership job writes (propriete.COLUMNS, v2); the house keeps ten of them, one date (the last accounts, else the link's start),
# then `qualite` and `source` at the end. Two kinds of link, never mixed: accounting control (source `gleif`, relation `directe` or
# `ultime`) and direction (source `annuaire`, relation `dirigee-par` or `administree-par`: a company that runs another, not capital).
PROPRIETE_RAW = {"siren", "lei", "nom", "relation", "mere_lei", "mere_nom", "mere_pays", "mere_siren", "raison_absence", "date_comptes", "date_relation",
                 "qualite", "source"}
CONTROL_RELATIONS = ("directe", "ultime")
DIRECTION_RELATIONS = ("dirigee-par", "administree-par")
SIREN = r"\d{9}"
NO_SIREN = "000000000"  # nine digits, and nobody
BORDEAUX = "33063"  # INSEE code: the council deliberations of the Radar are Bordeaux's
# One spelling for the search: no accent, no capital, words separated by one blank (the same as service/data.py FOLD, which reads the question).
FOLD = "trim(regexp_replace(lower(strip_accents({})), '[^a-z0-9]+', ' ', 'g'))"
Result = tuple[str, bool, str]
# Title of each kind of money, and the source each comes from.
AID_TITLES = {"de-minimis": "aide", "ademe": "aide", "subvention-association": "subvention"}
AID_SOURCES = {"de-minimis": "de-minimis", "ademe": "ademe", "subvention-association": "jaune-assos"}


def address(source: str) -> str:
    return load_sources()[source].url


# ─── Reading what was already published ───────────────────────────────────────

def published_json(name: str, root: Path | None = None) -> dict | None:
    """A published page: from out/pages (a local run), else from the store. None if neither has it."""
    from .pages import DIR as PAGES

    local = (root or PAGES) / name
    if local.exists():
        return json.loads(local.read_text())
    base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not base:
        return None
    import httpx

    with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
        live = store.read_live(client, base)
        path = (live or {}).get("files", {}).get(name)
        if path is None:
            return None
        r = store._request(client, "GET", f"{base}/{path}")
        if r.status_code != 200:
            raise store.PublishError(f"{name}: HTTP {r.status_code}")
        return r.json()


def lieux_rows(main: dict, files: dict[str, bytes]) -> list[dict]:
    """One row per commune and year, from the accounts of the communes (carte.load_communes)."""
    years = main["years"]
    rows = []
    for name in sorted(files):
        shard = json.loads(files[name])
        if not isinstance(shard, dict) or not isinstance(shard.get("communes"), dict):  # communes/index.json
            continue
        for code, c in sorted(shard["communes"].items()):
            v, merged = c["values"], set(c.get("mergedYears") or [])
            group = c.get("group") or {}
            for i, y in enumerate(years):
                pop = c["population"][i] if i < len(c["population"]) else None
                dep = v.get("depenses", [None] * len(years))[i]
                if pop is None and dep is None:
                    continue
                rows.append({"code": code, "nom": c["name"], "departement": shard["department"], "annee": y, "population": pop,
                             "depenses": dep, "fonctionnement": v["fonctionnement"][i], "equipement": v["equipement"][i],
                             "personnel": v["personnel"][i], "dette": v["dette"][i], "strate": c.get("stratum"),
                             "siren": c.get("siren"), "epci_siren": group.get("siren"), "epci_nom": group.get("name"),
                             "fusion": y in merged})
    return rows


LIEUX_SCHEMA = pa.schema([("code", pa.string()), ("nom", pa.string()), ("departement", pa.string()), ("annee", pa.int16()),
                          ("population", pa.int64()), ("depenses", pa.int64()), ("fonctionnement", pa.int64()),
                          ("equipement", pa.int64()), ("personnel", pa.int64()), ("dette", pa.int64()), ("strate", pa.string()),
                          ("siren", pa.string()), ("epci_siren", pa.string()), ("epci_nom", pa.string()), ("fusion", pa.bool_())])


def decision_rows(radar: dict | None, ballots: list[dict], commune_sirens: dict[str, tuple[str | None, str | None]]) -> list[dict]:
    """Council deliberations (Radar) and public votes of the Assemblée: neither names a person."""
    rows = []
    city, metropole = commune_sirens.get(BORDEAUX, (None, None))
    for r in (radar or {}).get("decisions", {}).get("rows", []):
        who = city if r.get("body") == "ville" else metropole if r.get("body") == "metropole" else None
        rows.append({"date": r["date"], "type": f"deliberation-{r['kind']}", "siren": who, "lieu": BORDEAUX, "titre": r["object"],
                     "resultat": r.get("result"), "source": "bordeaux-deliberations", "adresse": r["url"], "ref": None})
    for b in ballots:
        rows.append({"date": b["date"], "type": f"scrutin-{b['kind']}", "siren": None, "lieu": None, "titre": b["title"],
                     "resultat": b.get("result"), "source": "an-scrutins", "adresse": b["url"], "ref": str(b.get("number"))})
    return rows


DECISIONS_SCHEMA = pa.schema([("date", pa.string()), ("type", pa.string()), ("siren", pa.string()), ("lieu", pa.string()),
                              ("titre", pa.string()), ("resultat", pa.string()), ("source", pa.string()), ("adresse", pa.string()),
                              ("ref", pa.string())])


# ─── Building ─────────────────────────────────────────────────────────────────

def stage(con: duckdb.DuckDBPyConnection, name: str, rows: list[dict], schema: pa.Schema) -> None:
    con.register("_stage", pa.Table.from_pylist(rows, schema=schema))
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT * FROM _stage")
    con.unregister("_stage")


def verify_aid_sirens(con: duckdb.DuckDBPyConnection, register: str) -> None:
    """Add to `verifiees` the beneficiaries of aids that the Sirene register says are public companies (same rule as the contracts)."""
    if register.startswith("http"):
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
    sole = contrats_mod.SOLE_TRADER
    con.execute(f"""CREATE OR REPLACE TEMP TABLE aid_register AS
        SELECT siren, bool_and(coalesce(categorieJuridiqueUniteLegale, {sole}) <> {sole}
                               AND coalesce(statutDiffusionUniteLegale, '') = 'O') AS public_company
        FROM read_parquet('{register}') WHERE siren IN (SELECT DISTINCT siren FROM aids WHERE siren IS NOT NULL) GROUP BY siren""")
    con.execute("INSERT INTO verifiees SELECT siren FROM aid_register WHERE public_company AND siren NOT IN (SELECT siren FROM verifiees)")


def build_tables(con: duckdb.DuckDBPyConnection, contrats: Path, lieux: list[dict], decisions: list[dict], *,
                 aides: bool, agora: bool, propriete: Path | None, register: str | None, detector) -> None:
    """Every table as TEMP table `t_<name>`; `c` is the contracts file."""
    con.execute(f"CREATE OR REPLACE TEMP VIEW c AS SELECT * FROM read_parquet('{contrats}')")
    stage(con, "t_lieux", lieux, LIEUX_SCHEMA)
    # SIRENs whose name may be shown: public bodies (buyers), holders the register vouches for, communes, lobbying bodies.
    con.execute(f"""CREATE OR REPLACE TEMP TABLE verifiees AS
        SELECT DISTINCT holder_siren AS siren FROM c WHERE holder_status = 'entreprise' AND regexp_full_match(holder_siren, '{SIREN}')
        UNION SELECT DISTINCT buyer_siren FROM c WHERE regexp_full_match(buyer_siren, '{SIREN}')
        UNION SELECT DISTINCT siren FROM t_lieux WHERE regexp_full_match(siren, '{SIREN}')
        UNION SELECT DISTINCT epci_siren FROM t_lieux WHERE regexp_full_match(epci_siren, '{SIREN}')""")
    if agora:
        con.execute(f"""INSERT INTO verifiees SELECT DISTINCT siren FROM agora_orgs WHERE NOT person AND regexp_full_match(siren, '{SIREN}')
                        AND siren NOT IN (SELECT siren FROM verifiees)""")
    if aides and register:
        verify_aid_sirens(con, register)
    # money
    con.execute(f"""CREATE OR REPLACE TEMP TABLE t_argent AS
        SELECT CASE WHEN regexp_full_match(buyer_siren, '{SIREN}') THEN buyer_siren END AS payeur_siren, NULL::VARCHAR AS payeur_nom,
               CASE WHEN regexp_full_match(holder_siren, '{SIREN}') THEN holder_siren END AS receveur_siren,
               year AS annee, 'contrat' AS titre, 'montant-de-contrat' AS nature, nullif(left(cpv, 2), '') AS domaine,
               buyer_dept AS departement, 'decp' AS source, count(*) AS lignes,
               coalesce(sum(amount) FILTER (WHERE quality = 'declared'), 0) AS montant_fiable,
               count(*) FILTER (WHERE quality <> 'declared') AS lignes_non_additionnees,
               max(amount) FILTER (WHERE quality <> 'declared') AS montant_montre_max
        FROM c GROUP BY ALL""")
    if aides:
        con.execute(f"""CREATE OR REPLACE TEMP TABLE aides_propres AS
            SELECT a.*, CAST(coalesce(year(a.date), a.source_year) AS SMALLINT) AS an,
                   CASE WHEN a.siren IN (SELECT siren FROM verifiees) THEN a.siren END AS siren_ok FROM aids a""")
        con.execute(f"""INSERT INTO t_argent
            SELECT NULL, grantor, siren_ok,
                   an,
                   CASE kind WHEN 'subvention-association' THEN 'subvention' ELSE 'aide' END, nature, NULL, NULL,
                   CASE kind WHEN 'de-minimis' THEN 'de-minimis' WHEN 'ademe' THEN 'ademe' ELSE 'jaune-assos' END,
                   count(*), coalesce(sum(amount) FILTER (WHERE quality = 'declared' AND nature <> 'avantage-fiscal'), 0),
                   count(*) FILTER (WHERE NOT (quality = 'declared' AND nature <> 'avantage-fiscal')),
                   max(amount) FILTER (WHERE NOT (quality = 'declared' AND nature <> 'avantage-fiscal'))
            FROM aides_propres GROUP BY kind, grantor, siren_ok, an, nature""")
    for side in ("payeur_siren", "receveur_siren"):
        con.execute(f"UPDATE t_argent SET {side} = NULL WHERE {side} = '{NO_SIREN}'")
    # places and decisions
    stage(con, "t_decisions", decisions, DECISIONS_SCHEMA)
    if agora:
        objects = [o for (o,) in con.execute("SELECT DISTINCT object FROM agora_activities WHERE object IS NOT NULL").fetchall()]
        named = [o for o in objects if detector is not None and detector.reason(o) not in (None, "property-company")]
        con.execute("CREATE OR REPLACE TEMP TABLE withheld (n INTEGER)")
        con.execute("INSERT INTO withheld VALUES (?)", [len(named)])
        con.register("_named", pa.table({"object": pa.array(named, pa.string())}))
        con.execute("CREATE OR REPLACE TEMP TABLE agora_named AS SELECT * FROM _named")
        con.unregister("_named")
        src = address("agora")
        con.execute(f"""INSERT INTO t_decisions
            SELECT coalesce(a.exercise_start, a.year::VARCHAR || '-01-01'), 'representation-interets',
                   CASE WHEN regexp_full_match(o.siren, '{SIREN}') AND NOT o.person THEN o.siren END, NULL,
                   CASE WHEN n.object IS NULL THEN left(a.object, 400) END, NULL, 'agora', '{src}', a.activity_id
            FROM agora_activities a JOIN agora_orgs o ON o.id = a.org_id LEFT JOIN agora_named n ON n.object = a.object
            WHERE NOT o.person AND (a.exercise_start IS NOT NULL OR a.year IS NOT NULL)""")
    con.execute("ALTER TABLE t_decisions ADD COLUMN id VARCHAR")
    con.execute("""UPDATE t_decisions SET id = left(sha256(concat_ws('|', source, date, type, coalesce(siren, ''), coalesce(titre, ''), adresse,
                                                                      coalesce(ref, ''))), 16)""")
    con.execute("ALTER TABLE t_decisions DROP COLUMN ref")
    # organisations: one row per SIREN, the name of the most trusted source first
    parts = [f"""SELECT buyer_siren AS siren, buyer_name AS nom, 3 AS rang, true AS acheteur, false AS titulaire, false AS commune,
                        false AS aide, false AS lobbying, buyer_dept AS departement FROM c WHERE regexp_full_match(buyer_siren, '{SIREN}')""",
             f"""SELECT holder_siren, holder_name, 3, false, true, false, false, false, NULL FROM c
                 WHERE holder_status = 'entreprise' AND regexp_full_match(holder_siren, '{SIREN}')""",
             f"""SELECT siren, nom, 1, false, false, true, false, false, departement FROM t_lieux WHERE regexp_full_match(siren, '{SIREN}')""",
             f"""SELECT epci_siren, epci_nom, 2, false, false, false, false, false, NULL FROM t_lieux WHERE regexp_full_match(epci_siren, '{SIREN}')"""]
    if aides:
        parts.append("SELECT siren_ok, beneficiary, 4, false, false, false, true, false, NULL FROM aides_propres WHERE siren_ok IS NOT NULL")
    if agora:
        parts.append(f"SELECT siren, name, 4, false, false, false, false, true, NULL FROM agora_orgs WHERE NOT person AND regexp_full_match(siren, '{SIREN}')")
    if propriete is not None:
        parts.append(f"SELECT siren, nom, 5, false, false, false, false, false, NULL FROM t_propriete WHERE regexp_full_match(siren, '{SIREN}')")
    con.execute(f"""CREATE OR REPLACE TEMP TABLE t_organisations AS
        WITH names AS (SELECT siren, nom, min(rang) AS rang, count(*) AS n, mode(departement) AS departement, bool_or(acheteur) AS acheteur,
                              bool_or(titulaire) AS titulaire, bool_or(commune) AS commune, bool_or(aide) AS aide, bool_or(lobbying) AS lobbying
                       FROM ({' UNION ALL '.join(parts)}) WHERE nom IS NULL OR regexp_matches(nom, '\\p{{L}}') GROUP BY siren, nom)
        SELECT siren, arg_min(nom, (rang, -n)) FILTER (WHERE nom IS NOT NULL) AS nom, mode(departement) AS departement,
               bool_or(acheteur) AS acheteur, bool_or(titulaire) AS titulaire, bool_or(commune) AS commune,
               bool_or(aide) AS beneficiaire_aide, bool_or(lobbying) AS representant_interets,
               siren IN (SELECT siren FROM verifiees) AS nom_verifie
        FROM names GROUP BY siren""")
    con.execute("ALTER TABLE t_decisions ADD COLUMN mots VARCHAR")
    con.execute(f"UPDATE t_decisions SET mots = {FOLD.format('titre')}")
    # a name is shown only for a verified SIREN
    con.execute(f"DELETE FROM t_organisations WHERE siren = '{NO_SIREN}'")
    con.execute("UPDATE t_organisations SET nom = NULL WHERE NOT nom_verifie")
    con.execute("ALTER TABLE t_organisations DROP COLUMN nom_verifie")
    con.execute("ALTER TABLE t_organisations ADD COLUMN mots VARCHAR")
    con.execute(f"UPDATE t_organisations SET mots = {FOLD.format('nom')}")


def read_propriete(con: duckdb.DuckDBPyConnection, path: Path | None) -> Path | None:
    """The table made by the ownership job: used if it is there, with the exact columns; absent is not an error."""
    if path is None or not path.exists():
        return None
    cols = tuple(c for c, *_ in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall())
    if cols == PROPRIETE_COLUMNS:
        chosen = "*"
    elif PROPRIETE_RAW <= set(cols):
        chosen = ", ".join(PROPRIETE_COLUMNS[:9]) + ", coalesce(date_comptes, date_relation) AS date, qualite, source"
    else:
        raise ValueError(f"propriete: columns {cols} are not {PROPRIETE_COLUMNS}, nor those of the ownership job")
    con.execute(f"CREATE OR REPLACE TEMP TABLE t_propriete AS SELECT {chosen} FROM read_parquet('{path}')")
    mixed = con.execute("SELECT count(*) FROM t_propriete WHERE NOT ((source = 'gleif' AND relation IN ('directe', 'ultime')) "
                        "OR (source = 'annuaire' AND relation IN ('dirigee-par', 'administree-par')))").fetchone()[0]
    if mixed:
        raise ValueError(f"propriete: {mixed} rows mix control (gleif: directe, ultime) and direction (annuaire: dirigee-par, administree-par)")
    return path


# ─── Checks ───────────────────────────────────────────────────────────────────

def one(con: duckdb.DuckDBPyConnection, q: str):
    return con.execute(q).fetchall()[0]


def verify(con: duckdb.DuckDBPyConnection, contrats: Path, *, aides: bool, prop: bool, previous: dict | None) -> tuple[list[Result], dict]:
    out: list[Result] = []
    # keys are valid
    bad = one(con, f"""SELECT count(*) FROM t_argent WHERE (payeur_siren IS NOT NULL AND NOT regexp_full_match(payeur_siren, '{SIREN}'))
                          OR (receveur_siren IS NOT NULL AND NOT regexp_full_match(receveur_siren, '{SIREN}'))""")[0]
    bad += one(con, f"SELECT count(*) FROM t_organisations WHERE NOT regexp_full_match(siren, '{SIREN}')")[0]
    bad += one(con, f"SELECT count(*) FROM t_decisions WHERE siren IS NOT NULL AND NOT regexp_full_match(siren, '{SIREN}')")[0]
    dup = one(con, "SELECT count(*) - count(DISTINCT siren) FROM t_organisations")[0]
    out.append(("maison: valid keys, one row per SIREN", bad == 0 and dup == 0, f"{bad} invalid, {dup} duplicated"))
    # totals equal their sources
    a, b = one(con, "SELECT coalesce(sum(montant_fiable), 0) FROM t_argent WHERE source = 'decp'")[0], \
        one(con, f"SELECT coalesce(sum(amount), 0) FROM read_parquet('{contrats}') WHERE quality = 'declared'")[0]
    n, m = one(con, "SELECT coalesce(sum(lignes), 0) FROM t_argent WHERE source = 'decp'")[0], one(con, "SELECT count(*) FROM c")[0]
    out.append(("maison: contracts total and rows = the file", abs(a - b) <= max(1, b * 1e-9) and n == m, f"{a:.0f} / {b:.0f}, {n} / {m} rows"))
    if aides:
        a, b = one(con, "SELECT coalesce(sum(montant_fiable), 0) FROM t_argent WHERE titre <> 'contrat'")[0], one(
            con, "SELECT coalesce(sum(amount) FILTER (WHERE quality = 'declared' AND nature <> 'avantage-fiscal'), 0) FROM aids")[0]
        n, m = one(con, "SELECT coalesce(sum(lignes), 0) FROM t_argent WHERE titre <> 'contrat'")[0], one(con, "SELECT count(*) FROM aids")[0]
        out.append(("maison: aids total and rows = the warehouse", abs(a - b) <= max(1, b * 1e-9) and n == m, f"{a:.0f} / {b:.0f}, {n} / {m} rows"))
    out.append(("maison: lieux unique per commune and year", one(con, "SELECT count(*) - count(DISTINCT (code, annee)) FROM t_lieux")[0] == 0, ""))
    out.append(("maison: decisions have unique ids", one(con, "SELECT count(*) - count(DISTINCT id) FROM t_decisions")[0] == 0, ""))
    leaks = one(con, "SELECT count(*) FROM t_organisations WHERE nom IS NOT NULL AND siren NOT IN (SELECT siren FROM verifiees)")[0]
    out.append(("maison: no name outside verified SIRENs", leaks == 0, f"{leaks}"))
    # share of rows without a key: measured and published
    counts = {t: one(con, f"SELECT count(*) FROM t_{t}")[0] for t in TABLES if t != "propriete" or prop}
    lignes = one(con, "SELECT sum(lignes) FROM t_argent")[0] or 1
    nokey = {
        "argent.payeur_siren": one(con, "SELECT coalesce(sum(lignes) FILTER (WHERE payeur_siren IS NULL), 0) FROM t_argent")[0] / lignes,
        "argent.receveur_siren": one(con, "SELECT coalesce(sum(lignes) FILTER (WHERE receveur_siren IS NULL), 0) FROM t_argent")[0] / lignes,
        "decisions.siren": one(con, "SELECT count(*) FILTER (WHERE siren IS NULL) / greatest(count(*), 1) FROM t_decisions")[0],
        "lieux.siren": one(con, "SELECT count(*) FILTER (WHERE siren IS NULL) / greatest(count(*), 1) FROM t_lieux")[0],
        "organisations.nom": one(con, "SELECT count(*) FILTER (WHERE nom IS NULL) / greatest(count(*), 1) FROM t_organisations")[0],
    }
    for source, share in con.execute("SELECT source, sum(lignes) FILTER (WHERE receveur_siren IS NULL) / sum(lignes) FROM t_argent GROUP BY 1").fetchall():
        nokey[f"argent.receveur_siren[{source}]"] = share or 0.0
    # nothing lost against the live copy
    if previous:
        for t, before in (previous.get("tables") or {}).items():
            now = counts.get(t)
            if now is not None and before["rows"] and now < before["rows"] * (1 - MAX_LOSS):
                out.append((f"maison: {t} keeps its rows", False, f"{before['rows']} -> {now}"))
    if not any(n_.endswith("keeps its rows") for n_, _, _ in out):
        out.append(("maison: no table lost over 5 % of its rows", True, "checked against the live copy" if previous else "no live copy to compare"))
    return out, {"rows": counts, "sansCle": {k: round(v, 4) for k, v in nokey.items()}}


def write_tables(con: duckdb.DuckDBPyConnection, dest: Path, tables: list[str]) -> dict[str, dict]:
    dest.mkdir(parents=True, exist_ok=True)
    order = {"organisations": "siren", "argent": "annee, payeur_siren, receveur_siren, titre", "lieux": "code, annee",
             "decisions": "date, type, id", "propriete": "siren"}
    info = {}
    for t in tables:
        tmp = dest / f"{t}.parquet"
        con.execute(f"COPY (SELECT * FROM t_{t} ORDER BY {order[t]}) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")
        body = tmp.read_bytes()
        info[t] = {"rows": one(con, f"SELECT count(*) FROM t_{t}")[0], "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    return info


def run(dest: Path = DIR, contrats: Path = contrats_mod.FILE, *, warehouse: Path = WAREHOUSE, propriete: Path | None = None,
        register: str | None = None, previous: dict | None = None, detector=None, with_aids: bool = True,
        with_agora: bool = True) -> list[Result]:
    """Build, check, then write. A table that failed a check is never left on disk."""
    from . import carte, warehouse as w
    from .snapshot import require

    if detector is None and with_agora:
        detector = default_detector()
    propriete = propriete if propriete is not None else dest.parent / "propriete" / "propriete.parquet"
    main, files, origin = carte.load_communes()
    radar = published_json("radar.json")
    votes = published_json("votes.json")
    ballots: list[dict] = []
    for shard in (votes or {}).get("ballots", {}).get("shards", []):
        doc = published_json(shard["file"])
        ballots += (doc or {}).get("ballots", [])
    con = connect(None)
    con.execute(f"SET memory_limit='{MEMORY}'")
    try:
        lieux = lieux_rows(json.loads(main), files)
        by_code = {r["code"]: (r["siren"], r["epci_siren"]) for r in lieux}
        aides = False
        if with_aids:
            mans = {s: require(s)[0] for s in ("de-minimis", "ademe", "jaune-assos")}
            w.load_aids(con, mans["de-minimis"], mans["ademe"], mans["jaune-assos"])
            aides = True
        agora = False
        if with_agora:
            w.load_agora(con, require("agora")[0])
            agora = True
        sources = {"communes": {"date": json.loads(main).get("generatedAt")}, "radar": {"date": (radar or {}).get("generatedAt")},
                   "votes": {"date": (votes or {}).get("generatedAt")}}
        if contrats_mod.INFO.exists():
            sources["contrats"] = {"date": json.loads(contrats_mod.INFO.read_text()).get("generatedAt")}
        for sid in (["de-minimis", "ademe", "jaune-assos"] if aides else []) + (["agora"] if agora else []):
            man = require(sid)[1]
            sources[sid] = {"date": man.lastUpdated or man.fetchedAt[:10]}
        prop = read_propriete(con, propriete)
        build_tables(con, contrats, lieux, decision_rows(radar, ballots, by_code), aides=aides, agora=agora, propriete=prop,
                     register=register, detector=detector)
        results, measured = verify(con, contrats, aides=aides, prop=prop is not None, previous=previous)
        results.append(("maison: sources", True, f"communes {origin}; aids {aides}; lobbying {agora}; propriete {'read' if prop else 'absent'}"))
        if not all(ok for _, ok, _ in results):
            shutil_rm(dest)
            return results
        tables = [t for t in TABLES if t != "propriete" or prop is not None]
        info = write_tables(con, dest, tables)
        withheld = one(con, "SELECT n FROM withheld")[0] if agora else 0
    finally:
        con.close()
    for t in tables:
        info[t]["sansCle"] = {k.split(".", 1)[1]: v for k, v in measured["sansCle"].items() if k.startswith(t + ".")}
    INFO.parent.mkdir(parents=True, exist_ok=True)
    (dest / "maison.json").write_text(json.dumps({
        "version": 1, "generatedAt": now_iso(), "tables": info, "sansCle": measured["sansCle"],
        "propriete": "lue" if prop else "absente (table faite par un autre travail)",
        "titresMasques": withheld, "sources": sources, "adresses": pistes.addresses_of_sources()}, ensure_ascii=False, indent=1))
    return results


def default_detector():
    """The same rule as the contracts file: a title that seems to name someone is withheld."""
    from . import radar
    from .personnes import Detector, first_names
    from .snapshot import require

    return Detector([], first_names(r[radar.PRENOM] for r in radar.read_rows(require(radar.SRC_CM)[0])))


def fetch_contrats(base: str, folder: Path) -> Path:
    """The contracts file of the store (its pointer contrats.json), checked against its fingerprint."""
    import httpx

    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=300, headers={"user-agent": USER_AGENT}, follow_redirects=True) as client:
        info = client.get(f"{base}/contrats.json").raise_for_status().json()
        target, digest = folder / "contrats.parquet", hashlib.sha256()
        with client.stream("GET", f"{base}/{info['file']}") as r, target.open("wb") as out:
            r.raise_for_status()
            for chunk in r.iter_bytes():
                digest.update(chunk)
                out.write(chunk)
    if digest.hexdigest() != info["sha256"]:
        target.unlink()
        raise store.PublishError("the contracts file of the store is not the one its pointer describes")
    (folder / "contrats.json").write_text(json.dumps(info))
    return target


def shutil_rm(dest: Path) -> None:
    for t in TABLES:
        (dest / f"{t}.parquet").unlink(missing_ok=True)
    (dest / "maison.json").unlink(missing_ok=True)


def live_pointer() -> dict | None:
    base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not base:
        return None
    import httpx

    with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
        r = store._request(client, "GET", f"{base}/{POINTER}")
        return r.json() if r.status_code == 200 else None


def publish(dry_run: bool = False, allow_shrink: bool = False) -> None:
    """The files first, the pointer last. Same care as the contracts file: never older, never smaller by over 5 %."""
    token, base = os.environ.get("BLOB_READ_WRITE_TOKEN", ""), os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not dry_run and not (token and base):
        raise store.PublishError("BLOB_READ_WRITE_TOKEN and SILLAGE_DATA_URL must be set (or use --dry-run)")
    if not INFO.exists():
        raise store.PublishError(f"{INFO} missing: run `sillage maison`")
    info = json.loads(INFO.read_text())
    bodies = {t: (INFO.parent / f"{t}.parquet").read_bytes() for t in info["tables"]}
    for t, body in bodies.items():
        if hashlib.sha256(body).hexdigest() != info["tables"][t]["sha256"]:
            raise store.PublishError(f"{t}.parquet is not the file {INFO} describes: run `sillage maison` again")
    live = live_pointer() if base else None
    if live:
        store.refuse_older(live, info, POINTER)
        for t, before in live.get("tables", {}).items():
            now = info["tables"].get(t)
            if not allow_shrink and (now is None or now["rows"] < before["rows"] * (1 - MAX_LOSS)):
                raise store.PublishError(f"maison.{t} would go from {before['rows']} to {now and now['rows']} rows (--allow-shrink to accept)")
    files = {t: f"maison/{t}-{info['tables'][t]['sha256'][:16]}.parquet" for t in bodies}
    if odd := [f for f in files.values() if not OBJECT.fullmatch(f)]:
        raise store.PublishError(f"not a table of the house, nothing sent: {odd}")
    pointer = info | {"files": files, "previous": live.get("files") if live else None}
    print("maison: " + ", ".join(f"{t} {info['tables'][t]['rows']} rows" for t in bodies))
    if live and live.get("files") == files:
        print("maison unchanged: nothing written")
        return
    if dry_run:
        print("dry run: nothing written")
        return
    with __import__("httpx").Client(timeout=300, headers={"user-agent": USER_AGENT}) as client:
        for t, path in files.items():
            store.put(client, token, base, path, bodies[t], store.OBJECT_MAX_AGE, "application/vnd.apache.parquet")
        store.put(client, token, base, POINTER, json.dumps(pointer, ensure_ascii=False).encode(), store.CURRENT_MAX_AGE)
        print(f"published: {base}/{POINTER}")
        keep = set(files.values()) | set((pointer["previous"] or {}).values())
        gone = [b["url"] for b in store.list_objects(client, token, "maison/")
                if b["pathname"] not in keep and OBJECT.fullmatch(b["pathname"]) and b["url"] == f"{base}/{b['pathname']}"]
        if gone:
            store._api(client, token, "POST", "delete", json={"urls": gone})
            print(f"{len(gone)} older file(s) deleted")
