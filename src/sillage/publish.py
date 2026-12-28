"""`sillage publish`: the checked JSON files → the Vercel Blob store the site reads, without a PR.

Store: `current.json` = {"version":1,"publishedAt":ISO,"files":{<path under the site's data/>: <object path>}}.
Objects are content-hashed and never rewritten (`objects/<sha256[:16]>.json`); `current.json` is written last, so a
reader never sees half a publication. After a publication, objects out of `current.json` for 7 days are deleted:
`retired.json` keeps the day each one left it (an object's upload date says nothing about that). Companies are packed: `companies/shard-<SIREN mod 128>.json` =
{siren: company}. `geo/*` and `reponses-hors-site.json` belong to the site: only the files listed here are read.

Transport: the HTTP call `@vercel/blob` 3.0.1 makes (API version 13). Vercel documents the SDK and the CLI, not this
call; the CLI is not usable here (66.6.0 wants a `vercel login` even with a store token in the environment).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import httpx

from . import aides_presse, arbre, carte, check, communes, economie, innovation, pages, pays, possede, propriete, votes
from .medias import historique as medias_historique
from .config import AGGREGATES, USER_AGENT
from .snapshot import now_iso

API_URL = "https://vercel.com/api/blob"
API_VERSION = "13"
CURRENT = "current.json"
RETIRED = "retired.json"  # {object path: when it was first seen out of current.json}
OBJECT = re.compile(r"objects/[0-9a-f]{16}\.json")  # the only thing ever deleted
KEEP = timedelta(days=7)  # a page may still serve an older current.json
MAX_DELETIONS = 500  # per run
UPLOADS_IN_FLIGHT = 8
READ_BACK_WAITS = (0, 5, 15, 30, 30)  # seconds; the CDN may serve the previous current.json for 60 s
SHARDS = 128
# The site caches each object in Next's data cache: 2 MB per entry, the body stored in base64 (4/3 of its size).
MAX_OBJECT_BYTES = 1_500_000
MAX_COMPANY_LOSS = 0.05
MAX_ROW_LOSS = 0.05  # per source of meta.json
CURRENT_MAX_AGE = 60  # the shortest Vercel accepts: how long a reader may still get the previous current.json
OBJECT_MAX_AGE = 31_536_000  # an object never changes
GROUPS = ("economie", "aggregates", "radar", "medias", "medias-historique", "votes", "pays", "aides-presse", "communes", "innovation-mesures", "arbre", "carte", "propriete", "possede")
SHARDED = {"votes": votes, "communes": communes, "carte": carte}  # a page and its shards, read and checked together
# Pages with a module of their own (FILE, verify), each in its own group: a source that fails stops its page only.
OWN_PAGES = {"pays": pays, "aides-presse": aides_presse, "medias-historique": medias_historique, "innovation-mesures": innovation, "arbre": arbre, "propriete": propriete, "possede": possede}
PAGE_GROUPS = ("radar", "medias", *OWN_PAGES)
# Counts of a page that must not drop by more than this share between two publications (--allow-shrink).
PAGE_COUNTS = {"radar": [("decisions.total", MAX_ROW_LOSS), ("holdings.premises", MAX_ROW_LOSS)],
               # one week of feeds varies, ownership barely: half the articles gone means the store was lost
               # a run with fewer ballots than the published one is a half-read source: no loss accepted
               "votes": [("ballots.total", 0.0)],
               "medias": [("spread.articles", 0.5), ("panel.coverage.known", 0.2), ("ownership.outlets", MAX_ROW_LOSS),
                          # The fact-check lists are no longer read. A published file that still has them may lose them only once,
                          # with --retrait (see WITHDRAWALS); once it has none, this line compares nothing.
                          ("factChecks.total", 0.5)],
               # every commune, every year: the source only adds years, a few communes merge each January
               "communes": [("coverage.communes", 0.01), ("coverage.values", 0.01)],
               # a département that loses its file is a lost file (`published file(s) would disappear`); one that loses its row is a broken read
               "carte": [("departments[]", 0.0)],
               # a series or a country that disappears is a loss; 5 % of the values may go with a revision of the sources
               "pays": [("coverage.series", 0.0), ("coverage.points", MAX_ROW_LOSS)],
               # the Ministry only adds years: any row fewer than the published file means a half-read source
               "aides-presse": [("counts.titleRows", 0.0), ("counts.groupRows", 0.0)],
               # the memory of the daily counts: it only grows (the cache of articles may be lost, this file is not)
               "medias-historique": [("coverage.days", 0.0), ("coverage.articles", 0.0)],
               # a measure that disappears is a loss; a few points go with a revision of the sources
               "innovation-mesures": [("coverage.measures", 0.0), ("coverage.points", MAX_ROW_LOSS)],
               # the tree grows and prunes by itself: a theme that disappears is a loss, a fifth of the points may change with the rules' inputs
               "arbre": [("couverture.themesRemplis", 0.0), ("couverture.points", 0.2)],
               # GLEIF: a fall of more than 5 % of the French links, or of the companies followed that are linked, is a half-read copy
               "propriete": [("coverage.tracked", MAX_ROW_LOSS), ("coverage.linked", MAX_ROW_LOSS), ("coverage.perimeter.frLinks", MAX_ROW_LOSS),
                             ("coverage.perimeter.frEntities", MAX_ROW_LOSS)],
               # a year or a sector that disappears is a loss: the overview only adds years
               "possede": [("coverage.years", 0.0), ("coverage.holdings", 0.0), ("coverage.references", 0.0)]}
TOP_FILES = ("budget.json", "home.json", "meta.json", "network.json", "plf2027.json", "public-spending.json")


class PublishError(Exception):
    pass


def group_of(logical: str) -> str:
    if logical == "economie.json":
        return "economie"
    name = logical.removesuffix(".json")
    for group in SHARDED:
        if name == group or name.startswith(f"{group}/"):
            return group
    return name if name in PAGE_GROUPS else "aggregates"


def page_file(group: str):
    return OWN_PAGES[group].FILE if group in OWN_PAGES else pages.FILES[group]


def shard_of(siren: str) -> str:
    return f"companies/shard-{int(siren) % SHARDS}.json"


def object_path(body: bytes) -> str:
    return f"objects/{hashlib.sha256(body).hexdigest()[:16]}.json"


# ─── What to publish ───────────────────────────────────────────────────────────

def check_group(group: str) -> None:
    """The existing gates, on the files about to be published. No way around them."""
    if group == "aggregates":
        if check.run_checks() != 0:
            raise PublishError("`sillage check` failed: nothing published")
        return
    if group in PAGE_GROUPS:
        path = page_file(group)
        if not path.exists():
            raise PublishError(f"{path} missing: run `sillage {group if group in OWN_PAGES else f'pages --only {group}'}`")
        try:
            body = path.read_bytes()
            results = OWN_PAGES[group].verify(body) if group in OWN_PAGES else pages.verify(group, body)
        except (OSError, ValueError) as exc:  # the privacy check needs the snapshots of the names
            raise PublishError(f"{group} cannot be checked: {exc}") from None
        _refuse_failed(group, results)
        return
    if group in SHARDED:
        page = SHARDED[group]
        try:
            files = page.read_files()
        except (OSError, ValueError, KeyError) as exc:  # a shard the page names is missing, or the file is not JSON
            raise PublishError(f"{group} cannot be read: {exc}") from None
        if files is None:
            raise PublishError(f"{page.FILE} missing: run `sillage {group}`")
        _refuse_failed(group, page.verify(*files))
        return
    if not economie.FILE.exists():
        raise PublishError(f"{economie.FILE} missing: run `sillage economie`")
    _refuse_failed("economie", economie.verify(json.loads(economie.FILE.read_bytes())))


def _refuse_failed(group: str, results: list[tuple[str, bool, str]]) -> None:
    failed = [(n, d) for n, ok, d in results if not ok]
    for name, detail in failed:
        print(f"FAIL {name:44} {detail}")
    if failed:
        raise PublishError(f"{len(failed)} {group} check(s) failed: nothing published")


def collect(group: str) -> dict[str, bytes]:
    """{logical path: bytes} of one group, companies packed into shards."""
    if group == "economie":
        return {"economie.json": economie.FILE.read_bytes()}
    if group in PAGE_GROUPS:
        return {f"{group}.json": page_file(group).read_bytes()}
    if group in SHARDED:
        main, shards = SHARDED[group].read_files()
        return {f"{group}.json": main} | shards
    names = [*TOP_FILES, "companies/index.json", "charts/index.json"]
    names += sorted(f"charts/{p.name}" for p in (AGGREGATES / "charts").glob("*.json") if p.name != "index.json")
    files = {name: (AGGREGATES / name).read_bytes() for name in names}
    shards: dict[str, list[bytes]] = {}
    for p in sorted((AGGREGATES / "companies").glob("*.json")):
        if p.name != "index.json":
            shards.setdefault(shard_of(p.stem), []).append(b'"%s":%s' % (p.stem.encode(), p.read_bytes()))
    files |= {name: b"{" + b",".join(parts) + b"}" for name, parts in shards.items()}
    return files


# ─── The store ─────────────────────────────────────────────────────────────────

def _request(client: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    for attempt in range(4):
        try:
            r = client.request(method, url, **kw)
        except httpx.TransportError as exc:
            if attempt == 3:
                raise PublishError(f"{method} {url}: {type(exc).__name__}") from None
        else:
            if (r.status_code != 429 and r.status_code < 500) or attempt == 3:
                return r
            if (after := r.headers.get("retry-after", "")).isdigit():
                time.sleep(min(int(after), 60))
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


def read_live(client: httpx.Client, base: str) -> dict | None:
    """The published current.json, or None if the store has none yet."""
    r = _request(client, "GET", f"{base}/{CURRENT}", params={"t": time.time_ns()})
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise PublishError(f"GET {base}/{CURRENT}: HTTP {r.status_code}")
    doc = r.json()
    if doc.get("version") != 1 or not isinstance(doc.get("files"), dict):
        raise PublishError(f"live {CURRENT} is not version 1: not touching it")
    return doc


def live_json(client: httpx.Client, base: str, files: dict[str, str], name: str):
    """A published file, or None if current.json does not name it. Unreadable is an error, never « nothing »."""
    path = files.get(name)
    if path is None:
        return None
    r = _request(client, "GET", f"{base}/{path}")
    if r.status_code != 200:
        raise PublishError(f"GET {base}/{path}: HTTP {r.status_code}, cannot compare with the live {name}")
    return r.json()


def _date(doc) -> datetime | None:
    stamp = doc.get("generatedAt") if isinstance(doc, dict) else None
    return datetime.fromisoformat(stamp) if stamp else None


def refuse_older(live: dict, local: dict, name: str) -> None:
    """Never replace a file generated after ours (a laptop publishing over the scheduled run)."""
    theirs, ours = _date(live), _date(local)
    if theirs and (ours is None or ours < theirs):
        raise PublishError(f"live {name} was generated {theirs.isoformat()}, the local one "
                           f"{ours.isoformat() if ours else 'has no date'}: nothing published (--allow-older to accept)")


def lost_rows(live_meta: dict, meta: dict) -> list[str]:
    """Sources of the live meta.json that are gone, or have MAX_ROW_LOSS fewer rows: a half collected source."""
    ours = {s["id"]: s["rows"] for s in meta.get("sources", [])}
    return [f"{s['id']} {s['rows']} -> {ours.get(s['id'], 'absent')}" for s in (live_meta or {}).get("sources", [])
            if ours.get(s["id"], 0) < s["rows"] * (1 - MAX_ROW_LOSS)]


def _api(client: httpx.Client, token: str, method: str, path: str = "", headers: dict | None = None, **kw) -> httpx.Response:
    parts = token.split("_")  # vercel_blob_rw_<store id>_<secret>
    if len(parts) < 5:
        raise PublishError("BLOB_READ_WRITE_TOKEN is not a Vercel Blob read-write token")
    auth = {"authorization": f"Bearer {token}", "x-api-version": API_VERSION, "x-vercel-blob-store-id": parts[3]}
    api = os.environ.get("VERCEL_BLOB_API_URL") or API_URL  # same override as the SDK (tests)
    r = _request(client, method, f"{api}/{path}", headers=auth | (headers or {}), **kw)
    if r.status_code != 200:
        what = kw.get("params", {}).get("pathname") or path or "list"
        raise PublishError(f"{method} {what}: HTTP {r.status_code} {r.text[:300].replace(token, '***')}")
    return r


def put(client: httpx.Client, token: str, base: str, path: str, body: bytes, max_age: int,
        content_type: str = "application/json") -> None:
    headers = {
        "x-vercel-blob-access": "public",
        "x-content-type": content_type,
        "x-add-random-suffix": "0",
        "x-allow-overwrite": "1",  # current.json; and an object left by an interrupted run has the same bytes
        "x-cache-control-max-age": str(max_age),
    }
    r = _api(client, token, "PUT", headers=headers, params={"pathname": path}, content=body)
    url = r.json().get("url")
    if url != f"{base}/{path}":
        raise PublishError(f"uploaded {path} to {url}, not under SILLAGE_DATA_URL: token and URL are of different stores")


def put_objects(client: httpx.Client, token: str, base: str, upload: dict[str, bytes]) -> None:
    """The first one alone (a token and a URL of different stores stop there), the rest a few at a time."""
    first, *rest = upload.items()
    put(client, token, base, *first, OBJECT_MAX_AGE)
    pool = ThreadPoolExecutor(UPLOADS_IN_FLIGHT)
    try:
        for done in as_completed([pool.submit(put, client, token, base, p, b, OBJECT_MAX_AGE) for p, b in rest]):
            done.result()
    finally:
        pool.shutdown(cancel_futures=True)


def list_objects(client: httpx.Client, token: str, prefix: str = "objects/") -> list[dict]:
    """Every blob under a prefix: all pages, or an error."""
    blobs, params = [], {"prefix": prefix, "limit": "1000"}
    while True:
        page = _api(client, token, "GET", params=params).json()
        blobs += page["blobs"]
        if not page["hasMore"]:
            return blobs
        params["cursor"] = page["cursor"]


def prune(client: httpx.Client, token: str, base: str, files: dict[str, str], dry_run: bool) -> None:
    """Delete the objects `files` (the published current.json) does not name, once out of it and uploaded for KEEP."""
    r = _request(client, "GET", f"{base}/{RETIRED}", params={"t": time.time_ns()})
    if r.status_code not in (200, 404):
        raise PublishError(f"GET {base}/{RETIRED}: HTTP {r.status_code}")
    known = r.json() if r.status_code == 200 else {}
    blobs = {b["pathname"]: b for b in list_objects(client, token)}
    kept = set(files.values())
    if not dry_run and (missing := kept - set(blobs)):
        raise PublishError(f"{len(missing)} published object(s) absent from the listing: not trusting it")
    now = datetime.now(timezone.utc)
    loose = [p for p, b in sorted(blobs.items())
             if p not in kept and OBJECT.fullmatch(p) and b["url"] == f"{base}/{p}"]
    retired = {p: known.get(p) or now.isoformat() for p in loose}

    def old(stamp: str) -> bool:
        return now - datetime.fromisoformat(stamp) > KEEP

    due = [p for p in loose if old(retired[p]) and old(blobs[p]["uploadedAt"])]
    batch = due[:MAX_DELETIONS]
    print(f"prune: {len(loose)} object(s) not referenced, {len(due)} out for more than {KEEP.days} days, "
          f"{len(batch)} to delete" + (f" (at most {MAX_DELETIONS} per run)" if len(due) > len(batch) else ""))
    for p in batch:
        print(f"  {'would delete' if dry_run else 'delete'} {p}")
    if dry_run:
        return
    for i in range(0, len(batch), 100):
        _api(client, token, "POST", "delete", json={"urls": [blobs[p]["url"] for p in batch[i:i + 100]]})
    for p in batch:
        del retired[p]
    if retired != known:
        put(client, token, base, RETIRED, json.dumps(retired, separators=(",", ":")).encode(), CURRENT_MAX_AGE)


def read_back(client: httpx.Client, base: str, doc: dict) -> bool:
    for wait in READ_BACK_WAITS:
        time.sleep(wait)
        if read_live(client, base) == doc:
            return True
    return False


def try_prune(client: httpx.Client, token: str, base: str, files: dict[str, str], dry_run: bool) -> None:
    """The publication is done: a failed clean-up is said, not turned into a failed publication."""
    try:
        prune(client, token, base, files, dry_run)
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::prune not done: {str(exc).replace(token, '***')}")


def _count(doc, path: str) -> int | None:
    for key in path.split("."):
        if key.endswith("[]"):  # the length of a list
            doc = doc.get(key[:-2]) if isinstance(doc, dict) else None
            return len(doc) if isinstance(doc, list) else None
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc


def lost_counts(group: str, live: dict, local: dict) -> list[str]:
    """Counts of a live page that the local one has lost, or has much fewer of."""
    out = []
    for path, loss in PAGE_COUNTS[group]:
        before, after = _count(live, path), _count(local, path)
        if before and (after or 0) < before * (1 - loss):
            out.append(f"{path} {before} -> {'absent' if after is None else after}")
    return out


# ─── Publish ───────────────────────────────────────────────────────────────────

# The one accepted drop: outlets withdrawn from the Médias panel, and the retired fact-check lists (--retrait). The live file is first reduced to the open
# outlets, then the loss rules above apply to it unchanged: what the open outlets had may still not be lost.
WITHDRAWALS = {"medias": pages.without_withdrawn, "medias-historique": medias_historique.without_withdrawn}


def publish(only: str | None = None, dry_run: bool = False, allow_shrink: bool = False,
            allow_older: bool = False, retrait: bool = False) -> None:
    token = os.environ.get("BLOB_READ_WRITE_TOKEN", "")
    base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not dry_run and not (token and base):
        raise PublishError("BLOB_READ_WRITE_TOKEN and SILLAGE_DATA_URL must be set (or use --dry-run)")
    groups = [only] if only else list(GROUPS)
    for group in groups:
        check_group(group)
    local = {name: body for group in groups for name, body in collect(group).items()}
    too_big = [f"{n} ({len(b)} bytes)" for n, b in sorted(local.items()) if len(b) > MAX_OBJECT_BYTES]
    if too_big:
        raise PublishError(f"over {MAX_OBJECT_BYTES} bytes, the site cannot cache them: {', '.join(too_big)}")

    with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
        live = read_live(client, base) if base else None
        if not base:
            print("SILLAGE_DATA_URL not set: compared with an empty store")
        if base and live is None and only:
            raise PublishError(f"no {CURRENT} in the store yet: the first publication must be a full one (no --only)")
        old = live["files"] if live else {}
        ours = {name: object_path(body) for name, body in local.items()}
        new = {k: v for k, v in old.items() if group_of(k) not in groups} | ours

        live_meta = live_json(client, base, old, "meta.json") if "aggregates" in groups and old else None
        live_pages = {g: live_json(client, base, old, f"{g}.json") for g in (*PAGE_GROUPS, *SHARDED) if g in groups and old}
        if not allow_older and old:
            for group, name in (("aggregates", "meta.json"), ("economie", "economie.json"),
                                *((g, f"{g}.json") for g in (*PAGE_GROUPS, *SHARDED))):
                if group in groups:
                    theirs = (live_meta if group == "aggregates" else live_pages[group] if group in (*PAGE_GROUPS, *SHARDED)
                              else live_json(client, base, old, name))
                    refuse_older(theirs, json.loads(local[name]), name)

        if not allow_shrink:
            if lost := sorted(set(old) - set(new)):
                raise PublishError(f"{len(lost)} published file(s) would disappear: {lost[:5]} (--allow-shrink to accept)")
            for group, doc in live_pages.items():
                if retrait and doc and group in WITHDRAWALS and (reduced := WITHDRAWALS[group](doc)) != doc:
                    print(f"{group}: compared without the withdrawn outlets (--retrait)")
                    doc = reduced
                if doc and (lost := lost_counts(group, doc, json.loads(local[f"{group}.json"]))):
                    raise PublishError(f"{group}.json would shrink: {'; '.join(lost)} (--allow-shrink to accept"
                                       + (f"; outlets withdrawn: {medias_historique.RETRAIT}" if group in WITHDRAWALS else "") + ")")
            if "aggregates" in groups and old:
                before = len(live_json(client, base, old, "companies/index.json") or [])
                after = len(json.loads(local["companies/index.json"]))
                if after < before * (1 - MAX_COMPANY_LOSS):
                    raise PublishError(f"companies would go from {before} to {after}, more than "
                                       f"{MAX_COMPANY_LOSS:.0%} fewer (--allow-shrink to accept)")
                if lost := lost_rows(live_meta, json.loads(local["meta.json"])):
                    raise PublishError(f"source(s) with more than {MAX_ROW_LOSS:.0%} fewer rows than published: "
                                       f"{'; '.join(lost)} (--allow-shrink to accept)")
        if new == old:
            print("nothing changed: nothing written")
            return

        listed = set(old.values())
        upload = {ours[n]: local[n] for n in sorted(ours) if ours[n] not in listed}
        size = sum(map(len, upload.values()))
        largest = max(local, key=lambda n: len(local[n]))
        print(f"{len(new)} files published, {len(upload)} object(s) to upload ({size / 1e6:.1f} MB) + {CURRENT}: "
              f"{len(upload) + 1} upload operations; largest {largest} {len(local[largest])} bytes; "
              f"{len(listed - set(new.values()))} object(s) no longer referenced")
        if dry_run:
            if token and base:
                try_prune(client, token, base, new, dry_run=True)
            else:
                print("prune: not looked at (needs BLOB_READ_WRITE_TOKEN and SILLAGE_DATA_URL)")
            print("dry run: nothing written")
            return
        if upload:
            put_objects(client, token, base, upload)
        doc = {"version": 1, "publishedAt": now_iso(), "files": dict(sorted(new.items()))}
        put(client, token, base, CURRENT, json.dumps(doc, separators=(",", ":")).encode(), CURRENT_MAX_AGE)
        print(f"published: {base}/{CURRENT}")
        if read_back(client, base, doc):
            try_prune(client, token, base, new, dry_run=False)
        else:
            print(f"::warning::prune not done: the new {CURRENT} could not be read back")
