"""EU Financial Transparency System (FTS): yearly beneficiary files, streamed, France rows only.

Each yearly CSV (~40-120 MB) is read as it downloads and never stored whole (the machine has little disk): the
rows whose « Beneficiary country » is France are written, as served, to data/raw/eu-fts/<day>/fts_fr_<year>.csv.gz.
The upstream file's URL, Last-Modified, byte size and sha256 (computed over the stream) go into a sidecar
<year>.json and then the manifest, so the filtered snapshot stays traceable to the exact file it was cut from.
Resumable: a year whose sidecar exists in the day's folder is not downloaded again.
"""

from __future__ import annotations

import codecs
import csv
import gzip
import hashlib
import io
import json
import time
from dataclasses import asdict
from pathlib import Path

from ..manifest import Source
from ..runlog import RunLog
from ..snapshot import Manifest, client, now_iso, sha256_file, snapshot_dir

COUNTRY_COL = "Beneficiary country"
VAT_COL = "VAT number of beneficiary"
FILE = "fts_fr_{year}.csv.gz"


class _HashingStream(io.RawIOBase):
    """A readable byte stream over an httpx byte iterator that hashes and counts what passes through."""

    def __init__(self, chunks):
        self._it = iter(chunks)
        self._buf = b""
        self.sha = hashlib.sha256()
        self.size = 0

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buf:
            try:
                chunk = next(self._it)
            except StopIteration:
                return 0
            self.sha.update(chunk)
            self.size += len(chunk)
            self._buf = chunk
        n = min(len(b), len(self._buf))
        b[:n] = self._buf[:n]
        self._buf = self._buf[n:]
        return n


def filter_stream(text: io.TextIOBase, out: io.TextIOBase, country: str = "France") -> dict:
    """Copy the header and the rows of one beneficiary country; count what is kept and what is not."""
    r = csv.reader(text)
    w = csv.writer(out, lineterminator="\n")
    header = next(r)
    header[0] = header[0].lstrip("﻿")
    w.writerow(header)
    ci, vi = header.index(COUNTRY_COL), header.index(VAT_COL)
    rows = kept = short = fr_vat_elsewhere = 0
    for row in r:
        rows += 1
        if len(row) <= max(ci, vi):
            short += 1
            continue
        if row[ci] == country:
            w.writerow(row)
            kept += 1
        elif row[vi].replace(" ", "").upper().startswith("FR"):
            fr_vat_elsewhere += 1
    return {"rowsUpstream": rows, "rowsKept": kept, "shortRows": short, "frVatOtherCountry": fr_vat_elsewhere,
            "columns": len(header)}


def sniff_encoding(head: bytes) -> str:
    """The yearly files are UTF-8 with a BOM, except some (2025: Windows-1252, « Beneficiary\x92s »).
    The filtered snapshot is always written in UTF-8."""
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)  # a character may be cut at the end
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp1252"


def fetch_year(url: str, dest: Path, country: str, retries: int = 3) -> dict:
    part = dest.with_name(dest.name + ".part")
    for attempt in range(1, retries + 1):
        try:
            with client(timeout=600.0) as c, c.stream("GET", url) as resp:
                resp.raise_for_status()
                raw = _HashingStream(resp.iter_bytes(1 << 20))
                buf = io.BufferedReader(raw, 1 << 20)
                encoding = sniff_encoding(buf.peek(1 << 20))
                text = io.TextIOWrapper(buf, encoding=encoding, errors="replace", newline="")
                with gzip.open(part, "wt", encoding="utf-8", newline="") as out:
                    counts = filter_stream(text, out, country)
                declared = int(resp.headers.get("content-length") or 0)
                if declared and raw.size != declared:
                    raise OSError(f"truncated stream: {raw.size} of {declared} bytes")
                part.replace(dest)
                return {"url": url, "lastModified": resp.headers.get("last-modified"), "bytes": raw.size,
                        "encoding": encoding,
                        "sha256": raw.sha.hexdigest(), "file": dest.name, "fileSha256": sha256_file(dest),
                        "fileBytes": dest.stat().st_size, **counts}
        except Exception:
            part.unlink(missing_ok=True)
            if attempt == retries:
                raise
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


def _day(http_date: str | None) -> str | None:
    import email.utils

    try:
        return email.utils.parsedate_to_datetime(http_date).date().isoformat() if http_date else None
    except (TypeError, ValueError):
        return None


def collect_fts(src: Source, log: RunLog, folder: Path | None = None) -> Manifest:
    f = src.fetch
    first, last = f["years"]
    folder = folder or snapshot_dir(src.id)
    t0 = time.monotonic()
    years: dict[str, dict] = {}
    for year in range(first, last + 1):
        side = folder / f"{year}.json"
        if side.exists():
            years[str(year)] = json.loads(side.read_text())
            continue
        url = f["url"].format(year=year)
        print(f"  eu-fts {year}: {url}", flush=True)
        info = fetch_year(url, folder / FILE.format(year=year), f.get("country", "France"))
        side.write_text(json.dumps(info, ensure_ascii=False, indent=1))
        years[str(year)] = info
        print(f"    {info['rowsKept']} France rows of {info['rowsUpstream']} ({info['bytes'] / 1e6:.0f} MB upstream)",
              flush=True)
    digest = hashlib.sha256("".join(f"{y['file']} {y['fileSha256']}\n" for _, y in sorted(years.items())).encode())
    m = Manifest(
        source=src.id, url=f["url"], file="fts_fr_*.csv.gz", fetchedAt=now_iso(), sha256=digest.hexdigest(),
        bytes=sum(y["fileBytes"] for y in years.values()), rows=sum(y["rowsKept"] for y in years.values()),
        lastUpdated=max(filter(None, (_day(y["lastModified"]) for y in years.values())), default=None),
        extra={"years": years, "country": f.get("country", "France"),
               "rowsMeaning": "lignes dont le pays du bénéficiaire est la France (toutes années)",
               "sha256Meaning": "sha256 des lignes « fichier sha256 » des fichiers filtrés ; "
                                "sha256 de chaque fichier amont complet dans extra.years"},
    )
    (folder / "manifest.json").write_text(json.dumps(asdict(m), ensure_ascii=False, indent=1))
    log.add(src.id, status="ok", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256, bytes=m.bytes,
            lastUpdated=m.lastUpdated, file=str(folder), duration=time.monotonic() - t0,
            upstreamBytes=sum(y["bytes"] for y in years.values()))
    return m
