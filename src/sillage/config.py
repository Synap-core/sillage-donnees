"""Paths, HTTP and DuckDB settings shared by every collector."""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

ROOT = Path(os.environ.get("SILLAGE_ROOT", Path(__file__).resolve().parents[2]))
DATA = ROOT / "data"
RAW = DATA / "raw"
CACHE = DATA / "cache"
WAREHOUSE = DATA / "warehouse.duckdb"
OUT = ROOT / "out"
AGGREGATES = OUT / "aggregates"
RUNS = OUT / "runs"
SOURCES_YAML = ROOT / "sources.yaml"
CONTRACT_TS = ROOT / "contract" / "aggregates.ts"

USER_AGENT = "sillage-collector/1.0"  # generic on purpose: no name, no contact address

# The Mac running this is shared and fragile: keep DuckDB small.
DUCKDB_MEMORY_LIMIT = "3GB"
DUCKDB_THREADS = 4


def connect(path: Path | str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    if path is None:
        con = duckdb.connect()
    else:
        con = duckdb.connect(str(path), read_only=read_only)
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    con.execute("SET preserve_insertion_order=false")
    con.execute("SET enable_progress_bar=false")
    tmp = DATA / "duckdb_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{tmp}'")
    return con
