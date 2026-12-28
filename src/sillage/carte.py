"""`sillage carte`: the map of public money → out/pages/carte.json and carte/<département>.json (contract/carte.ts).

Three things are put side by side, none of them ranked or scored:
  - the public contracts of `out/contrats/contrats.parquet` (declared amounts only), placed where the buyer is;
  - the accounts of the communes (`sillage communes`), summed by département, with the median of each size class;
  - the national spending by function (Eurostat gov_10a_exp, the same snapshot as `public-spending.json`).

Buyers and companies get their address from the DECP snapshot itself (it carries the Sirene coordinates). A contract is
declared by every buyer of a joint purchase: `redeclared` keeps one of them. The files are written only if every check
passes. The input of the communes is, in this order: the written page, the OFGL snapshot, the published store.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

import duckdb

from . import models_carte as m
from .check import FORBIDDEN_WORDS
from .collectors.eurostat import jsonstat_rows
from .config import AGGREGATES, OUT, connect
from .manifest import load_sources
from .pages import DIR
from .snapshot import now_iso, require

SRC_DECP, SRC_COMMUNES, SRC_COFOG = "decp", "ofgl-communes", "eurostat-cofog"
FILE = DIR / "carte.json"
CONTRATS = OUT / "contrats" / "contrats.parquet"
COMPANIES = AGGREGATES / "companies" / "index.json"
Result = tuple[str, bool, str]

TOP = 8                      # holders kept per buyer and per département (contract/carte.ts)
MAX_DEPT_BYTES = 300_000     # a département file; `top` is cut until it fits
MAX_MAIN_BYTES = 200_000
MIN_BUYERS = 15_000          # 19 417 buyers with a declared contract in the 2024-2026 window
MIN_LOCATED = 0.80           # share of buyers with an address (88.8 % on 2026-12-23)
MAX_OTHER = 0.15             # share (by amount) of buyers that fit no kind (10.9 % on 2026-12-23)
MAX_REDECLARED = 0.02        # a rule that removes more than 2 % of the declared euros is no longer the rule (0.45 %)
GROUP_MIN_LOT = 100_000      # euros: a lot below this is never taken for a redeclaration
GROUP_MIN_LOTS = 3           # lots two buyers must share before one of them is dropped
FIRST_NATIONAL_YEAR = 2018
# 2024 national spending, Md€ (Eurostat gov_10a_exp, update of 2026-10-21), to the 0.1 Md€ they are published at
NATIONAL_2024 = {"retraites": 432.6, "sante": 261.2, "solidarite": 260.5, "interets": 58.9, "defense": 54.2, "total": 1671.8}

# Where the French territory is (lat min, lat max, lon min, lon max): the five overseas départements, the other overseas
# collectivities, and the mainland with Corsica. A point outside every box is not published.
BOXES = [(41.0, 51.5, -5.5, 10.0), (15.8, 16.7, -62.0, -60.8), (14.3, 15.0, -61.3, -60.7), (1.5, 6.0, -55.0, -51.0),
         (-21.6, -20.7, 55.0, 56.0), (-13.2, -12.4, 44.8, 45.5), (46.6, 47.3, -56.6, -56.0), (17.7, 18.2, -63.3, -62.7),
         (-14.5, -13.0, -178.5, -176.0), (-28.0, -7.0, -155.0, -134.0), (-23.0, -19.0, 163.0, 169.0)]

RULE_REDECLARED = (f"Achats groupés déclarés plusieurs fois : quand plusieurs organismes déclarent les mêmes lots "
                   f"(même entreprise, même montant d'au moins {GROUP_MIN_LOT:,} €, sur au moins {GROUP_MIN_LOTS} lots), "
                   f"un seul est gardé.").replace(f"{GROUP_MIN_LOT:,}", f"{GROUP_MIN_LOT:,}".replace(",", " "))
RULE_NO_PLACE = "Contrats d'un organisme dont le département ou la date de signature n'est pas publié."
RULE_CEILING = "Plafonds : montant d'un accord-cadre ou partagé entre plusieurs entreprises, ce n'est pas une dépense."
RULE_ABERRANT = "Montants jugés faux : une valeur impossible ou une erreur de saisie évidente."

# ─── The kind of a buyer ───────────────────────────────────────────────────────

# The category of the Sirene register when the buyer has one, then the name. The first match wins.
SANTE = re.compile(r"\b(hopital|hopitaux|hospitalier\w*|chu|chr|chru|ch|ehpad|clinique|sante|medico|maison de retraite|"
                   r"retraite|resah|ght|assistance publique|ap hp|sanitaire|medical|residence autonomie|handicap\w*|"
                   r"pharmacie|soins|ccas|centre communal d action sociale|action sociale|etablissement francais du sang|"
                   r"gustave roussy|cancer|centre de lutte)\b")
ECOLE = re.compile(r"\b(ecoles?|college|colleges|lycees?|universit\w*|crous|rectorat|academie|enseignement|iut|eple|"
                   r"etudiant\w*|campus|polytechni\w*|formation|apprentissage|creches?)\b")
LOGEMENT = re.compile(r"\b(habitat|hlm|logements?|oph|opac|habitations?|seqens|domofrance|vilogia|clairsienne|mesolia|"
                      r"batigere|erilia|immobiliere|immobilier|h l m|logeo|clesence|neotoa|arcade|foyer|societe de coordination|"
                      r"in li|domial|inolya|neolia|domanys|erigere|estoria|assemblia|loge gbm|idelians)\b")
MAIRIE = re.compile(r"^(commune|ville|mairie|centre communal|municipalite)\b")
ETAT = re.compile(r"\b(ministere|prefecture|direction|etat|armee|armees|gendarmerie|police|douane|douanes|justice|tribunal|"
                  r"cour|agence|institut national|institut francais|etablissement public national|inrae|cnrs|inserm|cea|"
                  r"onf|ademe|ugap|union des groupements d achats publics|dgea|economat|grand port maritime|"
                  r"caisse des depots|operateur du patrimoine|societe du canal|bibliotheque nationale|caisse nationale|"
                  r"union de recouvrement|france travail|franceagrimer|centre national|inst nat|ets public|etab public|"
                  r"etablissement public|musee|monuments nationaux|france televisions)\b")
COLLECTIVITE = re.compile(r"\b(communaute|metropole|agglomeration|agglo|syndicat\w*|departement\w*|region|conseil|sdis|sivom|"
                          r"sivu|eurometropole|cc|ca|cu|pays|collectivite|territoire|parc naturel|pnr|smictom|sictom|eau|"
                          r"energies?|regie|transports?|mobilites|spl|sem|societe publique locale|"
                          r"societe d economie mixte|sembreizh|semaeb|alter|soregies|srd|triselec|samoa|amena)\b")
BY_CATEGORY = {"Commune": "mairie", "Groupement de communes": "collectivite", "Syndicat mixte": "collectivite",
               "Département": "collectivite", "Département outre-mer": "collectivite", "Région": "collectivite",
               "État": "etat", "Établissement hospitalier": "sante"}


def plain(text: str | None) -> str:
    """Lower case, no accent, words separated by one blank."""
    ascii_ = unicodedata.normalize("NFKD", (text or "").lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", ascii_).strip()


def kind_of(name: str | None, category: str | None) -> str:
    n = plain(name)
    for kind, pattern in (("sante", SANTE), ("ecole", ECOLE), ("logement", LOGEMENT)):
        if pattern.search(n):
            return kind
    if category in BY_CATEGORY:
        return BY_CATEGORY[category]
    for kind, pattern in (("mairie", MAIRIE), ("etat", ETAT), ("collectivite", COLLECTIVITE)):
        if pattern.search(n):
            return kind
    return "autre"


# ─── Places ────────────────────────────────────────────────────────────────────

def inside(lat: float, lon: float) -> bool:
    return any(a <= lat <= b and c <= lon <= d for a, b, c, d in BOXES)


def place(lat: float | None, lon: float | None) -> tuple[list[float] | None, str]:
    """([lon, lat] to 4 decimals or None, "ok" | "none" | "swapped" | "outside"). A swapped pair is put right."""
    if lat is None or lon is None:
        return None, "none"
    if inside(lat, lon):
        return [round(lon, 4), round(lat, 4)], "ok"
    if inside(lon, lat):
        return [round(lat, 4), round(lon, 4)], "swapped"
    return None, "outside"


def department_of(code: str | None, commune_code: str | None) -> str | None:
    """The département as published, else the one the commune's code starts with."""
    if code:
        return code
    if commune_code and re.fullmatch(r"\d[\dAB]\d{3}", commune_code):
        return commune_code[:3] if commune_code[:2] in ("97", "98") else commune_code[:2]
    return None


# ─── Joint purchases declared by several buyers ────────────────────────────────

def redeclared(con: duckdb.DuckDBPyConnection) -> tuple[list[int], int]:
    """Row numbers (`rn` of the table `c`) to leave out, and how many buyers lose at least one row.

    Two buyers are linked when they declare at least GROUP_MIN_LOTS identical lots: the same company, the same
    amount, at least GROUP_MIN_LOT euros. A group of linked buyers keeps one of them: the one that declares most of the
    shared lots, then the earliest, then the lowest SIRET. A shared lot is kept once, with that buyer if it declares it.
    The other lots of the others (what they bought alone) stay.
    """
    con.execute(f"""CREATE OR REPLACE TEMP TABLE lots AS
        SELECT rn, buyer_siret AS b, holder_siren AS h, amount AS a, notified FROM c
        WHERE quality = 'declared' AND holder_siren IS NOT NULL AND amount >= {GROUP_MIN_LOT}""")
    pairs = con.execute(f"""SELECT x.b, y.b FROM lots x JOIN lots y ON x.h = y.h AND x.a = y.a AND x.b < y.b
                            GROUP BY x.b, y.b HAVING count(DISTINCT (x.h, x.a)) >= {GROUP_MIN_LOTS}""").fetchall()
    if not pairs:
        return [], 0
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(a)] = find(b)
    groups: dict[str, set[str]] = defaultdict(set)
    for x in list(parent):
        groups[find(x)].add(x)
    rows = con.execute("SELECT rn, b, h, a, notified FROM lots ORDER BY notified, b, rn").fetchall()
    by_group: dict[str, dict[tuple, list]] = defaultdict(lambda: defaultdict(list))
    for rn, b, h, a, notified in rows:
        if b in parent:
            by_group[find(b)][(h, a)].append((rn, b, notified))
    dropped: list[int] = []
    losers: set[str] = set()
    for root, keys in by_group.items():
        shared = {k: v for k, v in keys.items() if len({b for _, b, _ in v}) >= 2}
        count: dict[str, int] = defaultdict(int)
        first: dict[str, date] = {}
        for v in shared.values():
            for b in {b for _, b, _ in v}:
                count[b] += 1
            for _, b, notified in v:
                first[b] = min(first.get(b, notified), notified)
        order = lambda b: (-count.get(b, 0), first.get(b, date.max), b)  # noqa: E731
        keeper = min(groups[root], key=order)
        for v in shared.values():
            winner = min({b for _, b, _ in v}, key=lambda b: (b != keeper, *order(b)))
            for rn, b, _ in v:
                if b != winner:
                    dropped.append(rn)
                    losers.add(b)
    return sorted(dropped), len(losers)


# ─── Reading ───────────────────────────────────────────────────────────────────

def communes_from_store(base: str) -> tuple[bytes, dict[str, bytes]]:
    """The published `communes.json` and its shards."""
    import httpx

    from . import publish as store
    from .config import USER_AGENT

    with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
        live = store.read_live(client, base)
        files = (live or {}).get("files", {})
        if "communes.json" not in files:
            raise ValueError("le magasin ne publie pas encore les comptes des communes")

        def get(name: str) -> bytes:
            r = store._request(client, "GET", f"{base}/{files[name]}")
            if r.status_code != 200:
                raise ValueError(f"{name} : HTTP {r.status_code}")
            return r.content

        main = get("communes.json")
        return main, {d["file"]: get(d["file"]) for d in json.loads(main)["departments"]}


def load_communes(root: Path | None = None) -> tuple[bytes, dict[str, bytes], str]:
    """(communes.json, shards, where they come from)."""
    from . import communes

    root = root or DIR
    if (root / "communes.json").exists():
        main, files = communes.read_files(root)  # type: ignore[misc]
        return main, files, "out/pages/communes.json"
    try:
        path, man = require(communes.SRC)
    except FileNotFoundError:
        path = None
    if path is not None:
        main, files = communes.derive(*communes.read(path), man.lastUpdated or man.fetchedAt[:10])
        return main, files, f"instantané {communes.SRC} du {man.fetchedAt[:10]}"
    base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not base:
        raise ValueError("pas de comptes de communes : lancer `sillage communes`, ou donner SILLAGE_DATA_URL")
    main, files = communes_from_store(base)
    return main, files, "magasin publié"


def national(rows) -> dict[str, dict[str, int]]:
    """National spending by function, euros, every year where the seven series are all published."""
    v = {(r["cofog99"], r["time"]): r["value"] for r in rows
         if r["unit"] == "MIO_EUR" and r["na_item"] == "TE" and r["geo"] == "FR" and r["sector"] == "S13"}
    out: dict[str, dict[str, int]] = {}
    for year in sorted({t for _, t in v}):
        if int(year) < FIRST_NATIONAL_YEAR:
            continue
        need = ("GF1002", "GF1003", "GF07", "GF10", "GF0107", "GF02", "TOTAL")
        if any(v.get((c, year)) is None for c in need):
            continue
        g = lambda c: v[(c, year)] * 1e6  # noqa: E731, B023
        out[year] = {"retraites": round(g("GF1002") + g("GF1003")), "sante": round(g("GF07")),
                     "solidarite": round(g("GF10") - g("GF1002") - g("GF1003")), "interets": round(g("GF0107")),
                     "defense": round(g("GF02")), "total": round(g("TOTAL"))}
    return out


def accounts(main: dict, shards: dict[str, dict]) -> tuple[dict[str, dict], dict, dict]:
    """(département rows without contracts, medians by size class, strata) from the pages of the communes."""
    from .communes import STRATA

    n = len(main["years"])
    rows: dict[str, dict] = {}
    per_head: dict[tuple[str, str, int], list[float]] = defaultdict(list)
    for d in main["departments"]:
        row = {"code": d["code"], "name": d["name"], "population": [0] * n, "depenses": [0] * n, "equipement": [0] * n,
               "dette": [0] * n}
        for c in shards[d["code"]]["communes"].values():
            for i in range(n):
                pop = c["population"][i]
                row["population"][i] += pop or 0
                for k in ("depenses", "equipement", "dette"):
                    value = c["values"][k][i]
                    row[k][i] += value or 0
                    if value is not None and pop:
                        per_head[(c["stratum"], k, i)].append(value / pop)
        rows[d["code"]] = row
    import statistics

    medians = {s: {k: [round(statistics.median(per_head[(s, k, i)])) if per_head[(s, k, i)] else 0 for i in range(n)]
                   for k in ("depenses", "equipement", "dette")} for s in STRATA}
    return rows, medians, dict(STRATA)


# ─── The derivation ────────────────────────────────────────────────────────────

def split_sql() -> str:
    """works = CPV division 45, supplies = 01-44 and 48, services = the rest (and what has no CPV)."""
    return ("CASE WHEN left(cpv, 2) = '45' THEN 0 WHEN try_cast(left(cpv, 2) AS INTEGER) BETWEEN 1 AND 44 "
            "OR left(cpv, 2) = '48' THEN 1 ELSE 2 END")


def add_split(target: dict, year: str, k: int, amount: float, n: int) -> None:
    cell = target.setdefault(year, [0, 0, 0, 0])
    cell[k] += round(amount)
    cell[3] += n


def modal(con: duckdb.DuckDBPyConnection, name: str, source: str, key: str, values: dict[str, str]) -> None:
    """TEMP TABLE `name`(k, <column>...): per key, the most frequent non-null value of each column, ties to the smallest.

    DuckDB's own `mode` breaks ties in an order that changes from one run to the next.
    """
    for col, expr in values.items():
        con.execute(f"""CREATE OR REPLACE TEMP TABLE {name}_{col} AS
            SELECT k, v FROM (SELECT {key} AS k, {expr} AS v, count(*) AS n FROM {source} GROUP BY 1, 2) WHERE v IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY k ORDER BY n DESC, v) = 1""")
    joins = " ".join(f"LEFT JOIN {name}_{col} ON {name}_{col}.k = keys.k" for col in values)
    cols = ", ".join(f"{name}_{col}.v AS {col}" for col in values)
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT keys.k, {cols} FROM "
                f"(SELECT DISTINCT {key} AS k FROM {source}) keys {joins}")


def company_name(name: str | None) -> str:
    """The company, without the branch in brackets: « Fayat Bâtiment (Fayat Bâtiment Pays de la Loire) » names one branch among many."""
    text = " ".join((name or "").split())
    return re.sub(r"\s*\([^()]*\)$", "", text) or text


def holder_rows(con: duckdb.DuckDBPyConnection, decp: Path) -> tuple[dict, dict]:
    """(top holders of each buyer, top holders of each département), with name, address and département of each."""
    top = con.execute(f"""
        SELECT buyer_siret, holder_siren, sum(CAST(round(amount * 100) AS BIGINT)) / 100.0 AS amt, count(DISTINCT id)
        FROM kept WHERE holder_status = 'entreprise' AND holder_siren IS NOT NULL GROUP BY buyer_siret, holder_siren
        QUALIFY row_number() OVER (PARTITION BY buyer_siret ORDER BY round(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0) DESC, holder_siren) <= {TOP}
        ORDER BY buyer_siret, amt DESC, holder_siren""").fetchall()
    dtop = con.execute(f"""
        SELECT dep, holder_siren, sum(CAST(round(amount * 100) AS BIGINT)) / 100.0 AS amt, count(DISTINCT (id, buyer_siret))
        FROM kept WHERE holder_status = 'entreprise' AND holder_siren IS NOT NULL GROUP BY dep, holder_siren
        QUALIFY row_number() OVER (PARTITION BY dep ORDER BY round(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0) DESC, holder_siren) <= {TOP}
        ORDER BY dep, amt DESC, holder_siren""").fetchall()
    sirens = sorted({r[1] for r in top} | {r[1] for r in dtop})
    con.execute("CREATE OR REPLACE TEMP TABLE wanted (siren VARCHAR)")
    con.executemany("INSERT INTO wanted VALUES (?)", [(s,) for s in sirens])
    con.execute("""CREATE OR REPLACE TEMP TABLE kh AS SELECT holder_siren, holder_name FROM kept
                   WHERE holder_siren IN (SELECT siren FROM wanted)""")
    modal(con, "hn", "kh", "holder_siren", {"name": "holder_name"})
    names = dict(con.execute("SELECT k, name FROM hn").fetchall())
    con.execute(f"""CREATE OR REPLACE TEMP TABLE ht AS
        SELECT acheteur_id AS buyer, bd.dep AS bdep, substr(titulaire_id, 1, 9) AS siren,
               CASE WHEN titulaire_latitude IS NOT NULL AND titulaire_longitude IS NOT NULL
                    THEN titulaire_latitude::VARCHAR || ',' || titulaire_longitude::VARCHAR END AS ll,
               titulaire_departement_code AS dep
        FROM read_parquet('{decp}') JOIN bd ON bd.siret = acheteur_id WHERE titulaire_typeIdentifiant = 'SIRET'
          AND substr(titulaire_id, 1, 9) IN (SELECT siren FROM wanted)""")
    # The branch that signed with THIS buyer (or in this département), never the company's busiest branch in the country:
    # a line drawn from Bordeaux to Marseille for a contract signed next door would be false.
    where: dict[tuple[str, str], tuple] = {}
    for source in ("buyer", "bdep"):
        modal(con, "hw", "ht", f"{source} || '|' || siren", {"place": "ll || '|' || coalesce(dep, '')", "dep": "dep"})
        for k, spot, dep in con.execute("SELECT k, place, dep FROM hw WHERE k IS NOT NULL").fetchall():
            ll, spot_dep = spot.split("|") if spot else (None, dep)
            where[tuple(k.split("|"))] = (ll, spot_dep or dep)
    return {"buyer": top, "dept": dtop}, {"names": names, "where": where}


def derive(contrats: Path, decp: Path, communes_main: bytes, communes_files: dict[str, bytes], cofog_rows,
           companies: set[str], dates: dict[str, str], generated_at: str | None = None) -> tuple[bytes, dict[str, bytes], dict]:
    """(carte.json, {carte/<dep>.json: bytes}, what was measured). `dates`: source date by decp, communes, cofog."""
    con = connect()
    stats: dict = {"coords": defaultdict(int), "kinds": defaultdict(float), "kinds_n": defaultdict(int)}
    try:
        con.execute(f"CREATE TEMP TABLE c AS SELECT row_number() OVER () AS rn, * FROM read_parquet('{contrats}')")
        decl = con.execute("SELECT count(*), coalesce(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, 0), count(DISTINCT buyer_siret) FROM c "
                           "WHERE quality = 'declared'").fetchall()[0]
        stats["declared"] = {"rows": decl[0], "amount": decl[1], "buyers": decl[2]}
        drop, drop_buyers = redeclared(con)
        con.execute("CREATE TEMP TABLE dropped (rn BIGINT)")
        con.executemany("INSERT INTO dropped VALUES (?)", [(r,) for r in drop])
        stats["redeclared"] = con.execute("SELECT count(*), coalesce(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, 0) FROM c WHERE rn IN (SELECT rn FROM dropped)").fetchall()[0]
        # one row per buyer: its place (DECP snapshot), its name and the département
        con.execute(f"""CREATE TEMP TABLE db AS
            SELECT acheteur_id AS siret, acheteur_nom AS raw_name, acheteur_categorie AS category,
                   CASE WHEN acheteur_latitude IS NOT NULL AND acheteur_longitude IS NOT NULL
                        THEN acheteur_latitude::VARCHAR || ',' || acheteur_longitude::VARCHAR END AS ll,
                   acheteur_commune_nom AS commune, acheteur_commune_code AS commune_code,
                   acheteur_departement_code AS dep, acheteur_departement_nom AS dep_name
            FROM read_parquet('{decp}')
            WHERE acheteur_id IN (SELECT DISTINCT buyer_siret FROM c WHERE quality = 'declared')""")
        modal(con, "bi", "db", "siret", {col: col for col in ("raw_name", "category", "ll", "commune", "commune_code", "dep", "dep_name")})
        con.execute("CREATE TEMP TABLE cb AS SELECT buyer_siret AS siret, buyer_name AS name, buyer_dept AS dep FROM c WHERE quality = 'declared'")
        modal(con, "bn", "cb", "siret", {"name": "name", "dep": "dep"})
        buyers = {}
        dep_names: dict[str, str] = {}
        for siret, raw_name, category, ll, commune, commune_code, dep, dep_name, name, dep2 in con.execute(
                """SELECT bn.k, bi.raw_name, bi.category, bi.ll, bi.commune, bi.commune_code, bi.dep, bi.dep_name,
                          bn.name, bn.dep FROM bn LEFT JOIN bi ON bi.k = bn.k ORDER BY bn.k""").fetchall():
            lat, lon = map(float, ll.split(",")) if ll else (None, None)
            at, status = place(lat, lon)
            stats["coords"][status] += 1
            department = department_of(dep or dep2, commune_code)
            if department and dep_name and dep:
                dep_names.setdefault(department, dep_name)
            display = " ".join((name or raw_name or "").split()) or "Organisme sans nom publié"
            buyers[siret] = {"siret": siret, "name": display, "kind": kind_of(display, category), "commune": commune,
                             "at": at, "department": department, "years": {}, "top": []}
        con.execute("CREATE TEMP TABLE bd (siret VARCHAR, dep VARCHAR)")
        con.executemany("INSERT INTO bd VALUES (?, ?)", [(s, b["department"]) for s, b in buyers.items()])
        con.execute(f"""CREATE TEMP TABLE kept AS
            SELECT c.*, bd.dep, {split_sql()} AS k FROM c JOIN bd ON bd.siret = c.buyer_siret
            WHERE c.quality = 'declared' AND c.rn NOT IN (SELECT rn FROM dropped) AND bd.dep IS NOT NULL AND c.year IS NOT NULL AND c.amount IS NOT NULL""")
        left = con.execute("""SELECT count(DISTINCT buyer_siret), coalesce(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, 0) FROM c
                              WHERE quality = 'declared' AND rn NOT IN (SELECT rn FROM dropped)
                                AND amount IS NOT NULL AND rn NOT IN (SELECT rn FROM kept)""").fetchall()[0]
        stats["unplaced"] = left
        stats["other"] = {q: con.execute(f"""SELECT count(DISTINCT buyer_siret), coalesce(sum(contract_amount), 0) FROM c
                                              WHERE quality = '{q}'""").fetchall()[0] for q in ("ceiling", "aberrant")}
        last, years = con.execute("SELECT max(notified), list(DISTINCT year ORDER BY year) FROM kept").fetchall()[0]
        stats["kept"] = con.execute("SELECT coalesce(sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, 0) FROM kept").fetchall()[0][0]

        for siret, year, k, amount, n in con.execute(
                "SELECT buyer_siret, year, k, sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, count(DISTINCT id) FROM kept GROUP BY ALL ORDER BY 1, 2, 3").fetchall():
            add_split(buyers[siret]["years"], str(year), k, amount, n)
        dept_contracts: dict[str, dict] = defaultdict(dict)
        for dep, year, k, amount, n in con.execute(
                "SELECT dep, year, k, sum(CAST(round(amount * 100) AS BIGINT)) / 100.0, count(DISTINCT (id, buyer_siret)) FROM kept GROUP BY ALL ORDER BY 1, 2, 3").fetchall():
            add_split(dept_contracts[dep], str(year), k, amount, n)
        tops, info = holder_rows(con, decp)
    finally:
        con.close()

    def holder(origin: str, siren: str, amount: float, n: int) -> dict:
        ll, dep = info["where"].get((origin, siren), (None, None))
        lat, lon = map(float, ll.split(",")) if ll else (None, None)
        at, status = place(lat, lon)
        stats["coords"]["holder-" + status] += 1
        return {"siren": siren, "name": company_name(info["names"].get(siren)) or f"Entreprise {siren}", "amount": round(amount), "contracts": n,
                "at": at, "department": dep, "page": siren in companies}

    for siret, siren, amount, n in tops["buyer"]:
        buyers[siret]["top"].append(holder(siret, siren, amount, n))
    dept_top: dict[str, list] = defaultdict(list)
    for dep, siren, amount, n in tops["dept"]:
        dept_top[dep].append(holder(dep, siren, amount, n))
    for b in buyers.values():
        stats["kinds"][b["kind"]] += sum(s[0] + s[1] + s[2] for s in b["years"].values())
        stats["kinds_n"][b["kind"]] += 1

    cmain = json.loads(communes_main)
    shards = {d["code"]: json.loads(communes_files[d["file"]]) for d in cmain["departments"]}
    rows, medians, strata = accounts(cmain, shards)
    n_years = len(cmain["years"])
    for dep in sorted({b["department"] for b in buyers.values() if b["department"] and b["years"]} - set(rows)):
        rows[dep] = {"code": dep, "name": dep_names.get(dep, dep), "population": [0] * n_years, "depenses": [0] * n_years,
                     "equipement": [0] * n_years, "dette": [0] * n_years}
    by_dep: dict[str, list] = defaultdict(list)
    for b in buyers.values():
        if b["department"] and b["years"]:
            by_dep[b["department"]].append(b)
    files = {}
    for dep, bs in sorted(by_dep.items()):
        bs.sort(key=lambda b: (-sum(s[0] + s[1] + s[2] for s in b["years"].values()), b["siret"]))
        files[f"carte/{dep}.json"] = fit(dep, bs)
    for dep, row in rows.items():
        row["contracts"] = dept_contracts.get(dep, {})
        row["top"] = dept_top.get(dep, [])
    nat = national(cofog_rows)
    partial = last.year if last and last < date(last.year, 12, 31) else None
    declared = stats["declared"]["amount"]
    excluded = [{"rule": RULE_REDECLARED, "buyers": drop_buyers, "amount": round(stats["redeclared"][1])}]
    if stats["unplaced"][1]:
        excluded.append({"rule": RULE_NO_PLACE, "buyers": stats["unplaced"][0], "amount": round(stats["unplaced"][1])})
    excluded += [{"rule": rule, "buyers": stats["other"][q][0], "amount": round(stats["other"][q][1])}
                 for q, rule in (("ceiling", RULE_CEILING), ("aberrant", RULE_ABERRANT)) if stats["other"][q][1]]
    located = sum(b["at"] is not None for b in buyers.values()) / max(1, len(buyers))
    src = load_sources()
    ref = lambda sid, key: {"label": src[sid].name, "publisher": src[sid].publisher, "date": dates[key],  # noqa: E731
                            "licence": src[sid].licence, "url": src[sid].url}
    main = {
        "version": m.CARTE_VERSION, "generatedAt": generated_at or now_iso(),
        "years": cmain["years"], "contractYears": years, "partialYear": partial,
        "departments": [rows[d] for d in sorted(rows)], "medians": medians, "strata": strata, "national": nat,
        "excluded": excluded,
        "sources": [ref(SRC_DECP, "decp"), ref(SRC_COMMUNES, "communes"), ref(SRC_COFOG, "cofog")],
        "limits": limits(located, partial, nat),
    }
    stats["buyers"], stats["located"] = len(buyers), located
    return dump(main), files, stats


def limits(located: float, partial: int | None, nat: dict) -> list[str]:
    last = max(nat) if nat else "?"
    out = [
        "Un contrat est placé chez l'organisme qui achète, pas là où se font les travaux.",
        "Le montant est celui annoncé à la signature : il n'est pas forcément payé, et il peut couvrir plusieurs années.",
    ]
    if partial:
        out.append(f"{partial} n'est pas finie : les contrats sont déclarés avec du retard, le total va encore monter.")
    out += [
        "Seuls les montants déclarés comptent. Les plafonds d'accords-cadres et les montants impossibles sont écartés.",
        "Quand plusieurs organismes déclarent le même achat groupé, un seul est gardé.",
        f"{round((1 - located) * 100)} % des organismes n'ont pas d'adresse publiée : ils sont comptés dans leur département, "
        "mais n'ont pas de point sur la carte.",
        "Seules les entreprises sont nommées. Un entrepreneur individuel ne l'est jamais.",
        "L'adresse d'une entreprise est celle de l'établissement qui a signé le plus souvent avec cet organisme, pas le lieu des travaux.",
        "Le type d'organisme est déduit de son statut officiel et de son nom : il peut se tromper.",
        "Les contrats sans code de produit sont comptés dans les services.",
        "Les comptes des départements, des régions, des intercommunalités et de l'État ne sont pas dans les comptes des communes.",
        f"Les dépenses du pays ne se placent pas sur une carte : elles couvrent toutes les administrations, jusqu'en {last}.",
    ]
    return out


def dump(doc) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def fit(dep: str, buyers: list[dict]) -> bytes:
    """The département file, with the longest `top` that keeps it under MAX_DEPT_BYTES."""
    for n in range(TOP, 0, -1):
        body = dump({"version": m.CARTE_VERSION, "department": dep,
                     "buyers": [{k: v for k, v in b.items() if k != "department"} | {"top": b["top"][:n]}
                              for b in buyers]})
        if len(body) <= MAX_DEPT_BYTES:
            return body
    return body


# ─── Checks ────────────────────────────────────────────────────────────────────

def verify(main: bytes, files: dict[str, bytes], stats: dict | None = None) -> list[Result]:
    """Every check on the bytes to be written or published: a failing one stops the run."""
    out: list[Result] = []
    sizes = {"carte.json": len(main)} | {k: len(b) for k, b in files.items()}
    big = [f"{k} {n}" for k, n in sizes.items() if n > (MAX_MAIN_BYTES if k == "carte.json" else MAX_DEPT_BYTES)]
    out.append(("carte:taille", not big, f"{len(sizes)} fichiers, {sum(sizes.values()) / 1e6:.1f} Mo, le plus gros "
                f"{max(sizes.values())} octets" if not big else f"trop gros : {big}"))
    try:
        page = m.CarteFile.model_validate(json.loads(main))
        shards = {k.removeprefix("carte/").removesuffix(".json"): m.DepartmentFile.model_validate(json.loads(b))
                  for k, b in files.items()}
    except (ValueError, KeyError) as exc:
        return [*out, ("carte:contrat", False, str(exc)[:300])]
    out.append(("carte:contrat", page.version == m.CARTE_VERSION and all(s.version == m.CARTE_VERSION for s in shards.values()),
                f"contract/carte.ts v{m.CARTE_VERSION}"))
    texts = [*page.limits, *page.strata.values(), *(e.rule for e in page.excluded)]
    bad = [t for t in texts if FORBIDDEN_WORDS.search(t)]
    out.append(("carte:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))

    codes = [d.code for d in page.departments]
    wrong = [c for c, s in shards.items() if s.department != c or c not in codes]
    wrong += [d.code for d in page.departments if bool(d.contracts) != (d.code in shards)]
    out.append(("carte:départements", len(set(codes)) == len(codes) and not wrong,
                f"{len(codes)} départements, {len(shards)} fichiers" if not wrong else f"fichier sans département : {wrong[:5]}"))
    size = len(page.years)
    odd = [d.code for d in page.departments if any(len(x) != size for x in (d.population, d.depenses, d.equipement, d.dette))]
    out.append(("carte:séries", not odd and page.years == list(range(page.years[0], page.years[-1] + 1)),
                f"{page.years[0]} à {page.years[-1]}" if not odd else f"{odd[:5]}"))

    buyers = [b for s in shards.values() for b in s.buyers]
    siret = [b.siret for b in buyers]
    bad = [b.siret for b in buyers if not re.fullmatch(r"\d{14}", b.siret) or not b.name.strip()]
    out.append(("carte:acheteurs", len(set(siret)) == len(siret) and len(buyers) >= MIN_BUYERS and not bad,
                f"{len(buyers)} acheteurs" if not bad else f"{bad[:5]}"))
    located = sum(b.at is not None for b in buyers) / max(1, len(buyers))
    out.append(("carte:adresses", located >= MIN_LOCATED, f"{located:.1%} des acheteurs ont une adresse"))
    points = [b.at for b in buyers if b.at] + [h.at for b in buyers for h in b.top if h.at]
    off = [p for p in points if not inside(p[1], p[0])]
    out.append(("carte:coordonnées", not off, f"{len(points)} points en France" if not off else f"hors de France : {off[:3]}"))
    total = sum(sum(v[:3]) for b in buyers for v in b.years.values())
    amounts = {k: sum(b.years.get(k, (0, 0, 0, 0))[i] for b in buyers for i in range(3)) for k in map(str, page.contractYears)}
    years_ok = page.contractYears == list(range(page.contractYears[0], page.contractYears[-1] + 1)) \
        and (page.partialYear is None or page.partialYear == page.contractYears[-1])
    out.append(("carte:années des contrats", years_ok and all(amounts.get(str(y), 0) > 0 for y in page.contractYears)
                and all(set(b.years) <= set(map(str, page.contractYears)) for b in buyers),
                f"{page.contractYears[0]} à {page.contractYears[-1]}, partielle {page.partialYear}"))
    # the département rows are the sum of their buyers
    cells = sum(len(b.years) * 3 for b in buyers)
    dep_total = sum(sum(v[:3]) for d in page.departments for v in d.contracts.values())
    by_dep = defaultdict(int)
    for s in shards.values():
        for b in s.buyers:
            by_dep[s.department] += sum(sum(v[:3]) for v in b.years.values())
    bad = [d.code for d in page.departments if abs(sum(sum(v[:3]) for v in d.contracts.values()) - by_dep[d.code]) > cells]
    out.append(("carte:total des départements", not bad and abs(dep_total - total) <= cells,
                f"{total / 1e9:.1f} Md€ de contrats" if not bad else f"écart : {bad[:5]}"))
    tops = [(b.siret, b.top) for b in buyers] + [(d.code, d.top) for d in page.departments]
    bad = [k for k, t in tops if len(t) > TOP or [h.amount for h in t] != sorted((h.amount for h in t), reverse=True)
           or any(not re.fullmatch(r"\d{9}", h.siren) or not h.name for h in t)]
    over = [b.siret for b in buyers if sum(h.amount for h in b.top) > sum(sum(v[:3]) for v in b.years.values()) + len(b.top)]
    out.append(("carte:entreprises", not bad and not over, f"au plus {TOP} par organisme, des plus grosses aux plus petites"
                if not bad and not over else f"{(bad + over)[:5]}"))
    kinds = defaultdict(float)
    for b in buyers:
        kinds[b.kind] += sum(sum(v[:3]) for v in b.years.values())
    other = kinds["autre"] / max(1, total)
    out.append(("carte:types", other <= MAX_OTHER, f"« autre » : {other:.1%} des euros, {sum(b.kind == 'autre' for b in buyers)} organismes"))

    declared = stats["declared"]["amount"] if stats else None
    if stats:
        lost = stats["redeclared"][1] + stats["unplaced"][1]
        out.append(("carte:recoupe contrats.parquet", abs(total + lost - declared) <= max(cells, 1),
                    f"{total / 1e9:.3f} + {lost / 1e9:.3f} écartés = {declared / 1e9:.3f} Md€ déclarés"))
        out.append(("carte:achats groupés", stats["redeclared"][1] <= declared * MAX_REDECLARED,
                    f"{stats['redeclared'][0]} lignes, {stats['redeclared'][1] / 1e6:.0f} M€ ({stats['redeclared'][1] / declared:.2%})"))
    rule = [e for e in page.excluded if e.rule == RULE_REDECLARED]
    out.append(("carte:écartés", len(rule) == 1 and all(e.amount >= 0 and e.buyers >= 0 for e in page.excluded),
                f"{len(page.excluded)} règles"))

    nat = page.national
    bad = [y for y, n in nat.items() if n.solidarite < 0 or n.retraites + n.sante + n.solidarite + n.interets + n.defense > n.total]
    want = nat.get("2024")
    off = [f"{k} {getattr(want, k) / 1e9:.1f}" for k, v in NATIONAL_2024.items() if want and abs(getattr(want, k) / 1e9 - v) > 0.06]
    out.append(("carte:dépenses du pays", bool(nat) and not bad and want is not None and not off
                and [int(y) for y in nat] == list(range(int(min(nat)), int(max(nat)) + 1)),
                f"{min(nat)} à {max(nat)}, 2024 : retraites {want.retraites / 1e9:.1f} Md€" if want and not off and not bad
                else f"{bad or off or 'pas de 2024'}"))
    accounts_ok = all(len(v[k]) == size for v in page.medians.values() for k in ("depenses", "equipement", "dette"))
    out.append(("carte:médianes", accounts_ok and set(page.medians) == set(page.strata), f"{len(page.strata)} tailles"))
    return out


def read_files(root: Path | None = None) -> tuple[bytes, dict[str, bytes]] | None:
    """The written page: (carte.json, {path: bytes}), or None if there is none. A département with contracts has a file."""
    root = root or FILE.parent
    if not (root / "carte.json").exists():
        return None
    main = (root / "carte.json").read_bytes()
    doc = json.loads(main)
    return main, {f"carte/{d['code']}.json": (root / "carte" / f"{d['code']}.json").read_bytes()
                  for d in doc["departments"] if d.get("contracts")}


def run(dest: Path | None = None, contrats: Path = CONTRATS, companies: Path = COMPANIES) -> list[Result]:
    if not contrats.exists():
        return [("carte:lecture", False, f"{contrats} manque : lancer `sillage contrats`")]
    if not companies.exists():
        return [("carte:lecture", False, f"{companies} manque : lancer `sillage build`")]
    try:
        decp, decp_man = require(SRC_DECP)
        cofog, cofog_man = require(SRC_COFOG)
        cmain, cfiles, origin = load_communes(dest)
        known = {r["siren"] for r in json.loads(companies.read_text())}
        dates = {"decp": decp_man.lastUpdated or decp_man.fetchedAt[:10], "cofog": cofog_man.lastUpdated or cofog_man.fetchedAt[:10],
                 "communes": json.loads(cmain)["source"]["date"]}
        main, files, stats = derive(contrats, decp, cmain, cfiles, jsonstat_rows(json.loads(cofog.read_bytes())), known, dates)
    except (OSError, ValueError, KeyError) as exc:
        return [("carte:lecture", False, str(exc)[:300])]
    results = [("carte:comptes des communes", True, origin), *verify(main, files, stats)]
    if all(ok for _, ok, _ in results):
        root = dest or FILE.parent
        (root / "carte").mkdir(parents=True, exist_ok=True)
        for old in (root / "carte").glob("*.json"):
            old.unlink()  # a département with no buyer any more must not stay behind
        for name, body in files.items():
            (root / name).write_bytes(body)
        (root / "carte.json").write_bytes(main)  # last: it names the others
    return results
