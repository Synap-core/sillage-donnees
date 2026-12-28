"""Locaux and parcelles of legal persons (DGFiP, unified reprocessing on data.gouv): one city, read remotely.

The two files weigh 203 MB and 383 MB for all of France; this machine has little disk. They are never downloaded
whole: DuckDB reads them over HTTP (httpfs: column and row-group pruning) and only the rows of one city (INSEE
code, Bordeaux 33063 by default) are written to data/raw/<source>/<day>/{locaux,parcelles}_<insee>.parquet, with
every column as served. If httpfs cannot be loaded the collector stops: it never falls back to a full download.
The upstream file's URL, size, Last-Modified and row count go into each file's entry of the manifest.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path

from ..config import connect
from ..manifest import Source
from ..runlog import RunLog
from ..snapshot import Manifest, client, now_iso, sha256_file, snapshot_dir
from . import _http_day

PARTS = {"locaux": "locaux_personnes_morales_latest.parquet", "parcelles": "parcelles_personnes_morales_latest.parquet"}


def remote_connection():
    con = connect()
    try:
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
    except Exception as exc:
        raise RuntimeError(f"DuckDB httpfs cannot be loaded ({exc!r}): stopping, the big files are not downloaded") from exc
    return con


def extract(con, url: str, dest: Path, insee: str) -> tuple[int, int]:
    """Write the rows of `insee` read from `url` to `dest`; return (rows upstream, rows kept)."""
    upstream = con.execute("SELECT sum(num_rows) FROM parquet_file_metadata(?)", [url]).fetchone()[0]
    part = dest.with_name(dest.name + ".part")
    con.execute(f"COPY (SELECT * FROM read_parquet(?) WHERE code_insee = ?) TO '{part}' (FORMAT parquet, COMPRESSION zstd)",
                [url, insee])
    kept = con.execute("SELECT count(*) FROM read_parquet(?)", [str(part)]).fetchone()[0]
    part.replace(dest)
    return int(upstream), int(kept)


def collect_majic(src: Source, log: RunLog, folder: Path | None = None) -> Manifest:
    f = src.fetch
    insee = f["insee"]
    folder = folder or snapshot_dir(src.id)
    t0 = time.monotonic()
    con = remote_connection()
    with client() as c:
        ds = c.get(f"https://www.data.gouv.fr/api/1/datasets/{f['dataset']}/").raise_for_status().json()
        files = {}
        for part, title in PARTS.items():
            res = next(r for r in ds["resources"] if r["title"] == title)
            head = c.head(res["url"]).raise_for_status()
            dest = folder / f"{part}_{insee}.parquet"
            print(f"  {src.id} {part}: {res['url']}", flush=True)
            upstream, kept = extract(con, res["url"], dest, insee)
            files[part] = {
                "url": res["url"], "resourceId": res["id"], "bytes": int(head.headers.get("content-length") or res.get("filesize") or 0),
                "lastModified": head.headers.get("last-modified"), "rowsUpstream": upstream, "rowsKept": kept,
                "file": dest.name, "fileSha256": sha256_file(dest), "fileBytes": dest.stat().st_size,
            }
            print(f"    {kept} rows of {upstream}", flush=True)
    digest = hashlib.sha256("".join(f"{v['file']} {v['fileSha256']}\n" for _, v in sorted(files.items())).encode())
    main = files["locaux"]
    m = Manifest(
        source=src.id, url=main["url"], file=main["file"], fetchedAt=now_iso(), sha256=digest.hexdigest(),
        bytes=sum(v["fileBytes"] for v in files.values()), rows=main["rowsKept"],
        lastUpdated=max(filter(None, (_http_day(v["lastModified"]) for v in files.values())), default=None),
        extra={"insee": insee, "files": files, "dataset": f["dataset"],
               "rowsMeaning": f"locaux dont le code INSEE de la commune est {insee} (parcelles : fichier à part, extra.files)",
               "sha256Meaning": "sha256 des empreintes des deux fichiers filtrés ; taille, date et URL de chaque fichier amont dans extra.files"},
    )
    (folder / "manifest.json").write_text(json.dumps(asdict(m), ensure_ascii=False, indent=1))
    log.add(src.id, status="ok", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256, bytes=m.bytes,
            lastUpdated=m.lastUpdated, file=str(folder), duration=time.monotonic() - t0,
            upstreamBytes=sum(v["bytes"] for v in files.values()))
    return m
