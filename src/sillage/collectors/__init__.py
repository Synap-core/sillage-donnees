"""Collectors: fetch each official source and write a dated raw snapshot.

One generic fetcher per `fetch.kind` of sources.yaml. A collector never transforms data:
it downloads, hashes, counts rows and writes `manifest.json`. Normalisation is the
warehouse's job (warehouse.py).
"""

from __future__ import annotations

import csv
import email.utils
import json
import time
import zipfile
from pathlib import Path

import duckdb

from ..config import connect
from ..manifest import Source, load_sources
from ..runlog import RunLog
from ..snapshot import Manifest, client, download, now_iso, sha256_file, snapshot_dir


def _http_day(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return email.utils.parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return value[:10]


def count_rows(path: Path, fmt: str) -> int | None:
    con = connect()
    if fmt == "parquet":
        return con.execute("SELECT count(*) FROM read_parquet(?)", [str(path)]).fetchall()[0][0]
    if fmt == "csv":
        return con.execute(
            "SELECT count(*) FROM read_csv(?, header=true, all_varchar=true)", [str(path)]
        ).fetchall()[0][0]
    return None


def csv_module_rows(path: Path, delimiter: str) -> int:
    """Data rows by the csv module, for a file DuckDB's sniffer cannot read (multi-line header, mixed line ends)."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return sum(1 for _ in csv.reader(fh, delimiter=delimiter)) - 1


def fetch_datagouv(src: Source, folder: Path) -> Manifest:
    f = src.fetch
    with client() as c:
        ds = c.get(f"https://www.data.gouv.fr/api/1/datasets/{f['dataset']}/").raise_for_status().json()
    res = next(r for r in ds["resources"] if r["title"] == f["resource_title"])
    size = res.get("filesize") or 0
    if size > f.get("max_bytes", 1 << 62):
        raise RuntimeError(
            f"{src.id}: {size} bytes > max_bytes; switch to a remote httpx projection before collecting"
        )
    dest = folder / f["resource_title"]
    download(res["url"], dest)
    return Manifest(
        source=src.id, url=res["url"], file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
        bytes=dest.stat().st_size,
        rows=csv_module_rows(dest, f["delimiter"]) if f.get("delimiter") else count_rows(dest, f["format"]),
        lastUpdated=(res.get("last_modified") or ds.get("last_modified"))[:10],
        extra={"resourceId": res["id"], "declaredBytes": size},
    )


def fetch_ods(src: Source, folder: Path) -> Manifest:
    f = src.fetch
    base = f"{f['domain']}/api/explore/v2.1/catalog/datasets/{f['dataset']}"
    with client() as c:
        meta = c.get(base).raise_for_status().json()["metas"]["default"]
    url = f"{base}/exports/{f['format']}"
    params = {"delimiter": ";"} if f["format"] == "csv" else {}
    part = {k: f[k] for k in ("select", "where") if f.get(k)}  # a big table: only the columns and rows Sillage uses
    dest = folder / f"{f['dataset']}.{f['format']}"
    if f.get("split_by"):
        download_split(base, url, dest, part, f["split_by"])
    else:
        download(url, dest, params=(params | part) or None)
    rows = count_rows(dest, f["format"]) if f["format"] == "parquet" else _csv_rows(dest)
    expected = meta.get("records_count")
    if "where" in part:  # the same question to the table itself: how many rows should have come
        with client() as c:
            expected = c.get(f"{base}/records", params={"where": part["where"], "limit": 1}).raise_for_status().json()["total_count"]
    if expected is not None and rows != expected:
        raise RuntimeError(f"{src.id}: export has {rows} rows, catalog says {expected}")
    return Manifest(
        source=src.id, url=url, file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
        bytes=dest.stat().st_size, rows=rows, lastUpdated=(meta.get("modified") or meta.get("data_processed"))[:10],
        extra={"catalogRecords": expected, "modified": meta.get("modified")},
    )


PIECE_TRIES, PIECE_WAIT = 4, 30  # seconds, longer each time


def download_split(base: str, url: str, dest: Path, part: dict, by: str) -> None:
    """A big parquet export asked one value of `by` (a date) at a time, then put in one file: the server names no version of
    its exports, so a cut connection starts again from nothing, and a small file is cut less often than a big one."""
    with client() as c:
        r = c.get(f"{base}/records", params={"select": f"{by}, count(*) as n", "group_by": by, "order_by": by, "limit": 100,
                                             "where": part["where"]}).raise_for_status().json()
    days = {str(x[by])[:10]: x["n"] for x in r["results"]}
    if not days or r.get("total_count", len(days)) > len(days):
        raise RuntimeError(f"{base}: {len(days)} value(s) of {by} listed, {r.get('total_count')} in the table")
    pieces = [dest.with_name(f"{dest.stem}.{day}.parquet") for day in days]
    for (day, expected), piece in zip(days.items(), pieces):
        params = part | {"where": f"({part['where']}) and {by} = date'{day}'"}
        for attempt in range(1, PIECE_TRIES + 1):  # the server can end an answer early without an error (seen 2026-12-26)
            download(url, piece, params=params)
            try:
                got = count_rows(piece, "parquet")
            except duckdb.Error as exc:
                got = f"unreadable ({type(exc).__name__})"
            if got == expected:
                break
            if attempt == PIECE_TRIES:
                raise RuntimeError(f"{day}: {got} rows received, {expected} in the table, {PIECE_TRIES} tries")
            print(f"  {day}: incomplete ({got} of {expected}), asked again", flush=True)
            time.sleep(PIECE_WAIT * attempt)
    files = ", ".join(f"'{p}'" for p in pieces)
    connect().execute(f"COPY (SELECT * FROM read_parquet([{files}])) TO '{dest}' (FORMAT parquet, COMPRESSION zstd)")
    for piece in pieces:
        piece.unlink()


def _csv_rows(path: Path) -> int:
    con = connect()
    return con.execute(
        "SELECT count(*) FROM read_csv(?, delim=';', header=true, all_varchar=true)", [str(path)]
    ).fetchall()[0][0]


def fetch_datafair(src: Source, folder: Path) -> Manifest:
    f = src.fetch
    base = f"{f['domain']}/data-fair/api/v1/datasets/{f['dataset']}"
    with client() as c:
        meta = c.get(base).raise_for_status().json()
    url = f"{base}/full"  # the original upload is XLSX; /full is the CSV data-fair serves
    dest = folder / f"{src.id}.{f['format']}"
    download(url, dest)
    rows = count_rows(dest, f["format"])
    if meta.get("count") is not None and rows != meta["count"]:
        raise RuntimeError(f"{src.id}: raw file has {rows} rows, data-fair says {meta['count']}")
    return Manifest(
        source=src.id, url=url, file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
        bytes=dest.stat().st_size, rows=rows, lastUpdated=meta.get("dataUpdatedAt", "")[:10] or None,
        extra={"catalogRecords": meta.get("count")},
    )


def fetch_http(src: Source, folder: Path) -> Manifest:
    f = src.fetch
    name = f["url"].rsplit("/", 1)[-1]
    dest = folder / name
    with client() as c:
        head = c.head(f["url"])
    download(f["url"], dest)
    rows = None
    extra: dict = {}
    if f["format"] == "zip":
        with zipfile.ZipFile(dest) as z:
            rows = sum(1 for n in z.namelist() if n.endswith(".json"))
        extra["rowsMeaning"] = "fichiers JSON dans l'archive"
    elif f["format"] == "json" and src.id == "agora":
        with dest.open("rb") as fh:
            rows = len(json.load(fh)["publications"])
        extra["rowsMeaning"] = "organisations publiées"
    return Manifest(
        source=src.id, url=f["url"], file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
        bytes=dest.stat().st_size, rows=rows, lastUpdated=_http_day(head.headers.get("last-modified")),
        extra=extra,
    )


from .eurostat import fetch_eurostat  # noqa: E402

FETCHERS = {
    "datagouv-resource": fetch_datagouv,
    "ods-export": fetch_ods,
    "datafair-raw": fetch_datafair,
    "http-file": fetch_http,
    "eurostat-json": fetch_eurostat,
}


def collect(source_id: str, log: RunLog) -> Manifest | None:
    sources = load_sources()
    src = sources[source_id]
    if src.fetch["kind"] == "api":
        from .recherche_entreprises import collect_scope

        return collect_scope(src, log)
    if src.fetch["kind"] == "tam-search":  # one query per SIREN of the scope, resumable, its own manifest
        from .eu_tam import collect_tam

        return collect_tam(src, log)
    if src.fetch["kind"] == "fts-yearly":  # yearly files streamed, France rows only, one manifest for all years
        from .eu_fts import collect_fts

        return collect_fts(src, log)
    if src.fetch["kind"] == "parquet-remote":  # big parquet files read over HTTP, one city kept, never downloaded whole
        from .majic_pm import collect_majic

        return collect_majic(src, log)
    folder = snapshot_dir(src.id)
    t0 = time.monotonic()
    try:
        m = FETCHERS[src.fetch["kind"]](src, folder)
        m.write(folder)
    except Exception as exc:  # recorded in the run log, then re-raised
        log.add(src.id, status="error", error=repr(exc), duration=time.monotonic() - t0)
        raise
    log.add(src.id, status="ok", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256,
            bytes=m.bytes, lastUpdated=m.lastUpdated, file=str(folder / m.file),
            duration=time.monotonic() - t0)
    return m


def collectable() -> list[str]:
    """Fetchable sources, file sources first (the API enrichment needs the warehouse scope)."""
    s = load_sources()
    late = ("api", "tam-search")  # both need a built warehouse (the scope)
    return [k for k, v in s.items() if v.fetch["kind"] not in late] + [
        k for k, v in s.items() if v.fetch["kind"] in late
    ]


def refresh_sources() -> list[str]:
    """What the site's refresh reads: every required source, and the two optional EU aid registers."""
    return [k for k, v in load_sources().items() if not v.optional or k in ("eu-tam", "eu-fts")]


def refresh_files() -> list[str]:
    """Those of them that need no warehouse (`collect files`); recherche-entreprises and eu-tam follow a `build`."""
    s = load_sources()
    return [k for k in refresh_sources() if s[k].fetch["kind"] not in ("api", "tam-search")]


__all__ = ["collect", "collectable", "refresh_files", "refresh_sources"]
