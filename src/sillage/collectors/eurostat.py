"""Eurostat dissemination API (JSON-stat 2.0): one slice of a dataset per source, snapshotted as served.

`fetch.params` in sources.yaml are the API filters (a list repeats the parameter: `unit=MIO_EUR&unit=PC_GDP`).
The API is open, no key. The snapshot is the raw JSON-stat document; `jsonstat_rows` turns it into flat rows
for the warehouse. The source date is the dataset's own `updated` timestamp.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import httpx

from ..manifest import Source
from ..snapshot import Manifest, download, now_iso, sha256_file

API = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{dataset}"


def query(fetch: dict) -> dict:
    return {"format": "JSON", **fetch.get("params", {})}


def jsonstat_rows(doc: dict) -> Iterator[dict]:
    """One dict per published value: every dimension's code, `value`, `status` (e.g. "p" provisional, or None).

    JSON-stat stores values in a flat, row-major array over `id` (dimension order) and `size`; `value` and
    `status` are objects keyed by that flat index, and absent keys are values Eurostat does not publish.
    """
    dims, sizes = doc["id"], doc["size"]
    codes = []
    for d in dims:
        index = doc["dimension"][d]["category"]["index"]
        by_pos = sorted(index, key=index.get) if isinstance(index, dict) else list(index)
        codes.append(by_pos)
    status = doc.get("status") or {}
    for key, value in doc["value"].items():
        i = int(key)
        coords = []
        for size in reversed(sizes):
            i, pos = divmod(i, size)
            coords.append(pos)
        coords.reverse()
        row = {d: codes[k][p] for k, (d, p) in enumerate(zip(dims, coords))}
        row["value"] = value
        row["status"] = status.get(key) if isinstance(status, dict) else None
        yield row


def labels(doc: dict, dim: str) -> dict[str, str]:
    return dict(doc["dimension"][dim]["category"].get("label", {}))


def fetch_eurostat(src: Source, folder: Path) -> Manifest:
    f = src.fetch
    url = API.format(dataset=f["dataset"])
    params = query(f)
    dest = folder / f"{f['dataset']}.json"
    download(url, dest, params=params)
    doc = json.loads(dest.read_bytes())
    if "error" in doc or "value" not in doc:
        raise RuntimeError(f"{src.id}: Eurostat answered without data: {str(doc.get('error'))[:200]}")
    if not doc["value"]:
        raise RuntimeError(f"{src.id}: Eurostat slice is empty for {params}")
    return Manifest(
        source=src.id, url=str(httpx.URL(url, params=params)), file=dest.name, fetchedAt=now_iso(),
        sha256=sha256_file(dest), bytes=dest.stat().st_size, rows=len(doc["value"]),
        lastUpdated=(doc.get("updated") or "")[:10] or None,
        extra={"dataset": f["dataset"], "label": doc.get("label"), "updated": doc.get("updated"),
               "rowsMeaning": "valeurs publiées (unité × fonction × opération × année)"},
    )
