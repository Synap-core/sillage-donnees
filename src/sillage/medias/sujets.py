"""Grouping of articles into stories → out/medias/sujets.json.

Method (version 2): the meaning of a title, helped by its words, never by a single link between two articles.
1. A title becomes (a) a sentence embedding from a small multilingual model (medias/embed.py, pinned, run on the CPU of
   the machine: titles go nowhere) and (b) a set of significant words, as in version 1 (lower case, no accents, words of
   4+ letters, no function words, no dates, words found in more than 6 % of the titles dropped), weighted by rarity.
   The two are blended in equal parts (METHOD.alpha) after removing the part every title shares.
2. Groups start as single articles. The two groups whose CENTRES are closest are merged, again and again, while their
   centres have a cosine of at least 0.50 and their publication dates are less than 48 h apart. An article joins a
   group through its centre, never through one article: no chains (version 1 chained, and cut chains back by hand).
3. Second pass: groups of 3+ articles whose centres reach 0.45 are merged (one event told from two angles).
4. An article whose cosine to its group's centre is under 0.30 is left out (it was a poor fit). A story is kept from 3 distinct outlets.
For each story: its articles by outlet, the words shared by at least two articles, and the panel outlets that
published no article in it ("not covered").

Measured by `sillage medias-mesure` on titles read one by one; that private reference is not in the public repository (see mesure.py).

Limits, to be read before any use:
- Titles only: a pun or a very short title can stay apart; two close events of the same person can still merge. The
  private reference only lists events version 1 had found, so groups outside it are checked by hand, not counted as right.
- "Not covered" means: no article of that outlet in the feeds we read (usually the front page or latest items),
  during the window. It does not say the outlet ignored the event, nor that it chose to; paywalled, quiet or
  rarely-refreshed feeds look absent. It is never a judgement.
- Dates are the feed's publication dates (first_seen when missing). Feeds list recent items only, so stories older
  than a few days are incomplete.
- The similarity matrix is dense (articles squared): fine for a week of the panel (~1,200 titles), not for years.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from ..config import OUT
from ..snapshot import now_iso
from . import embed
from .flux import open_articles, open_outlets

FILE = OUT / "medias" / "sujets.json"
METHOD = {"version": 2, "windowHours": 48, "minOutlets": 3, "alpha": 0.5, "joinCosine": 0.5, "mergeCosine": 0.45,
          "memberCosine": 0.3, "maxWordShare": 0.06, "model": embed.MODEL["repo"], "modelRevision": embed.MODEL["revision"]}
SENTENCE = ("Des articles de médias différents sont réunis quand le sens de leurs titres (lu par un petit modèle de "
            "langue qui tourne sur nos machines) et leurs mots proches désignent le même fait, à moins de 48 heures "
            "d'écart. Titres seuls : un jeu de mots peut échapper, deux faits proches peuvent être réunis.")

STOP = set("""
dans pour avec sans sous sur vers chez entre apres avant depuis pendant contre selon comme mais donc alors
cette cette ces ses son sa leur leurs notre votre nous vous elle elles ils est sont etait sera avoir etre fait faire
font plus moins tres aussi encore deja jamais toujours tout tous toute toutes rien quel quelle quels quelles
que qui quoi dont ou ainsi lors puis tandis quand parce comment pourquoi peut peuvent doit doivent veut veulent
ete etat fois cela celui celle ceux celles meme autre autres nouveau nouvelle nouveaux nouvelles premier premiere
dernier derniere jour jours annee ans mois semaine apres video photos photo direct live replay infos info actualite
actualites france francais francaise francaises
janvier fevrier mars avril juin juillet aout septembre octobre novembre decembre lundi mardi mercredi jeudi vendredi samedi dimanche
""".split())
_WORD = re.compile(r"[a-z0-9]+")


def words(title: str) -> set[str]:
    t = unicodedata.normalize("NFKD", title.lower().replace("’", " ").replace("'", " "))
    t = "".join(c for c in t if not unicodedata.combining(c))
    out = set()
    for w in _WORD.findall(t):
        if w in STOP:
            continue
        if w.isdigit() and (len(w) == 4 and w[:2] in ("19", "20") or int(w) <= 31):
            continue  # years and days of the month: dates are not topics
        if (w.isdigit() and len(w) >= 2) or (len(w) >= 4 and not w.isdigit()):
            out.add(w)
    return out


def _time(a: dict) -> dt.datetime:
    return dt.datetime.fromisoformat((a["published"] or a["first_seen"]).replace("Z", "+00:00"))


def _vectors(arts, embed_fn, alpha):
    """One unit vector per article: sqrt(alpha) * sentence embedding ++ sqrt(1-alpha) * tf-idf of its words.
    The cosine of two such vectors is alpha * (meaning similarity) + (1-alpha) * (words similarity)."""
    import numpy as np  # here, not at the top: `publish` and the other pages import this module without the `embed` group

    n = len(arts)
    df = Counter(w for a in arts for w in a["_w"])
    vocab = {w: i for i, w in enumerate(sorted(w for w, c in df.items() if c >= 2))}
    W = np.zeros((n, max(len(vocab), 1)))
    for i, a in enumerate(arts):
        for w in a["_w"]:
            if w in vocab:
                W[i, vocab[w]] = math.log(1 + n / df[w])
    W /= np.maximum(np.linalg.norm(W, axis=1, keepdims=True), 1e-9)
    if embed_fn is None or alpha <= 0:
        return W
    E = np.asarray(embed_fn([a["title"] for a in arts]), dtype=np.float64)
    E = E - E.mean(0)  # every title shares a common component of the model; removing it sharpens the cosine
    E /= np.maximum(np.linalg.norm(E, axis=1, keepdims=True), 1e-9)
    return np.hstack([math.sqrt(alpha) * E, math.sqrt(1 - alpha) * W]) if alpha < 1 else E


def _cluster(X, ts, window_h, thr, thr2):
    """Average-centre agglomeration. Pass 1: repeatedly merge the two closest groups (cosine of their centres) while
    that cosine is at least `thr` and their publication spans are less than `window_h` apart. An article joins a group
    only through the group's centre, never through one single member: no chaining. Pass 2: groups of 3+ articles
    about the same event (centres at least `thr2` close, a lower bar) are merged, e.g. one event told in two angles."""
    import numpy as np  # here, not at the top: `publish` and the other pages import this module without the `embed` group

    n = len(X)
    S = X.copy()
    lo, hi = ts.copy(), ts.copy()
    alive = np.ones(n, bool)
    members = [[i] for i in range(n)]
    span = window_h * 3600.0
    gap = lambda i: np.maximum(np.maximum(lo - hi[i], lo[i] - hi), 0)
    unit = lambda: S / np.maximum(np.linalg.norm(S, axis=1, keepdims=True), 1e-9)
    for floor, eligible in ((thr, lambda: alive), (thr2, lambda: alive & (np.array([len(m) for m in members]) >= 3))):
        c = unit()
        sim = c @ c.T
        for i in range(n):
            sim[i, gap(i) > span] = -1
        ok = eligible()
        sim[~ok, :] = -1
        sim[:, ~ok] = -1
        np.fill_diagonal(sim, -1)
        while True:
            k = int(np.argmax(sim))
            i, j = divmod(k, n)
            if sim[i, j] < floor:
                break
            S[i] += S[j]
            members[i] += members[j]
            lo[i], hi[i] = min(lo[i], lo[j]), max(hi[i], hi[j])
            alive[j] = False
            sim[j, :] = -1
            sim[:, j] = -1
            c = unit()
            row = c @ c[i]
            row[~alive | ~eligible() | (gap(i) > span)] = -1
            row[i] = -1
            sim[i, :] = row
            sim[:, i] = row
    return [sorted(m) for m, a in zip(members, alive) if a]


# Under this many open outlets, « N outlets talk about it » says nothing: the topics are neither computed nor published.
# On 28 December 2026 four outlets are open (32 before): over the week, three topics had three of them.
MIN_PANEL = 10


def enough(panel: list[dict] | None = None) -> bool:
    return len(open_outlets(panel)) >= MIN_PANEL


_DEFAULT = object()


def default_embed():
    """The pinned model, or an error saying how to get it: never a silent switch to another method."""
    e = embed.Embedder()
    return e.encode


def group(articles: list[dict], panel_outlets: list[str], *, window_h: int = 48, min_outlets: int = 3,
          max_share: float = 0.06, embed=_DEFAULT, alpha: float = 0.5, thr: float = 0.5, thr2: float = 0.45, member: float = 0.3) -> list[dict]:
    import numpy as np  # here, not at the top: `publish` and the other pages import this module without the `embed` group

    arts = sorted(({**a, "_t": _time(a), "_w": words(a["title"])} for a in articles), key=lambda a: a["_t"])
    df = Counter(w for a in arts for w in a["_w"])
    cap = max(3, max_share * len(arts))
    for a in arts:
        a["_w"] = {w for w in a["_w"] if df[w] <= cap}
    if not arts:
        return []
    if embed is _DEFAULT:
        embed = default_embed()
    X = _vectors(arts, embed, alpha)
    ts = np.array([a["_t"].timestamp() for a in arts])
    clusters = _cluster(X, ts, window_h, thr, thr2)

    stories = []
    for idx in clusters:
        if len(idx) < 2:
            continue
        c = X[idx].sum(0)
        c = c / max(np.linalg.norm(c), 1e-9)
        # reject incoherent members: an article too far from the centre of its group is not grouped
        idx = [i for i in idx if float(X[i] @ c) >= member]
        members = [arts[i] for i in idx]
        outlets = sorted({m["outlet"] for m in members})
        if len(outlets) < min_outlets:
            continue
        wc = Counter(w for m in members for w in m["_w"])
        shared = [w for w, n in sorted(wc.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2][:6]
        by = {o: [{"title": m["title"], "url": m["url"], "published": m["published"] or m["first_seen"]}
                  for m in members if m["outlet"] == o] for o in outlets}
        first, last = min(members, key=lambda m: m["_t"]), max(members, key=lambda m: m["_t"])
        stories.append({
            "id": hashlib.sha256(first["canonical_url"].encode()).hexdigest()[:12],
            "keywords": shared,
            "firstPublished": first["published"] or first["first_seen"],
            "lastPublished": last["published"] or last["first_seen"],
            "outletCount": len(outlets), "articleCount": len(members),
            "articles": by, "notCovered": sorted(set(panel_outlets) - set(outlets)),
        })
    return sorted(stories, key=lambda s: (-s["outletCount"], s["firstPublished"], s["id"]))


def run(dest: Path = FILE, store: Path | None = None, panel: list[dict] | None = None, since_days: int = 7) -> dict:
    kw = {"store": store} if store else {}
    arts = open_articles(panel=panel, **kw)
    if arts:
        cutoff = max(_time(a) for a in arts) - dt.timedelta(days=since_days)
        arts = [a for a in arts if _time(a) >= cutoff]
    names = sorted(o["name"] for o in open_outlets(panel))
    stories = group(arts, names)
    doc = {"generatedAt": now_iso(), "method": METHOD, "methodSentence": SENTENCE, "articlesRead": len(arts), "outletsInPanel": len(names),
           "stories": stories}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    return doc
