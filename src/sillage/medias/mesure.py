"""Measure the topic matcher (sujets.py) against the hand-labelled reference: `sillage medias-mesure`.

Reference: a file of press titles read one by one, each with its topic or none. It is NOT in the public repository (press titles
are other people's texts): keep it outside the tree (`private/medias-sujets-reference.json`, ignored by git) or point to it with
SILLAGE_SUJETS_REFERENCE. Without it this command stops with a clear message; the collector itself does not need it.
Topics are split in two fixed halves (by hash of the topic id): the matcher is tuned on "tune" and "test" is read
once, at the end. The matcher itself is not trained: the labels only choose its few thresholds.

What is counted, on outlet-topic pairs (what the page states: "this outlet carried this topic"):
- A shown story is attached to the reference topic most of its articles carry (none if its articles carry none).
- precision = pairs (story, outlet) where that outlet has an article of the story's topic / all pairs shown.
- Stories with no reference topic are "orphans": real events the reference never listed (it only covers what version 1
  found) or incoherent groups, the labels cannot say which. So two precisions: `precision` counts every orphan pair as
  wrong (a floor), `precisionLabelled` ignores orphans (a ceiling). Orphans are read by hand and reported.
- recall = pairs (reference topic, outlet) found in the single best story of that topic / all reference pairs,
  over reference topics with at least `minOutlets` outlets (a smaller one is never shown).
- split topic: a reference topic whose outlets are spread over 2+ stories holding 2+ of its outlets each.
- merged story: a story with 2+ reference topics, each held by 2+ of its articles.
A story with no topic is placed in a half by the hash of its id. Titles with no topic count against precision.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from ..config import ROOT

from . import sujets


def sujets_group(arts, panel, **kw):
    return sujets.group(arts, panel, **kw)


REFERENCE = Path(os.environ.get("SILLAGE_SUJETS_REFERENCE") or ROOT / "private" / "medias-sujets-reference.json")


class NoReference(FileNotFoundError):
    """The hand-labelled reference is private and absent: the measure cannot run, nothing else depends on it."""


def half(key: str) -> str:
    return "tune" if hashlib.sha256(key.encode()).digest()[0] % 2 == 0 else "test"


def load(path: Path = REFERENCE) -> tuple[list[dict], dict[str, str]]:
    """Articles shaped like the store's (url "ref:n"), and {url: topic or None}."""
    if not path.exists():
        raise NoReference(f"reference absente : {path} (fichier privé, hors du dépôt public ; voir SILLAGE_SUJETS_REFERENCE)")
    doc = json.loads(path.read_text())
    arts, topic = [], {}
    for a in doc["articles"]:
        url = f"ref:{a['n']}"
        arts.append({"outlet": a["outlet"], "title": a["title"], "url": url, "canonical_url": url,
                     "published": a["published"], "first_seen": a["firstSeen"]})
        topic[url] = a["topic"]
    return arts, topic


def score(stories: list[dict], arts: list[dict], topic: dict, min_outlets: int = 3, which: str | None = None) -> dict:
    outlet_of = {a["url"]: a["outlet"] for a in arts}
    ref: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))  # topic -> outlet -> articles
    for a in arts:
        if topic[a["url"]]:
            ref[topic[a["url"]]][a["outlet"]] += 1
    ref = {t: o for t, o in ref.items() if len(o) >= min_outlets}
    ref = {t: o for t, o in ref.items() if which in (None, half(t))}

    shown = []  # (story, topic or None, urls)
    for s in stories:
        urls = [it["url"] for items in s["articles"].values() for it in items]
        c = Counter(topic[u] for u in urls if topic[u])
        top = sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if c else None
        if which in (None, half(top or s["id"])):
            shown.append((s, top, urls))

    good = total = good_l = total_l = 0
    merged, best, spread = [], defaultdict(int), defaultdict(list)
    for s, top, urls in shown:
        outs = {outlet_of[u] for u in urls}
        total += len(outs)
        ok = {outlet_of[u] for u in urls if top and topic[u] == top}
        good += len(ok)
        if top:
            good_l += len(ok)
            total_l += len(outs)
        if top in ref:
            best[top] = max(best[top], len(ok))
        for t in {topic[u] for u in urls if topic[u]}:
            if t in ref and len({outlet_of[u] for u in urls if topic[u] == t}) >= 2:
                spread[t].append(s["id"])
        multi = [t for t, n in Counter(topic[u] for u in urls if topic[u]).items() if n >= 2]
        if len(multi) >= 2:
            merged.append({"id": s["id"], "topics": sorted(multi), "keywords": s["keywords"][:4]})
    want = sum(len(o) for o in ref.values())
    found = sum(best[t] for t in ref)
    split = {t: sorted(set(ids)) for t, ids in spread.items() if len(set(ids)) >= 2}
    return {"precision": good / total if total else 1.0, "precisionLabelled": good_l / total_l if total_l else 1.0, "recall": found / want if want else 1.0,
            "pairsShown": total, "pairsRight": good, "pairsReference": want, "pairsFound": found,
            "topics": len(ref), "orphans": sum(1 for _, top, _ in shown if top is None), "split": sorted(split), "merged": merged, "bestOutlets": dict(best)}


def evaluate(group, path: Path = REFERENCE, min_outlets: int = 3, halves=("tune", "test")) -> dict:
    """`group(arts, panel, min_outlets)` is the matcher. Returns the scores of the asked halves and of the whole."""
    arts, topic = load(path)
    panel = sorted({a["outlet"] for a in arts})
    stories = group(arts, panel, min_outlets=min_outlets)
    out = {"all": score(stories, arts, topic, min_outlets)} if len(halves) == 2 else {}
    for h in halves:
        out[h] = score(stories, arts, topic, min_outlets, h)
    out["_stories"] = stories
    return out


def show(res: dict, names: dict[str, str] | None = None) -> str:
    lines = []
    for k in ("tune", "test", "all"):
        if k in res:
            r = res[k]
            lines.append(f"{k:5s} precision {r['precision']:.1%}..{r['precisionLabelled']:.1%} ({r['pairsRight']}/{r['pairsShown']}, {r['orphans']} orphans)  recall {r['recall']:.1%} "
                         f"({r['pairsFound']}/{r['pairsReference']})  topics {r['topics']}  split {len(r['split'])}  merged {len(r['merged'])}")
    return "\n".join(lines)
