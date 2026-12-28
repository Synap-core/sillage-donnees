"""`sillage contrats`: every public contract of the window → out/contrats/contrats.parquet, the open file the contracts
service reads (service/). `sillage publish-contrats` puts it in the store next to `contrats.json`, its pointer.

No natural person is named. The holder's name and number are kept only when the Sirene register says the SIREN is a legal
person whose record is public; a sole trader, a partly protected record, a SIREN absent from the register or an
identifier that is not a SIREN lose both. A title that seems to name someone (personnes.Detector) is withheld.
The rule fails closed: without the register, nothing is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import duckdb
import httpx

from . import publish as store
from .config import OUT, USER_AGENT, WAREHOUSE, connect
from .manifest import load_sources
from .personnes import CIVILITY, Detector, first_names
from .snapshot import now_iso

DIR = OUT / "contrats"
FILE = DIR / "contrats.parquet"
INFO = DIR / "contrats.json"
SIRENE = "https://www.data.gouv.fr/api/1/datasets/base-sirene-des-entreprises-et-de-leurs-etablissements-siren-siret/"
SOLE_TRADER = 1000  # categorieJuridiqueUniteLegale « Entrepreneur individuel »
MIN_KNOWN = 0.85    # share of rows with a SIREN found in the register: under it the register was half read
MAX_BYTES = 120_000_000
MAX_LOSS = 0.05
POINTER = "contrats.json"
OBJECT = re.compile(r"contrats/[0-9a-f]{16}\.parquet")
Result = tuple[str, bool, str]

COLUMNS = ("id", "buyer_siret", "buyer_siren", "buyer_name", "buyer_dept", "holder_siren", "holder_name", "holder_status",
           "object", "object_withheld", "amount", "quality", "reason", "doubt", "notice_id", "cpv", "procedure", "nature",
           "offers", "notified", "year", "contract_amount")


def sirene_url(client: httpx.Client) -> str:
    """The newest « StockUniteLegale » parquet of the register (one a month)."""
    r = client.get(SIRENE, follow_redirects=True)
    r.raise_for_status()
    urls = [x["url"] for x in r.json()["resources"]
            if x["format"] == "parquet" and re.search(r"Fichier StockUniteLegale -", x["title"])]
    if len(urls) != 1:
        raise RuntimeError(f"Sirene: {len(urls)} StockUniteLegale parquet file(s) in the catalogue, expected 1")
    return urls[0]


def load_register(con: duckdb.DuckDBPyConnection, where: str) -> None:
    """`register`: for each SIREN of the contracts, is it a legal person with a public record? Reads 3 columns only."""
    if where.startswith("http"):
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE register AS
            SELECT siren, bool_and(coalesce(categorieJuridiqueUniteLegale, {SOLE_TRADER}) <> {SOLE_TRADER}
                                   AND coalesce(statutDiffusionUniteLegale, '') = 'O') AS public_company
            FROM read_parquet('{where}')
            WHERE siren IN (SELECT DISTINCT siren FROM decp_window WHERE siren IS NOT NULL)
            GROUP BY siren""")


def write(con: duckdb.DuckDBPyConnection, detector: Detector, path: Path) -> None:
    """`con` reads the warehouse (`decp_window`) and holds `register`."""
    objects = [o for (o,) in con.execute("SELECT DISTINCT objet FROM decp_window WHERE objet IS NOT NULL").fetchall()]
    named = [o for o in objects if detector.reason(o) not in (None, "property-company")]
    con.execute("CREATE OR REPLACE TEMP TABLE named (objet VARCHAR)")
    if named:
        import pyarrow as pa

        con.register("named_arrow", pa.table({"objet": named}))
        con.execute("INSERT INTO named SELECT objet FROM named_arrow")
        con.unregister("named_arrow")
    path.parent.mkdir(parents=True, exist_ok=True)
    con.execute(
        f"""COPY (
            SELECT d.id, d.buyer_siret, d.buyer_siren,
                   CASE WHEN regexp_matches(coalesce(d.buyer_name, ''), '\\p{{L}}')
                         AND NOT regexp_full_match(lower(d.buyer_name), '(null\\s*)+') THEN d.buyer_name END AS buyer_name,
                   d.buyer_dept,
                   CASE WHEN r.public_company THEN d.siren END AS holder_siren,
                   CASE WHEN r.public_company THEN d.titulaire_nom END AS holder_name,
                   CASE WHEN r.public_company THEN 'entreprise'
                        WHEN r.siren IS NOT NULL THEN 'nom-protege'
                        WHEN d.holder IS NULL THEN 'non-publie' ELSE 'non-verifie' END AS holder_status,
                   CASE WHEN n.objet IS NULL THEN d.objet END AS object,
                   n.objet IS NOT NULL AS object_withheld,
                   d.montant AS amount, d.quality, d.reason, d.doubt, d.notice_id,
                   nullif(left(regexp_replace(coalesce(d.cpv, ''), '\\D', '', 'g'), 8), '') AS cpv,
                   d.procedure, d.nature, d.offers, d.notified, CAST(year(d.notified) AS SMALLINT) AS year,
                   d.contract_amount
            FROM decp_window d
            LEFT JOIN register r ON r.siren = d.siren
            LEFT JOIN named n ON n.objet = d.objet
            ORDER BY d.notified DESC, d.buyer_siret, d.id, d.siren, d.titulaire_id
        ) TO '{path}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)""")


def verify(con: duckdb.DuckDBPyConnection, path: Path) -> list[Result]:
    """Against the warehouse the file was made from: nothing lost, no total changed, nobody named."""
    one = lambda q: con.execute(q).fetchall()[0]  # noqa: E731
    f = f"read_parquet('{path}')"
    out: list[Result] = []
    cols = tuple(c for c, *_ in con.execute(f"DESCRIBE SELECT * FROM {f}").fetchall())
    out.append(("contrats: columns", cols == COLUMNS, ", ".join(sorted(set(cols) ^ set(COLUMNS))) or f"{len(cols)}"))
    rows, base = one(f"SELECT count(*) FROM {f}")[0], one("SELECT count(*) FROM decp_window")[0]
    out.append(("contrats: every row, none added", rows == base and rows > 0, f"{rows} / {base}"))
    q = "SELECT coalesce(sum(amount), 0) FROM {} WHERE quality = 'declared'"
    a, b = one(q.format(f))[0], one(q.format("decp_window").replace("amount", "montant"))[0]
    out.append(("contrats: same declared total", abs(a - b) <= max(1, b * 1e-9), f"{a:.0f} / {b:.0f}"))
    leaks = one(f"""SELECT count(*) FROM {f} WHERE (holder_name IS NOT NULL OR holder_siren IS NOT NULL)
                    AND holder_siren NOT IN (SELECT siren FROM register WHERE public_company)
                    OR (holder_status <> 'entreprise' AND (holder_name IS NOT NULL OR holder_siren IS NOT NULL))""")[0]
    out.append(("contrats: no holder outside public companies", leaks == 0, f"{leaks}"))
    titles = con.execute(f"SELECT DISTINCT object FROM {f} WHERE object IS NOT NULL").fetchall()
    civil = sum(1 for (t,) in titles if CIVILITY.search(t))
    out.append(("contrats: no title with a civility", civil == 0, f"{civil} of {len(titles)}"))
    with_siren, found = one("""SELECT count(*), count(r.siren) FROM decp_window d LEFT JOIN register r USING (siren)
                               WHERE d.siren IS NOT NULL""")
    out.append(("contrats: the register was read", with_siren > 0 and found >= with_siren * MIN_KNOWN, f"{found} / {with_siren}"))
    size = path.stat().st_size
    out.append(("contrats: size", size <= MAX_BYTES, f"{size / 1e6:.1f} MB"))
    return out


def run(warehouse: Path = WAREHOUSE, register: str | None = None, detector: Detector | None = None) -> list[Result]:
    if detector is None:
        from . import radar
        from .snapshot import require

        detector = Detector([], first_names(r[radar.PRENOM] for r in radar.read_rows(require(radar.SRC_CM)[0])))
    if register is None:
        with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
            register = sirene_url(client)
    con = connect(warehouse, read_only=True)
    try:
        load_register(con, register)
        write(con, detector, FILE)
        results = verify(con, FILE)
        if not all(ok for _, ok, _ in results):
            FILE.unlink(missing_ok=True)  # a file that failed is never left to be published
            INFO.unlink(missing_ok=True)
            return results
        rows, first, last = con.execute(f"SELECT count(*), min(notified), max(notified) FROM read_parquet('{FILE}')").fetchall()[0]
        status = dict(con.execute(f"SELECT holder_status, count(*) FROM read_parquet('{FILE}') GROUP BY 1 ORDER BY 1").fetchall())
        withheld = con.execute(f"SELECT count(*) FROM read_parquet('{FILE}') WHERE object_withheld").fetchall()[0][0]
    finally:
        con.close()
    src = load_sources()["decp"]
    body = FILE.read_bytes()
    INFO.write_text(json.dumps({
        "version": 1, "generatedAt": now_iso(), "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body), "rows": rows,
        "window": {"from": str(first), "to": str(last)}, "holders": status, "titlesWithheld": withheld,
        "source": {"label": src.name, "publisher": src.publisher, "url": src.url, "licence": src.licence},
    }, ensure_ascii=False, indent=1))
    results.append(("contrats: holders", True, f"{status}, {withheld} title(s) withheld"))
    return results


def publish(dry_run: bool = False, allow_shrink: bool = False) -> None:
    """The file first, the pointer last. The previous file is kept (a reader may be loading it), older ones are deleted."""
    token, base = os.environ.get("BLOB_READ_WRITE_TOKEN", ""), os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not dry_run and not (token and base):
        raise store.PublishError("BLOB_READ_WRITE_TOKEN and SILLAGE_DATA_URL must be set (or use --dry-run)")
    if not (FILE.exists() and INFO.exists()):
        raise store.PublishError(f"{FILE} missing: run `sillage contrats`")
    info, body = json.loads(INFO.read_text()), FILE.read_bytes()
    if hashlib.sha256(body).hexdigest() != info["sha256"]:
        raise store.PublishError(f"{FILE} is not the file {INFO} describes: run `sillage contrats` again")
    path = f"contrats/{info['sha256'][:16]}.parquet"
    with httpx.Client(timeout=300, headers={"user-agent": USER_AGENT}) as client:
        live = None
        if base:
            r = store._request(client, "GET", f"{base}/{POINTER}")
            if r.status_code not in (200, 404):
                raise store.PublishError(f"GET {POINTER}: HTTP {r.status_code}")
            live = r.json() if r.status_code == 200 else None
        if live:
            store.refuse_older(live, info, POINTER)
            if not allow_shrink and info["rows"] < live["rows"] * (1 - MAX_LOSS):
                raise store.PublishError(f"contracts would go from {live['rows']} to {info['rows']} (--allow-shrink to accept)")
        if live and live["file"] == path:
            print("contracts unchanged: nothing written")
            return
        print(f"contracts: {info['rows']} rows, {info['bytes'] / 1e6:.1f} MB -> {path}")
        if dry_run:
            print("dry run: nothing written")
            return
        store.put(client, token, base, path, body, store.OBJECT_MAX_AGE, "application/vnd.apache.parquet")
        pointer = info | {"file": path, "previous": live["file"] if live else None}
        store.put(client, token, base, POINTER, json.dumps(pointer, ensure_ascii=False).encode(), store.CURRENT_MAX_AGE)
        print(f"published: {base}/{POINTER}")
        try:
            blobs = store.list_objects(client, token, "contrats/")
            keep = {path, pointer["previous"]}
            gone = [b["url"] for b in blobs if b["pathname"] not in keep and OBJECT.fullmatch(b["pathname"])
                    and b["url"] == f"{base}/{b['pathname']}"]
            if gone:
                store._api(client, token, "POST", "delete", json={"urls": gone})
                print(f"{len(gone)} older file(s) deleted")
        except store.PublishError as exc:
            print(f"::warning::older contract files not deleted: {str(exc).replace(token, '***')}")
