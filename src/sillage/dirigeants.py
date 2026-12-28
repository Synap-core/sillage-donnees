"""Les sociétés qui DIRIGENT une société : annuaire des entreprises (recherche-entreprises.api.gouv.fr, Licence Ouverte 2.0).

Sens exact, à ne jamais dépasser : « dirigée par », pas « possédée par ». Une société présidente ou gérante est très souvent la
mère, mais ce n'est pas une preuve de capital. Ces liens restent à part des liens de consolidation de GLEIF : un autre type de
relation (`dirigee-par`, `administree-par`), la qualité écrite telle que l'annuaire la donne, une autre source.

PERSONNES : les dirigeants personnes physiques ne sont ni lus, ni gardés, ni écrits, même dans le cache. `keep` ne regarde le contenu
d'un dirigeant qu'après avoir vu qu'il est « personne morale », et ne retient que son SIREN valide, sa dénomination et sa qualité.

Débit : moins de 7 requêtes par seconde (6 ici), pause et reprise sur 429. Le cache (data/cache/dirigeants.json) ne contient que des
sociétés ; une entrée est relue après 21 à 34 jours (étalé selon le SIREN) : la direction change lentement.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from .collectors.recherche_entreprises import _RateLimiter
from .config import CACHE, USER_AGENT
from .siren import clean_siren

CACHE_FILE = CACHE / "dirigeants.json"
API = "https://recherche-entreprises.api.gouv.fr/search"
MAX_RPS = 6.0
MAX_LEVELS = 6
RELATION = {"dirige": "dirigee-par", "siege": "administree-par"}
ROLES = ("dirige", "siege")


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn").strip()


def classify(quality: str | None) -> str | None:
    """`dirige` (president, gerant, associe, directeur general), `siege` (conseil), or None (commissaires aux comptes, the rest)."""
    q = _plain(quality or "")
    if not q or "commissaire" in q or "suppleant" in q:
        return None
    if q.startswith(("membre du conseil", "membre du directoire", "membre du comite")) or "administrateur" in q and "provisoire" not in q:
        return "siege"
    if q.startswith(("president du conseil", "vice-president")):
        return "siege"
    if q.startswith(("president", "gerant", "co-gerant", "cogerant", "associe", "directeur general")) or "associe unique" in q:
        return "dirige"
    return None


def keep(entry: dict) -> dict | None:
    """One `dirigeants` entry of the API -> a company that directs, or None. A natural person is never read past its type."""
    if entry.get("type_dirigeant") != "personne morale":
        return None
    siren = clean_siren(entry.get("siren"))
    role = classify(entry.get("qualite"))
    name = (entry.get("denomination") or "").strip()
    if not siren or not role or not name:
        return None
    return {"siren": siren, "name": name, "quality": entry["qualite"].strip(), "role": role}


def _rank(link: dict) -> tuple:
    """The leader to follow up the chain: a president first, then a manager, then the others, then the smallest SIREN."""
    q = _plain(link["quality"])
    return (link["role"] != "dirige", not q.startswith("president"), not q.startswith("gerant"), link["siren"])


def links_of(result: dict) -> list[dict]:
    seen, out = set(), []
    for e in result.get("dirigeants") or []:
        link = keep(e)
        if link and (link["siren"], link["role"]) not in seen and link["siren"] != result.get("siren"):
            seen.add((link["siren"], link["role"]))
            out.append(link)
    return sorted(out, key=_rank)


# ─── The cache and the API ─────────────────────────────────────────────────────

def load_cache(path: Path | None = None) -> dict:
    p = path or CACHE_FILE
    return json.loads(p.read_text()) if p.exists() else {}


def save_cache(cache: dict, path: Path | None = None) -> None:
    p = path or CACHE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".part")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(p)


def stale(entry: dict | None, siren: str, today: dt.date) -> bool:
    if entry is None:
        return True
    return (today - dt.date.fromisoformat(entry["at"])).days > 21 + int(siren) % 14


def _one(c: httpx.Client, limiter: _RateLimiter, siren: str, today: dt.date) -> tuple[str, dict | None, Counter]:
    unknown: Counter = Counter()
    for attempt in range(5):
        limiter.wait()
        try:
            r = c.get(API, params={"q": siren, "page": 1, "per_page": 1, "minimal": "true", "include": "dirigeants"})
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            hit = next((x for x in r.json().get("results", []) if x.get("siren") == siren), None)
            if hit is not None:
                for e in hit.get("dirigeants") or []:
                    if e.get("type_dirigeant") == "personne morale" and classify(e.get("qualite")) is None:
                        unknown[_plain(e.get("qualite") or "")] += 1
            return siren, {"at": today.isoformat(), "found": hit is not None, "links": links_of(hit) if hit else []}, unknown
        except (httpx.HTTPError, ValueError):
            time.sleep(2 ** attempt)
    return siren, None, unknown


def fetch(sirens: list[str], cache: dict, today: dt.date | None = None, log=print) -> dict:
    """Ask the API for the SIRENs missing or stale in `cache` (changed in place). A SIREN that fails stays as it was, and is counted."""
    today = today or dt.date.today()
    todo = [s for s in dict.fromkeys(sirens) if stale(cache.get(s), s, today)]
    limiter = _RateLimiter(MAX_RPS)
    errors, unknown = 0, Counter()
    with httpx.Client(timeout=30.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as c, ThreadPoolExecutor(4) as pool:
        for i, (siren, entry, unk) in enumerate(pool.map(lambda s: _one(c, limiter, s, today), todo), 1):
            unknown.update(unk)
            if entry is None:
                errors += 1
            else:
                cache[siren] = entry
            if i % 250 == 0:
                log(f"  annuaire: {i}/{len(todo)}")
    return {"asked": len(todo), "cached": len(set(sirens)) - len(todo), "errors": errors, "unknownQualities": unknown.most_common(15)}


# ─── The chains ────────────────────────────────────────────────────────────────

def climb(sirens: list[str], cache: dict, today: dt.date | None = None, log=print) -> dict:
    """Level by level, up to MAX_LEVELS: ask the leaders too. Returns the stats of the calls; `cache` holds every company asked."""
    stats = {"asked": 0, "cached": 0, "errors": 0, "unknownQualities": Counter()}
    level = list(dict.fromkeys(sirens))
    seen = set(level)
    for n in range(MAX_LEVELS):
        got = fetch(level, cache, today, log)
        stats["asked"] += got["asked"]
        stats["cached"] += got["cached"]
        stats["errors"] += got["errors"]
        stats["unknownQualities"].update(dict(got["unknownQualities"]))
        nxt = []
        for s in level:
            link = next((x for x in (cache.get(s) or {}).get("links", []) if x["role"] == "dirige"), None)
            if link and link["siren"] not in seen:
                seen.add(link["siren"])
                nxt.append(link["siren"])
        level = nxt
        if not level:
            break
    stats["unknownQualities"] = stats["unknownQualities"].most_common(15)
    return stats


def leaders(siren: str, cache: dict) -> list[dict]:
    return (cache.get(siren) or {}).get("links", [])


def chain_of(siren: str, cache: dict) -> list[dict]:
    """The leaders' chain from `siren`: the first `dirige` link at each level, a loop cut, at most MAX_LEVELS steps."""
    out, seen, cur = [], {siren}, siren
    for level in range(1, MAX_LEVELS + 1):
        link = next((x for x in leaders(cur, cache) if x["role"] == "dirige"), None)
        if not link or link["siren"] in seen:
            break
        out.append({**link, "level": level})
        seen.add(link["siren"])
        cur = link["siren"]
    return out
