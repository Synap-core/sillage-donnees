"""recherche-entreprises.api.gouv.fr: names, NAF, city, legal form for the SIRENs in scope only.

One cached JSON per SIREN in data/cache/recherche-entreprises/<siren>.json. Under 7 requests/s.
Natural persons are never kept: `dirigeants` is dropped before caching, and a SIREN whose
legal form is an individual entrepreneur (nature juridique 1xxx) is marked `person: true`
so that no page, node or list ever shows it.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from ..config import CACHE
from ..manifest import Source
from ..snapshot import client, now_iso

CACHE_DIR = CACHE / "recherche-entreprises"
DROP = ("dirigeants", "matching_etablissements", "finances", "complements")


def cache_path(siren: str) -> Path:
    return CACHE_DIR / f"{siren}.json"


def cached(siren: str) -> dict | None:
    p = cache_path(siren)
    return json.loads(p.read_text()) if p.exists() else None


def _slim(siren: str, result: dict | None) -> dict:
    if result is None:
        return {"siren": siren, "found": False, "fetchedAt": now_iso()}
    for k in DROP:
        result.pop(k, None)
    siege = result.get("siege") or {}
    nature = str(result.get("nature_juridique") or "")
    return {
        "siren": siren,
        "found": True,
        "fetchedAt": now_iso(),
        "name": result.get("nom_raison_sociale") or result.get("nom_complet"),
        "fullName": result.get("nom_complet"),
        "naf": result.get("activite_principale"),
        "natureJuridique": nature,
        # individual entrepreneurs (1xxx) and partially diffusible units are natural persons
        "person": nature.startswith("1") or result.get("statut_diffusion") == "P",
        "category": result.get("categorie_entreprise"),
        "created": result.get("date_creation"),
        "employees": result.get("tranche_effectif_salarie"),
        "city": siege.get("libelle_commune"),
        "postcode": siege.get("code_postal"),
        "active": result.get("etat_administratif") == "A",
    }


class _RateLimiter:
    """At most `rps` request starts per second, shared by the worker threads."""

    def __init__(self, rps: float):
        self.interval = 1.0 / rps
        self.next = time.monotonic()
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next)
            self.next = start + self.interval
        if start > now:
            time.sleep(start - now)


def _fetch_one(c: httpx.Client, siren: str, limiter: _RateLimiter) -> bool:
    for attempt in range(4):
        limiter.wait()
        try:
            r = c.get("https://recherche-entreprises.api.gouv.fr/search",
                      params={"q": siren, "page": 1, "per_page": 1, "minimal": "true", "include": "siege"})
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            results = [x for x in r.json().get("results", []) if x.get("siren") == siren]
            cache_path(siren).write_text(json.dumps(_slim(siren, results[0] if results else None), ensure_ascii=False))
            return True
        except (httpx.HTTPError, ValueError):
            time.sleep(2 ** attempt)
    return False


def fetch(sirens: list[str], max_rps: float = 6.0, log=print, workers: int = 4) -> dict:
    """Fetch missing SIRENs (cache hits are free), a few in flight, never above max_rps. Returns counts."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    todo = [s for s in dict.fromkeys(sirens) if not cache_path(s).exists()]
    limiter = _RateLimiter(max_rps)
    done = errors = 0
    with client(timeout=30.0) as c, ThreadPoolExecutor(workers) as pool:
        for i, ok in enumerate(pool.map(lambda s: _fetch_one(c, s, limiter), todo), 1):
            done += ok
            errors += not ok
            if i % 250 == 0:
                log(f"  recherche-entreprises: {i}/{len(todo)}")
    return {"requested": len(set(sirens)), "fetched": done, "errors": errors,
            "cached": len(set(sirens)) - len(todo)}


def cache_digest(sirens: list[str]) -> str:
    """sha256 over the cached JSON of the given SIRENs, in order: the 'snapshot' of this API source."""
    h = hashlib.sha256()
    for s in sorted(set(sirens)):
        p = cache_path(s)
        if p.exists():
            h.update(p.read_bytes())
    return h.hexdigest()


def collect_scope(src: Source, log) -> None:
    """`sillage collect recherche-entreprises`: enrich the SIRENs of the current scope."""
    from ..build import scope_sirens

    sirens = scope_sirens()
    t0 = time.monotonic()
    counts = fetch(sirens, max_rps=src.fetch.get("max_rps", 6))
    log.add(src.id, status="ok" if not counts["errors"] else "error", fetchedAt=now_iso(),
            rows=counts["requested"], sha256=cache_digest(sirens), duration=time.monotonic() - t0, **counts)
    return None
