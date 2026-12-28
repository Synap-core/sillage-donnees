"""`python -m sillage.probe`: does every source of the refresh answer from this machine? One small request each
(one byte of a file, a catalogue record, one SIREN), nothing written. Run on pull requests, to know whether the
sites accept a GitHub runner's address. A source closed for an announced maintenance is a warning: it says nothing about
the runner, and the refresh itself still refuses to publish without it."""

from __future__ import annotations

import sys
import time

import httpx

from .collectors import eu_tam, refresh_sources
from .collectors.eurostat import API, query
from .manifest import Source, load_sources
from .snapshot import client

SIREN = "552081317"  # EDF: a legal person with published State aids


def first_byte(c: httpx.Client, url: str) -> str:
    """The status of a ranged GET; the body is never read, even if the server ignores the range."""
    with c.stream("GET", url, headers={"Range": "bytes=0-0"}) as r:
        r.raise_for_status()
        return f"HTTP {r.status_code} {r.url.host}"


def get(c: httpx.Client, url: str, **kw) -> httpx.Response:
    r = c.get(url, **kw)
    if r.status_code >= 500:  # a passing server error says nothing about the runner: one more try
        time.sleep(5)
        r = c.get(url, **kw)
    return r.raise_for_status()


def probe(src: Source, c: httpx.Client) -> str:
    f, kind = src.fetch, src.fetch["kind"]
    if kind == "datagouv-resource":  # the catalogue, then the file's own host
        ds = get(c, f"https://www.data.gouv.fr/api/1/datasets/{f['dataset']}/").json()
        return first_byte(c, next(r["url"] for r in ds["resources"] if r["title"] == f["resource_title"]))
    if kind == "ods-export":
        r = get(c, f"{f['domain']}/api/explore/v2.1/catalog/datasets/{f['dataset']}")
    elif kind == "datafair-raw":
        r = get(c, f"{f['domain']}/data-fair/api/v1/datasets/{f['dataset']}")
    elif kind == "http-file":
        return first_byte(c, f["url"])
    elif kind == "fts-yearly":
        return first_byte(c, f["url"].format(year=f["years"][1]))
    elif kind == "eurostat-json":
        r = get(c, API.format(dataset=f["dataset"]), params=query(f) | {"lastTimePeriod": 1})
    elif kind == "api":
        r = get(c, f["url"], params={"q": SIREN, "per_page": 1, "page": 1})
    elif kind == "tam-search":  # the whole four-request flow: the session is where it can be refused
        return f"CSV, {eu_tam.csv_rows(eu_tam.fetch_one(SIREN))} rows"
    else:
        raise ValueError(f"no probe for fetch kind {kind!r}")
    r.json()  # a block page served with status 200 is not an answer
    return f"HTTP {r.status_code} {r.url.host}"


def main() -> int:
    sources, failed = load_sources(), 0
    with client(timeout=60.0) as c:
        for sid in refresh_sources():
            try:
                print(f"OK   {sid:24} {probe(sources[sid], c)}", flush=True)
            except eu_tam.TamClosed as exc:
                print(f"::warning title=Source closed::{sid}: {exc}", flush=True)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print(f"FAIL {sid:24} {exc!r}"[:300], flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
