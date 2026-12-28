"""The contracts file, from the store's pointer to an indexed DuckDB database, replaced whole when a new one is published.

The Parquet file is the truth; the database is a copy made here at start and thrown away. It is built to one side and
swapped in: a question is always answered by one complete file.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from pathlib import Path

import duckdb
import httpx

log = logging.getLogger("contrats")
MEMORY = os.environ.get("CONTRATS_MEMORY", "700MB")  # the server is shared with the pod
THREADS = int(os.environ.get("CONTRATS_THREADS", "2"))
CHECK_EVERY = 900  # seconds between two looks at the pointer
QUERY_SECONDS = 5.0

# One spelling for the search: no accent, no capital, words separated by one blank. The same rule reads the question.
FOLD = "trim(regexp_replace(lower(strip_accents({})), '[^a-z0-9]+', ' ', 'g'))"
AMOUNT_ORDER = "amount DESC NULLS LAST, notified DESC, buyer_siret, id, holder_siren NULLS LAST"


class TooSlow(Exception):
    pass


class NotReady(Exception):
    pass


def build(parquet: Path, db: Path) -> int:
    db.unlink(missing_ok=True)
    con = duckdb.connect(str(db))
    try:
        con.execute(f"SET memory_limit='{MEMORY}'")
        con.execute(f"SET threads={THREADS}")
        con.execute(f"SET temp_directory='{db.parent / 'tmp'}'")
        con.execute(
            f"""CREATE TABLE contrats AS
                SELECT *, {FOLD.format("concat_ws(' ', object, buyer_name, holder_name)")} AS words
                FROM read_parquet(?) ORDER BY notified DESC, buyer_siret, id, holder_siren NULLS LAST""", [str(parquet)])
        rows = con.execute("SELECT count(*) FROM contrats").fetchall()[0][0]
        con.execute("CREATE INDEX by_contract ON contrats (id)")
        con.execute("CHECKPOINT")
        return rows
    finally:
        con.close()


class Data:
    def __init__(self, base: str, folder: Path):
        self.base, self.folder = base.rstrip("/"), folder
        self.info: dict | None = None
        self._con: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.Lock()

    # ---- loading

    def refresh(self) -> bool:
        """Load the published file if it is not the one in use. True when a new one was swapped in."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=120, headers={"user-agent": "sillage-contrats/0.1"}) as client:
            r = client.get(f"{self.base}/contrats.json")
            r.raise_for_status()
            info = r.json()
            if info.get("version") != 1:
                raise ValueError("contrats.json is not version 1")
            sha = info["sha256"]
            if self.info and self.info["sha256"] == sha:
                return False
            part = self.folder / "download.parquet"
            digest = hashlib.sha256()
            with client.stream("GET", f"{self.base}/{info['file']}") as s, part.open("wb") as out:
                s.raise_for_status()
                for chunk in s.iter_bytes():
                    digest.update(chunk)
                    out.write(chunk)
        if digest.hexdigest() != sha:
            part.unlink()
            raise ValueError("the downloaded file is not the one the pointer describes")
        self.load(part, info)
        part.unlink(missing_ok=True)
        return True

    def load(self, parquet: Path, info: dict) -> None:
        db = self.folder / f"contrats-{info['sha256'][:16]}.duckdb"
        rows = build(parquet, db)
        if rows != info["rows"]:
            db.unlink()
            raise ValueError(f"{rows} rows read, {info['rows']} announced")
        con = duckdb.connect(str(db), read_only=True, config={
            "memory_limit": MEMORY, "threads": THREADS, "enable_external_access": "false", "lock_configuration": "true"})
        with self._lock:
            old, self._con, self.info = self._con, con, info
        if old is not None:
            threading.Timer(QUERY_SECONDS * 2, old.close).start()  # questions under way end on the old file
        for other in self.folder.glob("contrats-*.duckdb"):
            if other != db:
                other.unlink()  # still readable by the connection that holds it open
        log.info("loaded %s rows, window %s", rows, info["window"])

    def follow(self) -> None:
        """Forever: look at the pointer, load what is new. A failure keeps the file in use and is tried again."""
        wait = 0.0
        while True:
            time.sleep(wait)
            try:
                self.refresh()
                wait = CHECK_EVERY
            except Exception as exc:  # noqa: BLE001
                log.warning("refresh failed: %s", exc)
                wait = min(CHECK_EVERY, max(10.0, wait * 2)) if self.info is None else CHECK_EVERY

    # ---- reading

    def ask(self, sql: str, params: list | None = None) -> list[dict]:
        """One question, on its own cursor, stopped after QUERY_SECONDS. `sql` is always one of ours, never a visitor's."""
        with self._lock:
            if self._con is None:
                raise NotReady
            cur = self._con.cursor()
        timer = threading.Timer(QUERY_SECONDS, cur.interrupt)
        timer.start()
        try:
            cur.execute(sql, params or [])
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]
        except duckdb.InterruptException:
            raise TooSlow from None
        finally:
            timer.cancel()
            cur.close()
