"""EU State aid Transparency Award Module (TAM), public search, one query per SIREN of the scope.

The public search needs no account: GET the landing page (CSRF token, session cookie), POST the search form
(country France), POST the results form with `beneficiaryNationalId=<SIREN>`, then GET the CSV export of that
result. France publishes the SIREN as the « National ID ». Four requests per SIREN, a fresh session each time.

Snapshot: data/raw/eu-tam/<day>/sirens/<siren>.csv (the export as served, one file per SIREN, header only when
the SIREN has no award) + sirens.txt (the SIRENs asked, in order) + manifest.json. The run is resumable: a SIREN
whose file already exists in the day's folder is not asked again. The manifest is rewritten every
CHECKPOINT SIRENs and at the end; `extra.complete` is true only when every SIREN asked has its file, and
`extra.files` lists exactly the files the manifest covers (a build reads those, never a file written after).
`sha256` is the digest of the sorted "<siren> <sha256 of its file>" lines.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx

from ..config import RAW, WAREHOUSE, connect
from ..manifest import Source
from ..runlog import RunLog
from ..snapshot import Manifest, client, now_iso, sha256_file

BASE = "https://webgate.ec.europa.eu/competition/transparency/public"
TOKEN = re.compile(r'name="CSRFTOKEN" value="([^"]+)"')
CSV_HEAD = "Country,"
PAUSE_S = 1.2           # between two SIRENs (the four requests of one SIREN follow each other)
RETRIES = 4
BACKOFF_S = (10, 30, 90)
CHECKPOINT = 25         # rewrite the manifest every N SIRENs
MAX_CONSECUTIVE_ERRORS = 15  # the service is down or refuses us: stop, keep what is fetched


class TamError(RuntimeError):
    pass


class TamClosed(TamError):
    """The Commission redirects every request to its announced-maintenance page (seen 23 December to 4 January)."""


SHUTDOWN = "https://ec.europa.eu/temporaryshutdown"


def _token(html: str) -> str:
    m = TOKEN.search(html)
    if not m:
        raise TamError("no CSRFTOKEN in the page")
    return m.group(1)


def closed() -> bool:
    """Is the register closed for an announced maintenance? One request."""
    with client(timeout=60.0) as c:
        try:
            _Session(c).send("GET", BASE, params={"lang": "en"})
        except TamClosed:
            return True
    return False


class _Session:
    """httpx drops the TAM session cookie (`Set-Cookie: ...; domain=;` is rejected by http.cookiejar), so the
    cookies are kept by hand: name=value of every Set-Cookie, sent back in a Cookie header."""

    def __init__(self, c: httpx.Client):
        self.c, self.cookies = c, {}

    def send(self, method: str, url: str, **kw) -> httpx.Response:
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())} if self.cookies else {}
        r = self.c.request(method, url, headers=headers, **kw).raise_for_status()
        if str(r.url).startswith(SHUTDOWN):
            raise TamClosed(f"announced maintenance: {r.url}")
        for h in r.headers.get_list("set-cookie"):
            name, _, value = h.split(";", 1)[0].partition("=")
            self.cookies[name.strip()] = value.strip()
        return r


def fetch_one(siren: str) -> bytes:
    """The CSV export of the TAM public search for one National ID (country France)."""
    with client(timeout=120.0) as c:
        s = _Session(c)
        h = s.send("GET", BASE, params={"lang": "en"}).text
        h = s.send("POST", f"{BASE}/search", data={"CSRFTOKEN": _token(h), "resetSearch": "true",
                                                    "countries": "CountryFRA", "_countries": "on"}).text
        s.send("POST", f"{BASE}/search/results", data={
            "CSRFTOKEN": _token(h), "resetSearch": "true", "countries": "CountryFRA",
            "beneficiaryNationalId": siren, "currency": "EUR"})
        body = s.send("GET", f"{BASE}/search/export", params={"format": "CSV"}).content
    text = body.decode("utf-8-sig", errors="replace")
    if not text.startswith(CSV_HEAD):
        raise TamError(f"export is not a CSV: {text[:120]!r}")
    return body


def csv_rows(body: bytes) -> int:
    return sum(1 for _ in csv.reader(io.StringIO(body.decode("utf-8-sig", errors="replace")))) - 1


def scope_sirens(warehouse: Path | None = None) -> list[str]:
    """`SELECT siren FROM scope` of a built warehouse (read-only), in scope order."""
    path = Path(os.environ.get("SILLAGE_SCOPE_WAREHOUSE") or warehouse or WAREHOUSE)
    con = connect(path, read_only=True)
    try:
        return [r[0] for r in con.execute("SELECT siren FROM scope ORDER BY rank").fetchall()]
    finally:
        con.close()


def _write_atomic(path: Path, data: bytes) -> None:
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)


def _manifest(folder: Path, sirens: list[str], started: str, errors: dict[str, str], scope_from: str) -> Manifest:
    files: dict[str, list] = {}
    total_rows = total_bytes = 0
    for s in sirens:
        p = folder / "sirens" / f"{s}.csv"
        if p.exists():
            n = csv_rows(p.read_bytes())
            files[s] = [sha256_file(p), n]
            total_rows += n
            total_bytes += p.stat().st_size
    digest = hashlib.sha256("".join(f"{s} {h}\n" for s, (h, _) in sorted(files.items())).encode()).hexdigest()
    complete = len(files) == len(sirens)
    return Manifest(
        source="eu-tam", url=f"{BASE}?lang=en", file="sirens", fetchedAt=now_iso(), sha256=digest,
        bytes=total_bytes, rows=total_rows, lastUpdated=None,
        extra={"complete": complete, "startedAt": started, "sirensAsked": len(sirens), "sirensDone": len(files),
               "sirensWithRows": sum(1 for _, n in files.values() if n), "errors": errors,
               "scopeFrom": scope_from, "rowsMeaning": "lignes d'aides exportées (toutes SIREN)",
               "files": files},
    )


def _write_manifest(folder: Path, m: Manifest) -> None:
    from dataclasses import asdict

    _write_atomic(folder / "manifest.json", json.dumps(asdict(m), ensure_ascii=False, indent=1).encode())


def run(sirens: list[str], folder: Path, scope_from: str = "", progress: Path | None = None,
        pause: float = PAUSE_S, fetch=fetch_one, sleep=time.sleep) -> Manifest:
    """Fetch every SIREN not yet in `folder/sirens/`, checkpointing the manifest. Returns the last manifest."""
    (folder / "sirens").mkdir(parents=True, exist_ok=True)
    asked = folder / "sirens.txt"
    if asked.exists():  # resume: the list the run started with, plus any SIREN the scope gained since
        before = asked.read_text().split()
        sirens = before + [s for s in sirens if s not in set(before)]
    if not asked.exists() or len(sirens) != len(before):
        _write_atomic(asked, ("\n".join(sirens) + "\n").encode())
    started = now_iso()
    errors: dict[str, str] = {}
    todo = [s for s in sirens if not (folder / "sirens" / f"{s}.csv").exists()]
    print(f"eu-tam: {len(sirens)} SIREN, {len(sirens) - len(todo)} already fetched, {len(todo)} to ask", flush=True)
    consecutive = 0
    for i, s in enumerate(todo, 1):
        for attempt in range(RETRIES):
            try:
                body = fetch(s)
                _write_atomic(folder / "sirens" / f"{s}.csv", body)
                errors.pop(s, None)
                consecutive = 0
                print(f"{s} {csv_rows(body)}", flush=True)
                break
            except TamClosed:  # no company will answer: do not ask each of them four times
                _write_manifest(folder, _manifest(folder, sirens, started, errors, scope_from))
                raise
            except (httpx.HTTPError, TamError, OSError) as exc:
                errors[s] = repr(exc)[:200]
                if attempt < RETRIES - 1:
                    sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
        else:
            consecutive += 1
            print(f"{s} ERROR {errors[s]}", file=sys.stderr, flush=True)
        if i % CHECKPOINT == 0 or i == len(todo) or consecutive >= MAX_CONSECUTIVE_ERRORS:
            m = _manifest(folder, sirens, started, errors, scope_from)
            _write_manifest(folder, m)
            if progress:
                progress.write_text(json.dumps({k: m.extra[k] for k in (
                    "complete", "sirensAsked", "sirensDone", "sirensWithRows")} | {
                    "rows": m.rows, "errors": len(errors), "at": m.fetchedAt, "folder": str(folder)}) + "\n")
        if consecutive >= MAX_CONSECUTIVE_ERRORS:
            print(f"eu-tam: {consecutive} SIREN failed in a row, stopping (resume later)", file=sys.stderr)
            break
        sleep(pause)
    m = _manifest(folder, sirens, started, errors, scope_from)
    _write_manifest(folder, m)
    return m


def collect_tam(src: Source, log: RunLog, day: str | None = None) -> Manifest:
    import datetime as dt

    day = day or dt.date.today().isoformat()
    folder = RAW / src.id / day
    folder.mkdir(parents=True, exist_ok=True)
    scope_from = os.environ.get("SILLAGE_SCOPE_WAREHOUSE") or str(WAREHOUSE)
    sirens = scope_sirens()
    progress = os.environ.get("SILLAGE_TAM_PROGRESS")
    t0 = time.monotonic()
    m = run(sirens, folder, scope_from=scope_from, progress=Path(progress) if progress else None)
    log.add(src.id, status="ok" if m.extra["complete"] else "error", fetchedAt=m.fetchedAt, rows=m.rows,
            sha256=m.sha256, bytes=m.bytes, file=str(folder), duration=time.monotonic() - t0,
            complete=m.extra["complete"], sirensDone=m.extra["sirensDone"], sirensAsked=m.extra["sirensAsked"],
            errors=len(m.extra["errors"]))
    return m
