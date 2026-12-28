"""Fact-checks already published by others: metadata only (desk, title, URL, date) from each desk's public RSS.

The snapshot keeps `{title, url, date}` per item and nothing else: the feed's descriptions are article text and are
dropped on arrival. A verdict is stored only when a feed gives one as structured data; none of the feeds below does,
so `rating` / `ratingnorm` are never set and a title is never read for one.

One source per desk: a dead feed fails alone (see reperes.py).
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..snapshot import Manifest, now_iso, sha256_file, snapshot_dir
from .ownership import Get

TRACKING = ("utm_", "xtor", "at_", "fbclid", "ref")


def canonical_url(url: str) -> str:
    """Scheme/host lower-cased, fragment, tracking parameters and trailing slash dropped."""
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(TRACKING)]
    path = p.path.rstrip("/") or "/"
    return urlunsplit(("https" if p.scheme in ("http", "https") else p.scheme, p.netloc.lower(), path, urlencode(q), ""))


def parse_feed(xml: bytes) -> list[dict]:
    """Items of an RSS 2.0 feed as {title, url, date}. ValueError when it is not a feed or no item is usable."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"not XML: {exc}") from None
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("not an RSS 2.0 feed")
    items = []
    for it in channel.findall("item"):
        title, link, pub = (it.findtext(t) or "" for t in ("title", "link", "pubDate"))
        try:
            date = email.utils.parsedate_to_datetime(pub).date().isoformat()
        except (TypeError, ValueError):
            continue
        if title.strip() and link.strip().startswith("http"):
            items.append({"title": " ".join(title.split()), "url": canonical_url(link), "date": date})
    if not items:
        raise ValueError("feed without usable item (title, link, pubDate)")
    return items


def fetch_feed(sid: str, url: str, get: Callable[[str], bytes] = Get) -> Manifest:
    items = parse_feed(get(url))
    folder = snapshot_dir(sid)
    dest = folder / "items.json"
    dest.write_text(json.dumps(sorted(items, key=lambda i: (i["date"], i["url"])), ensure_ascii=False, indent=1))
    m = Manifest(source=sid, url=url, file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
                 bytes=dest.stat().st_size, rows=len(items), lastUpdated=max(i["date"] for i in items))
    m.write(folder)
    return m


def records(items: list[dict], reviewer: str) -> list[dict]:
    out = []
    for i in items:
        out.append({
            "externalId": "sillage-factcheck:" + hashlib.sha256(canonical_url(i["url"]).encode()).hexdigest()[:20],
            "profileSlug": "fact-check", "title": i["title"],
            "properties": {"reviewer": reviewer, "url": canonical_url(i["url"]), "reviewdate": i["date"]},
            "links": {}, "space": "medias"})
    return out
