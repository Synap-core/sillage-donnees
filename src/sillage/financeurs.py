"""`sillage financeurs`: validates curated/innovation-financeurs.yaml, who funded each dated advance of the Innovation tree.

The file is hand-curated from primary sources and writes nothing to the pod. It is checked, not generated:

- `roster` lists the pod ids of the advances read from the pod (kind `innovation-advance`); `advances` holds one entry
  per roster id, exactly once;
- an entry has either `funders` (each with name, country, type, source URL and an exact quoted phrase of at most
  25 words) or `non_trouve` (what was searched);
- a funder needs an explicit statement in the source: an employer is not a funder;
- an organisation is matched to a Sillage organisation only by official id (`siren`, `ror`, `cordis`), never by name.
"""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

import yaml

# The file is keyed by ids of the pod's records: it lives in the private repository that writes to the pod (curated/innovation-financeurs.yaml),
# not here. Point to it with SILLAGE_FINANCEURS, or put it in private/ (ignored by git).
FILE = Path(os.environ.get("SILLAGE_FINANCEURS") or Path(__file__).resolve().parents[2] / "private" / "innovation-financeurs.yaml")
TYPES = {"public", "private", "mixed"}
MAX_QUOTE_WORDS = 25
OFFICIAL_IDS = {"siren", "ror", "cordis"}


def load(path: Path = FILE) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _funder_problems(f: object) -> list[str]:
    if not isinstance(f, dict):
        return ["funder is not a mapping"]
    out = []
    for k in ("name", "country", "type", "url", "quote"):
        if not str(f.get(k) or "").strip():
            out.append(f"missing {k}")
    if f.get("type") and f["type"] not in TYPES:
        out.append(f"type {f['type']!r} not in {sorted(TYPES)}")
    u = urlparse(str(f.get("url") or ""))
    if f.get("url") and (u.scheme not in ("http", "https") or not u.netloc):
        out.append("url is not http(s)")
    q = str(f.get("quote") or "")
    if len(q.split()) > MAX_QUOTE_WORDS:
        out.append(f"quote has {len(q.split())} words (max {MAX_QUOTE_WORDS})")
    bad = set(f.get("ids") or {}) - OFFICIAL_IDS
    if bad:
        out.append(f"unofficial id keys {sorted(bad)}")
    return out


def validate(data: dict) -> list[str]:
    """Every problem found, as a readable line; empty when the file is sound."""
    problems: list[str] = []
    roster = data.get("roster") or []
    if len(set(roster)) != len(roster):
        problems.append("roster has duplicate ids")
    entries = data.get("advances") or []
    seen = Counter(e.get("id") for e in entries)
    for i in roster:
        if seen[i] == 0:
            problems.append(f"{i}: advance missing")
    for i, n in seen.items():
        if n > 1:
            problems.append(f"{i}: present {n} times")
        if i not in roster:
            problems.append(f"{i}: not in roster")
    for e in entries:
        tag = f"{e.get('id')} ({e.get('title', '?')})"
        funders, nf = e.get("funders"), e.get("non_trouve")
        if bool(funders) == bool(nf):
            problems.append(f"{tag}: needs exactly one of funders / non_trouve")
        for f in funders or []:
            problems += [f"{tag} / {f.get('name') if isinstance(f, dict) else '?'}: {p}" for p in _funder_problems(f)]
    return problems


def summary(data: dict) -> dict:
    entries = data.get("advances") or []
    found = [e for e in entries if e.get("funders")]
    public = [e for e in found if any(f["type"] in ("public", "mixed") for f in e["funders"])]
    names = Counter(f["name"] for e in found for f in e["funders"])
    return {"advances": len(entries), "found": len(found), "non_trouve": len(entries) - len(found),
            "with_public_funder": len(public), "top_funders": names.most_common(8)}


def run(path: Path = FILE) -> tuple[list[str], dict]:
    data = load(path)
    return validate(data), summary(data)
