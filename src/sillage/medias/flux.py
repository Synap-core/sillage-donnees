"""`sillage medias-flux`: read the public RSS/Atom feeds of the Médias panel and keep METADATA ONLY.

Stored per article (data/medias/articles/*.parquet, append-only, one new file per run that found something new):
outlet, title, url, canonical_url, published, section, first_seen, summary_hash, summary.

What is never stored: article text, the feed's full description, any author or journalist name (the `author`,
`dc:creator` and Atom `author` elements are not even read). `summary` is the feed description with its markup
removed and cut to 240 characters at most (the plan's quotation limit); for an outlet whose text-and-data-mining
opt-out is recorded in panel.yaml, `summary` and `summary_hash` are both empty: nothing derived from the summary.

Permission: only the outlets whose `access` is `ouvert` in panel.yaml are read, kept or counted (`is_open`). The others
reserve text and data mining, forbid robots, or leave a doubt: their feeds are not asked for, and `purge` removes what
the working copy still held of them at the start of every run.

Manners: one request at a time (feeds are read one after the other, 1 s apart when the host is the same), the
User-Agent of config.USER_AGENT, conditional GET (ETag / Last-Modified kept in data/medias/state.json), robots.txt
checked for the feed path. A feed that fails (network, HTTP error, not XML, disallowed) is recorded in the run log
and never stops the others; its state is left untouched so the next run asks again.

XML safety: documents carrying a DOCTYPE or an ENTITY declaration are refused before parsing (no external
entities, no entity expansion), and the parser is the standard library's ElementTree.

Deduplication: on the canonical URL (lower-case host, no fragment, no tracking parameters, no trailing slash,
http read as https), across feeds, outlets and runs. A second run on an unchanged feed writes nothing.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
import json
import re
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from ..config import DATA, USER_AGENT
from ..runlog import RunLog
from ..snapshot import now_iso

PANEL = Path(__file__).with_name("panel.yaml")
STORE = DATA / "medias"
SUMMARY_MAX = 240
MAX_BYTES = 5_000_000
SAME_HOST_DELAY = 1.0

SCHEMA = pa.schema([(n, pa.string()) for n in (
    "outlet", "title", "url", "canonical_url", "published", "section", "first_seen", "summary_hash", "summary")])
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|xtor|at_.*|ito|cmpid|ref|rss|origin|source|xt|mc_.*)$", re.I)
_TAG = re.compile(r"<[^>]*>")


# ─── Panel ────────────────────────────────────────────────────────────────────

def load_panel(path: Path = PANEL) -> list[dict]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["outlets"]


def is_open(outlet: dict) -> bool:
    """The one rule: nothing but an explicit `access: ouvert` lets an outlet be read. No value is a no."""
    return outlet.get("access") == "ouvert"


def open_outlets(panel: list[dict] | None = None) -> list[dict]:
    return [o for o in (load_panel() if panel is None else panel) if is_open(o)]


# ─── Parsing ──────────────────────────────────────────────────────────────────

def canonical_url(url: str) -> str:
    p = urlsplit(url.strip())
    host = (p.hostname or "").lower()
    if p.port and p.port not in (80, 443):
        host += f":{p.port}"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _TRACKING.match(k)))
    return urlunsplit(("https", host, p.path.rstrip("/") or "/", query, ""))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _date(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    value = value.strip()
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clean_summary(raw: str | None) -> str:
    text = html.unescape(_TAG.sub(" ", html.unescape(raw or "")))
    return re.sub(r"\s+", " ", text).strip()


def parse_feed(body: bytes) -> list[dict]:
    """Items of an RSS 2.0 / RSS 1.0 / Atom document: title, link, published, section, summary (full, cleaned).

    The caller cuts and hashes the summary; nothing else of the feed is read (no author, no content:encoded)."""
    head = body[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in body[:65536].lower():
        raise ValueError("DOCTYPE/ENTITY declaration refused")
    root = ET.fromstring(body)
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        row = {"title": "", "link": "", "published": None, "updated": None, "section": "", "summary": ""}
        for ch in el:
            name = _local(ch.tag)
            if name == "title":
                row["title"] = clean_summary("".join(ch.itertext()))
            elif name == "link":
                href = ch.get("href")
                if href is not None:
                    if ch.get("rel", "alternate") == "alternate" or not row["link"]:
                        row["link"] = href
                elif (ch.text or "").strip():
                    row["link"] = ch.text.strip()
            elif name in ("pubdate", "published", "date"):
                row["published"] = row["published"] or _date(ch.text)
            elif name == "updated":
                row["updated"] = _date(ch.text)
            elif name == "category" and not row["section"]:
                row["section"] = clean_summary(ch.get("term") or ch.get("label") or "".join(ch.itertext()))
            elif name in ("description", "summary") and not row["summary"]:
                row["summary"] = clean_summary("".join(ch.itertext()))
        if row["title"] and row["link"].startswith(("http://", "https://")):
            row["published"] = row["published"] or row["updated"]
            row.pop("updated")
            out.append(row)
    return out


def _section(row: dict) -> str:
    if row["section"]:
        return row["section"][:80]
    first = [s for s in urlsplit(row["link"]).path.split("/") if s]
    return first[0][:80] if len(first) > 1 else ""


def to_record(outlet: dict, row: dict, first_seen: str) -> dict:
    optout = outlet["tdm"]["optout"]
    summary = "" if optout else row["summary"][:SUMMARY_MAX].rstrip()
    sh = "" if optout or not row["summary"] else hashlib.sha256(row["summary"].encode()).hexdigest()
    return {"outlet": outlet["name"], "title": row["title"], "url": row["link"],
            "canonical_url": canonical_url(row["link"]), "published": row["published"] or "",
            "section": _section(row), "first_seen": first_seen, "summary_hash": sh, "summary": summary}


# ─── Store ────────────────────────────────────────────────────────────────────

def read_articles(store: Path = STORE) -> list[dict]:
    files = sorted((store / "articles").glob("*.parquet"))
    rows: list[dict] = []
    for f in files:
        rows += pq.read_table(f, schema=SCHEMA).to_pylist()
    return rows


def open_articles(store: Path = STORE, panel: list[dict] | None = None) -> list[dict]:
    """What the analyses read: the articles of the open outlets, whatever else the store may still hold."""
    names = {o["name"] for o in open_outlets(panel)}
    return [r for r in read_articles(store) if r["outlet"] in names]


def purge(store: Path = STORE, panel: list[dict] | None = None) -> int:
    """Remove from the working copy every article, and every feed state, of an outlet that is not open. Returns the
    number of articles removed; 0, and no file touched, once done."""
    panel = load_panel() if panel is None else panel
    names = {o["name"] for o in open_outlets(panel)}
    removed = 0
    for f in sorted((store / "articles").glob("*.parquet")):
        rows = pq.read_table(f, schema=SCHEMA).to_pylist()
        keep = [r for r in rows if r["outlet"] in names]
        if len(keep) == len(rows):
            continue
        removed += len(rows) - len(keep)
        if keep:
            tmp = f.with_suffix(".tmp")
            pq.write_table(pa.Table.from_pylist(keep, schema=SCHEMA), tmp, compression="zstd")
            tmp.replace(f)
        else:
            f.unlink()
    feeds = {url for o in open_outlets(panel) for url in o["feeds"]}
    state = _load_state(store)
    if set(state) - feeds:
        _save_state(store, {k: v for k, v in state.items() if k in feeds})
    return removed


def append_articles(store: Path, records: list[dict], stamp: str) -> Path | None:
    if not records:
        return None
    d = store / "articles"
    d.mkdir(parents=True, exist_ok=True)
    final, n = d / f"{stamp}.parquet", 1
    while final.exists():  # two runs in the same second: never write over a file of the store
        n += 1
        final = d / f"{stamp}-{n}.parquet"
    tmp = final.with_suffix(".tmp")
    pq.write_table(pa.Table.from_pylist(records, schema=SCHEMA), tmp, compression="zstd")
    tmp.replace(final)
    return final


# ─── Fetching ─────────────────────────────────────────────────────────────────

class _Robots:
    def __init__(self, client: httpx.Client):
        self.client, self.cache = client, {}

    def allowed(self, url: str) -> bool:
        p = urlsplit(url)
        host = f"{p.scheme}://{p.netloc}"
        if host not in self.cache:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.client.get(f"{host}/robots.txt", timeout=20)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:  # no robots.txt (or an error page): nothing forbidden, as the standard reads it
                    rp.parse([])
            except httpx.HTTPError:
                rp.parse([])
            self.cache[host] = rp
        return self.cache[host].can_fetch(USER_AGENT, url)


def _load_state(store: Path) -> dict:
    f = store / "state.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _save_state(store: Path, state: dict) -> None:
    store.mkdir(parents=True, exist_ok=True)
    tmp = store / "state.json.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True))
    tmp.replace(store / "state.json")


def collect(log: RunLog | None = None, panel: list[dict] | None = None, store: Path = STORE,
            client: httpx.Client | None = None, delay: float = SAME_HOST_DELAY, now: str | None = None) -> dict:
    """Read every feed of the OPEN outlets once. Returns {"new": n, "feeds": ok, "failed": [...], "outlets": open ones,
    "purged": articles of the others removed from the store}; failures never raise."""
    panel = load_panel() if panel is None else panel
    purged = purge(store, panel)
    panel = open_outlets(panel)
    log = log or RunLog("medias-flux")
    own = client is None
    client = client or httpx.Client(headers={
        "User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"},
        follow_redirects=True, timeout=30)
    robots, state = _Robots(client), _load_state(store)
    seen = {r["canonical_url"] for r in read_articles(store)}
    first_seen = now or now_iso()
    new, ok, failed, last_hit = [], 0, [], {}
    try:
        for outlet in panel:
            for url in outlet["feeds"]:
                t0, host = time.monotonic(), urlsplit(url).netloc
                try:
                    if not robots.allowed(url):
                        raise PermissionError("robots.txt disallows this feed path")
                    wait = last_hit.get(host, 0) + delay - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    headers = {}
                    prev = state.get(url, {})
                    if prev.get("etag"):
                        headers["If-None-Match"] = prev["etag"]
                    if prev.get("last_modified"):
                        headers["If-Modified-Since"] = prev["last_modified"]
                    r = client.get(url, headers=headers)
                    last_hit[host] = time.monotonic()
                    if r.status_code == 304:
                        log.add(f"{outlet['id']}", url=url, status="ok", http=304, new=0, duration=time.monotonic() - t0)
                        ok += 1
                        continue
                    if r.status_code != 200:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    if r.headers.get("tdm-reservation", "").strip() == "1":
                        raise PermissionError("HTTP header reserves text and data mining: correct `access` in panel.yaml")
                    if len(r.content) > MAX_BYTES:
                        raise RuntimeError("feed larger than 5 MB")
                    rows = parse_feed(r.content)
                    if not rows:
                        raise ValueError("no item in the document")
                    fresh = []
                    for row in rows:
                        rec = to_record(outlet, row, first_seen)
                        if rec["canonical_url"] not in seen:
                            seen.add(rec["canonical_url"])
                            fresh.append(rec)
                    new += fresh
                    state[url] = {"etag": r.headers.get("etag", ""), "last_modified": r.headers.get("last-modified", ""),
                                  "checked": first_seen}
                    log.add(f"{outlet['id']}", url=url, status="ok", http=200, items=len(rows), new=len(fresh),
                            duration=time.monotonic() - t0)
                    ok += 1
                except Exception as exc:  # one dead feed never stops the others
                    last_hit[host] = time.monotonic()
                    failed.append({"outlet": outlet["id"], "url": url, "error": f"{type(exc).__name__}: {exc}"[:200]})
                    log.add(f"{outlet['id']}", url=url, status="error", error=failed[-1]["error"],
                            duration=time.monotonic() - t0)
    finally:
        if own:
            client.close()
    append_articles(store, new, first_seen.replace(":", "").replace("-", ""))
    _save_state(store, state)
    return {"new": len(new), "feeds": ok, "failed": failed, "outlets": len(panel), "purged": purged}
