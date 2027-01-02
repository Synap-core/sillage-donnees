"""Raw snapshots: data/raw/<source>/<date>/<file> + manifest.json (url, fetchedAt, sha256, rows)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from .config import RAW, USER_AGENT


def client(timeout: float = 120.0) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout, connect=30.0),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    )


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Manifest:
    source: str
    url: str
    file: str
    fetchedAt: str
    sha256: str
    bytes: int
    rows: int | None = None
    lastUpdated: str | None = None  # the source's own last-modified, ISO day
    extra: dict = field(default_factory=dict)

    def write(self, folder: Path) -> None:
        (folder / "manifest.json").write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2))


def snapshot_dir(source: str, day: str | None = None) -> Path:
    day = day or dt.date.today().isoformat()
    folder = RAW / source / day
    folder.mkdir(parents=True, exist_ok=True)
    return folder


MAX_CUTS = 200
PROGRESS = 1 << 20  # a try that brought less counts as a failed one


def download(url: str, dest: Path, params: dict | None = None, retries: int = 6) -> None:
    """Stream to a .part file then rename, so a cut-off run never leaves a truncated snapshot.

    A cut connection resumes where it stopped, only when the server names the version of the file (a strong ETag, sent
    back in If-Range): a file replaced in between comes back whole (200) and is written from the start, never glued.
    `retries` counts the tries in a row that brought nothing: a server that cuts every few MB is read to the end, one
    that is down stops the run after about four minutes. `MAX_CUTS` bounds the whole.
    """
    part = dest.with_suffix(dest.suffix + ".part")
    part.unlink(missing_ok=True)
    etag: str | None = None
    attempt = 1
    for cut in range(1, MAX_CUTS + 1):
        have = part.stat().st_size if etag and part.exists() else 0
        # identity: the bytes on disk must be the bytes of the file for an offset to mean anything
        headers = {"Range": f"bytes={have}-", "If-Range": etag, "Accept-Encoding": "identity"} if have else {}
        try:
            with client(timeout=600.0) as c, c.stream("GET", url, params=params, headers=headers) as r:
                r.raise_for_status()
                resumed = r.status_code == 206
                if resumed and not r.headers.get("content-range", "").startswith(f"bytes {have}-"):
                    etag = None  # not the part asked for: start again
                    raise httpx.RemoteProtocolError(f"unexpected range {r.headers.get('content-range')!r}")
                if not resumed:
                    tag = r.headers.get("etag", "")
                    etag = tag if tag.startswith('"') and "content-encoding" not in r.headers else None
                with part.open("ab" if resumed else "wb") as f:
                    for chunk in r.iter_bytes():  # as received: a fixed chunk size would lose the last one at a cut
                        f.write(chunk)
            if dest.suffix == ".zip" and (head := part.open("rb").read(2000)).lstrip()[:1] == b"<":
                title = re.search(rb"<title>(.*?)</title>", head, re.S | re.I)  # data.assemblee-nationale.fr, from 30 Dec 2026: 200 and "Site en cours de maintenance"
                part.unlink()
                raise RuntimeError(f"la source a envoyé une page web au lieu de l'archive : {title[1].decode(errors='replace').strip() if title else 'sans titre'}")
            part.replace(dest)
            return
        except (httpx.HTTPError, OSError) as exc:
            gone = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (400, 401, 403, 404, 410)
            now = part.stat().st_size if etag and part.exists() else 0
            attempt = 1 if now - have >= PROGRESS else attempt + 1
            if attempt > retries or cut == MAX_CUTS or gone:
                raise
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 416:
                etag = None
            time.sleep(min(5 * 2 ** (attempt - 1), 120))


def latest(source: str) -> tuple[Path, Manifest] | None:
    """The newest complete snapshot of a source (one with a manifest).

    A collector that checkpoints (eu-tam) writes `extra.complete: false` until every query is done: the newest
    complete snapshot wins; when there is none yet, the newest partial one is used (its manifest says so).
    """
    base = RAW / source
    if not base.exists():
        return None
    found = []
    for folder in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True):
        m = folder / "manifest.json"
        if m.exists():
            data = json.loads(m.read_text())
            found.append((folder / data["file"], Manifest(**data)))
    complete = [f for f in found if f[1].extra.get("complete", True)]
    return (complete or found or [None])[0]


def require(source: str) -> tuple[Path, Manifest]:
    found = latest(source)
    if found is None:
        raise FileNotFoundError(f"no snapshot for {source!r}: run `uv run sillage collect {source}`")
    return found
