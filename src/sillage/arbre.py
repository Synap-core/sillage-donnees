"""`sillage arbre`: an innovation tree that grows by itself from open data → out/pages/arbre.json (contract/arbre.ts).

No goal is chosen by us and no AI is used. The only human choice is curated/arbre-themes.yaml: for each of the eight themes,
the OpenAlex sub-fields it covers (and a few Wikidata classes that say "this is a thing of the theme"). Everything else is a
rule, written here and published in the page (`rules`, with how many words each one removed):

  1. Words. The keywords that OpenAlex gives to the studies of the theme's topics, counted over the last three full years.
  2. A word is kept only if it is studied enough, is not spread over many unrelated topics (a general word), is studied
     mostly in the theme (not mostly elsewhere), and is a *thing* of the theme: Wikidata says it descends, within three
     steps, from a material, a substance, a polymer, a building material, a wood, a fibre plant or a manufacturing process.
     A word with no Wikidata item is kept when its last word is the last word of at least three recognised things
     ("geopolymer concrete" ends like "reinforced concrete").
  3. Duplicates are merged (same Wikidata item, same name once plural and hyphens are removed, or two words that name
     almost the same set of studies).
  4. Names are the French labels of Wikidata (CC0). Without one, the point keeps its English name, marked `nomVerifie: false`.
  5. Measures, kept apart, never one score: work (studies of the last three full years), momentum (share of the theme's
     studies now / five years before), reach (share of the studies among the 10 % most cited), France's share, European
     money and stage (from the CORDIS projects whose title or objective holds the word; null under five projects).
  6. Links: two points studied together much more often than chance (ratio to the expected number, at least ten studies).
  7. The tree: theme, families, points. Families are computed two ways (by OpenAlex topic, by the links themselves); the
     more readable is kept, and both are described in the page.

Sources: OpenAlex (CC0), Wikidata (CC0), CORDIS Horizon Europe (CC BY 4.0). `fetch` asks them, keeps every answer under
data/raw/arbre/<day>/ and `derive` builds the page from those answers only; with `--offline` the newest snapshot is read and
nothing is downloaded. The page is written only if every check passes (`verify`).
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import re
import tempfile
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from urllib.parse import urlencode

import httpx
import yaml

from . import models_arbre as m
from .check import FORBIDDEN_WORDS
from .config import OUT, RAW, ROOT
from .manifest import load_sources
from .snapshot import download, now_iso

FILE = OUT / "pages" / "arbre.json"
SNAP = RAW / "arbre"
THEMES_FILE = ROOT / "curated" / "arbre-themes.yaml"
MAX_BYTES = 1_500_000
AGENT = "sillage-collector"
OPENALEX = "https://api.openalex.org"
WIKIDATA = "https://www.wikidata.org/w/api.php"
CORDIS_URL = "https://cordis.europa.eu/data/cordis-HORIZONprojects-csv.zip"
Result = tuple[str, bool, str]

# ─── The rules (every number is published in the page) ────────────────────────

WINDOW = 3  # the last three full years: the current year is incomplete and is never compared
GAP = 5  # the comparison years are the same three, five years earlier
MIN_WORK = 100  # studies of the theme with the word, in the window
MAX_SPREAD = 8.0  # effective number of topics (exp of the entropy) above which a word is general
MIN_CONCENTRATION = 0.01  # share of all the studies that carry the word which fall in the theme (window / all years: a floor)
MAX_DEPTH = 3  # steps up the Wikidata classes (a process is accepted at one step only: deeper, Wikidata calls data processing a manufacturing process)
MIN_HEAD_THINGS = 3  # a word without a Wikidata item is a thing if its last word ends at least this many recognised things
MERGE_JACCARD = 0.5  # two words whose studies overlap this much are one point
LINK_LIFT = 4.0  # joint studies / expected joint studies
LINK_MIN = 10  # at least this many studies together
LINKS_PER_POINT = 6  # the strongest links shown for each point
MIN_MOMENTUM_BASE = 15  # fewer studies in the comparison years: no momentum, never a ratio of small numbers
MIN_STAGE_PROJECTS = 5  # fewer projects: the stage is null, never guessed
KEEP_STUDIED = 35  # the points are the most studied words ...
KEEP_SPECIFIC = 60  # ... and the words most proper to the theme (a niche thing is not drowned by the big ones)
MAX_POINTS = 120
MIN_POINTS = 25
BATCH = 10
BUDGET_USD = 0.05  # OpenAlex without a key shares a free budget of about 0.10 dollar a day: stop far before
FAMILY_METHOD = "liens"  # kept after comparing the two (see the page's `familyTest`)
MIN_FAMILY = 3

RULES = [
    ("assez-etudie", f"Au moins {MIN_WORK} études du thème portent le mot sur les trois dernières années pleines."),
    ("pas-general", f"Le mot n'est pas dispersé sur beaucoup de sujets sans rapport (au plus {MAX_SPREAD:g} sujets « équivalents »)."),
    ("pas-ailleurs", f"Au moins {MIN_CONCENTRATION * 100:g} % de toutes les études qui portent le mot sont dans le thème."),
    ("est-une-chose", "Wikidata dit que c'est une matière, une substance, un polymère, un matériau de construction, un bois, "
                      "une plante à fibres (trois niveaux au plus) ou un procédé de fabrication (un niveau), et ni une maladie, ni un médicament, ni une pollution. "
                      f"Sans fiche Wikidata, le mot est gardé si son dernier mot termine au moins {MIN_HEAD_THINGS} choses reconnues."),
    ("doublons", "Les doublons sont fusionnés : même fiche Wikidata, même nom au pluriel ou avec un tiret près, ou deux mots "
                 f"dont les études se recoupent à plus de {int(MERGE_JACCARD * 100)} %. Les mesures d'un point fusionné sont celles de son mot le plus étudié."),
    ("selection", f"Parmi les choses restantes, on garde les {KEEP_STUDIED} plus étudiées et les {KEEP_SPECIFIC} plus propres au thème "
                  "(celles dont la plus grande part des études est dans le thème), pour qu'une chose de niche ne soit pas noyée par les grandes."),
]

# ─── Themes ────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Theme:
    slug: str
    title: str
    question: str | None
    subfields: tuple[tuple[int, str], ...]
    topics: tuple[tuple[str, str], ...]
    dropped: tuple[tuple[str, str], ...]
    classes: tuple[tuple[str, int], ...]  # (Wikidata class, steps up allowed)
    banned: tuple[str, ...]

    @property
    def filled(self) -> bool:
        return bool(self.subfields or self.topics)


def load_themes(path: Path | None = None) -> list[Theme]:
    doc = yaml.safe_load((path or THEMES_FILE).read_text(encoding="utf-8"))
    out = []
    for t in doc["themes"]:
        pairs = lambda key: tuple((x["id"], x["nom"]) for x in t.get(key, []))  # noqa: E731
        out.append(Theme(t["slug"], t["titre"], t.get("question"), pairs("sous_domaines"), pairs("sujets"), pairs("sujets_ecartes"),
                         tuple((x["id"], x.get("niveaux", MAX_DEPTH)) for x in t.get("classes", [])),
                         tuple(x["id"] for x in t.get("classes_exclues", []))))
    return out


def windows(today: dt.date) -> tuple[tuple[int, int], tuple[int, int]]:
    last = today.year - 1
    now = (last - WINDOW + 1, last)
    return now, (now[0] - GAP, now[1] - GAP)


# ─── The two APIs, recorded: a live run records, a replay reads ────────────────

class Budget(RuntimeError):
    pass


BATCH_FILTER = re.compile(r"^(?P<tf>primary_topic\.id:[^,]*),keywords\.id:(?P<ids>[^,]*),publication_year:(?P<years>[\d-]+)(?:,(?P<extra>.*))?$")


def word_key(tf: str, years: str, extra: str, kid: str) -> str:
    return f"n:{hashlib.md5(tf.encode()).hexdigest()[:10]}|{years}|{extra}|{kid}"


class Recorder:
    """Asks an API (or replays the recorded answers) and keeps every answer, so the page is derived from the snapshot alone."""

    def __init__(self, recorded: dict | None, client: httpx.Client | None, pause: float):
        self.calls: dict = dict(recorded or {})
        self.client = client
        self.pause = pause
        self.fresh = 0
        self.autosave = None  # called every 20 new answers: a run that stops keeps what it asked (the budget is a day's, not a run's)

    def _fresh(self, n: int = 1) -> None:
        before = self.fresh
        self.fresh += n
        if self.fresh // 20 > before // 20 and self.autosave:
            self.autosave()

    def _key(self, *parts) -> str:
        return json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

    def _miss(self, key: str):
        if self.client is None:
            raise KeyError(f"réponse absente de l'instantané : {key[:60]} … {key[-140:]}")


def _retry_after(r: httpx.Response, n: int) -> float:
    try:
        return min(float(r.headers.get("retry-after", "")), 120.0)
    except ValueError:
        return 5.0 * 2**n


class OpenAlex(Recorder):
    def __init__(self, recorded=None, client=None, key: str | None = None):
        super().__init__(recorded, client, 0.12)
        self.cost = 0.0
        self.key = key
        for k, v in list(self.calls.items()):  # a word is kept by itself: another list of words never asks it twice
            if k.startswith('["keywords"'):
                for r in v["results"]:
                    self.calls.setdefault(f"kw:{r['id'].rsplit('/', 1)[-1]}", r)
            elif k.startswith('["works"'):
                _, params = json.loads(k)
                hit = BATCH_FILTER.match(params["filter"])
                if hit and "|" in hit["ids"] and "groups" in v:
                    for kid, _, c in v["groups"]:
                        if kid in hit["ids"].split("|"):
                            self.calls.setdefault(word_key(hit["tf"], hit["years"], hit["extra"] or "", kid), c)
                elif hit and "|" not in hit["ids"]:  # one word asked alone: its count is the call's count
                    self.calls.setdefault(word_key(hit["tf"], hit["years"], hit["extra"] or "", hit["ids"]), v["count"])

    def ask(self, path: str, **params) -> dict:
        """One call. Answer kept: `count`, `groups` ([id, name, count]) and `results` (the selected fields)."""
        key = self._key(path, params)
        if key in self.calls:
            return self.calls[key]
        self._miss(key)
        if self.cost > BUDGET_USD:
            raise Budget(f"OpenAlex : budget de {BUDGET_USD} $ dépassé ({self.cost:.4f} $), arrêt")
        q = {**params, **({"api_key": self.key} if self.key else {})}
        for n in range(5):
            r = self.client.get(f"{OPENALEX}/{path}", params=q)
            if r.status_code in (429, 500, 502, 503, 504) and n < 4:
                time.sleep(_retry_after(r, n))
                continue
            r.raise_for_status()
            break
        d = r.json()
        self.cost += d.get("meta", {}).get("cost_usd") or 0
        ans: dict = {"count": d["meta"]["count"]}
        if d.get("group_by") is not None:
            ans["groups"] = [[g["key"].rsplit("/", 1)[-1], g.get("key_display_name") or "", g["count"]] for g in d["group_by"]]
        if path != "works":
            ans["results"] = d.get("results", [])
        self.calls[key] = ans
        self._fresh()
        time.sleep(self.pause)
        return ans

    def count(self, flt: str) -> int:
        return self.ask("works", filter=flt, per_page=1)["count"]

    def groups(self, flt: str) -> dict[str, tuple[str, int]]:
        return {k: (n, c) for k, n, c in self.ask("works", filter=flt, group_by="keywords.id", per_page=200)["groups"]}


class Wikidata(Recorder):
    def __init__(self, recorded=None, client=None):
        super().__init__(recorded, client, 0.8)

    def need(self, ids) -> None:
        todo = sorted({i for i in ids if i and i not in self.calls})
        for i in range(0, len(todo), 50):
            chunk = todo[i : i + 50]
            if self.client is None:
                raise KeyError(f"fiche Wikidata absente de l'instantané : {chunk[:3]}")
            for n in range(6):
                r = self.client.get(WIKIDATA, params={"action": "wbgetentities", "ids": "|".join(chunk), "props": "labels|claims",
                                                       "languages": "fr|en", "format": "json"})
                if r.status_code in (429, 500, 502, 503, 504) and n < 5:
                    time.sleep(_retry_after(r, n))
                    continue
                r.raise_for_status()
                break
            ents = r.json().get("entities", {})
            for qid in chunk:
                e = ents.get(qid, {})
                cl = e.get("claims", {})
                ids_of = lambda p: [c["mainsnak"]["datavalue"]["value"]["id"] for c in cl.get(p, [])  # noqa: E731
                                    if c.get("mainsnak", {}).get("datavalue")]
                lab = e.get("labels", {})
                self.calls[qid] = {"en": lab.get("en", {}).get("value"), "fr": lab.get("fr", {}).get("value"),
                                   "up": ids_of("P31") + ids_of("P279")}
            self._fresh(len(chunk))
            time.sleep(self.pause)

    def climb(self, qids: set[str], depth: int) -> None:
        """Fetch the items, then the classes above them, one level at a time."""
        frontier = set(qids)
        for _ in range(depth):
            self.need(frontier)
            frontier = {c for q in frontier for c in self.calls[q]["up"]}

    def up(self, qid: str, depth: int) -> dict[str, int]:
        """The classes above an item, each with the fewest steps to reach it (the item itself is 0)."""
        seen, frontier = {qid: 0}, {qid}
        for step in range(1, depth + 1):
            frontier = {c for q in frontier for c in self.calls.get(q, {}).get("up", [])} - seen.keys()
            seen.update({c: step for c in frontier})
        return seen


# ─── Text: normalised names ────────────────────────────────────────────────────

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"\bfibre(s?)\b", r"fiber\1", s)


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 3:
        return word[:-1]
    return word


def squash(name: str) -> str:
    """Same name once plural and hyphens are gone: `compressed earth blocks` = `compressed-earth-block`."""
    return " ".join(singular(w) for w in norm(name).split())


# ─── CORDIS: projects, stage and money ─────────────────────────────────────────

def stage_of(scheme: str) -> str | None:
    """The stage a funding scheme says: idea (ERC, MSCA), trial (RIA, proof of concept, pathfinder), field (IA, accelerator, PCP). CSA is apart."""
    s = scheme.upper()
    if "CSA" in s or s in ("HORIZON-EIT-KIC", "HORIZON-AG") or "COFUND" in s and "MSCA" not in s:
        return None
    if "MSCA" in s or (s.startswith("HORIZON-ERC") and "POC" not in s):
        return "idee"
    if s.endswith("-RIA") or s == "HORIZON-ERC-POC" or s == "HORIZON-EIC":
        return "essai"
    if s.endswith("-IA") or s.startswith("HORIZON-EIC-ACC") or s == "HORIZON-PCP":
        return "terrain"
    return None


def read_cordis_csv(fh) -> list[list]:
    csv.field_size_limit(10**8)
    rows = []
    for r in csv.DictReader(io.TextIOWrapper(fh, "utf-8-sig", newline=""), delimiter=";"):
        try:
            euros = float((r["ecMaxContribution"] or "0").replace(",", "."))
        except ValueError:
            euros = 0.0
        rows.append([r["fundingScheme"], euros, " " + norm(r["title"]) + " ", " " + norm(r["objective"]) + " "])
    return rows


def read_cordis(zip_path: Path) -> list[list]:
    """[[scheme, euros, normalised title, normalised objective]] of every project of the archive."""
    with zipfile.ZipFile(zip_path) as z, z.open("project.csv") as fh:
        return read_cordis_csv(fh)


MIN_MENTIONS = 3  # a one-word name that is also an everyday word ("concrete" as "not abstract") must be in the title or said this often


def cordis_for(names: list[str], projects: list[list]) -> dict:
    """Projects that speak of the thing: a name (a plural counts) in the title, or in the objective (once for a name of
    several words, MIN_MENTIONS times for a name of one word), with the money and the stages."""
    needles: dict[str, bool] = {}  # needle -> a name of one word
    for n in names:
        s = norm(n)
        if len(s) < 3:
            continue
        one = " " not in s
        for needle in {f" {s} ", f" {s}s ", f" {s[:-1]} " if s.endswith("s") else f" {s} "}:
            needles[needle] = one
    tally: Counter[str] = Counter()
    euros, projects_n = 0.0, 0
    for scheme, money, title, objective in projects:
        if any(x in title or objective.count(x) >= (MIN_MENTIONS if one else 1) for x, one in needles.items()):
            projects_n += 1
            euros += money
            tally[stage_of(scheme) or "csa"] += 1
    staged = tally["idee"] + tally["essai"] + tally["terrain"]
    stage = None
    if staged >= MIN_STAGE_PROJECTS:
        order = ["idee"] * tally["idee"] + ["essai"] * tally["essai"] + ["terrain"] * tally["terrain"]
        stage = order[(staged - 1) // 2]  # the median stage of the ordered projects: no tie
    return {"euros": round(euros), "projets": projects_n, "idee": tally["idee"], "essai": tally["essai"], "terrain": tally["terrain"],
            "csa": tally["csa"], "stade": stage}


# ─── The tree ──────────────────────────────────────────────────────────────────

@dataclass
class Word:
    id: str
    name: str
    work: int  # studies in the window, summed over the theme's topics (a floor: each topic lists its 200 first words)
    topics: dict[str, int]
    works_all: int = 0
    qid: str | None = None


def spread(topics: dict[str, int]) -> float:
    tot = sum(topics.values())
    return math.exp(-sum(c / tot * math.log(c / tot) for c in topics.values())) if tot else 0.0


def theme_topics(theme: Theme, oa: OpenAlex) -> dict[str, str]:
    found: dict[str, str] = {}
    for sid, _ in theme.subfields:
        for t in oa.ask("topics", filter=f"subfield.id:{sid}", per_page=200, select="id,display_name")["results"]:
            found[t["id"].rsplit("/", 1)[-1]] = t["display_name"]
    if theme.topics:
        ids = "|".join(i for i, _ in theme.topics)
        for t in oa.ask("topics", filter=f"id:{ids}", per_page=200, select="id,display_name")["results"]:
            found[t["id"].rsplit("/", 1)[-1]] = t["display_name"]
    for tid, _ in theme.dropped:
        found.pop(tid, None)
    return found


def candidate_words(topics: dict[str, str], oa: OpenAlex, years: tuple[int, int]) -> dict[str, Word]:
    words: dict[str, Word] = {}
    for tid in sorted(topics):
        for kid, (name, count) in oa.groups(f"primary_topic.id:{tid},publication_year:{years[0]}-{years[1]}").items():
            w = words.setdefault(kid, Word(kid, name, 0, {}))
            w.work += count
            w.topics[tid] = count
    return words


def read_keywords(words: dict[str, Word], oa: OpenAlex) -> None:
    need = sorted(k for k in words if f"kw:{k}" not in oa.calls)
    for i in range(0, len(need), 100):
        chunk = need[i : i + 100]
        for r in oa.ask("keywords", filter="id:" + "|".join(chunk), per_page=100, select="id,works_count,ids")["results"]:
            oa.calls[f"kw:{r['id'].rsplit('/', 1)[-1]}"] = r
    for k, w in words.items():
        r = oa.calls.get(f"kw:{k}")
        if r:
            w.works_all = r["works_count"]
            w.qid = (r.get("ids", {}).get("wikidata") or "").rsplit("/", 1)[-1] or None


def pick_things(words: dict[str, Word], theme: Theme, oa: OpenAlex, wd: Wikidata, funnel: dict) -> list[Word]:
    """Rules 1 to 4: from the candidate words to the things."""
    classes, banned = dict(theme.classes), set(theme.banned)
    first = []
    for w in sorted(words.values(), key=lambda x: x.id):
        if w.work < MIN_WORK:
            funnel["assez-etudie"].append(w.name)
        elif spread(w.topics) > MAX_SPREAD:
            funnel["pas-general"].append(w.name)
        else:
            first.append(w)
    read_keywords({w.id: w for w in first}, oa)  # the global count of a word is asked only for those that passed
    kept = []
    for w in first:
        if not w.works_all or w.work / w.works_all < MIN_CONCENTRATION:
            funnel["pas-ailleurs"].append(w.name)
        else:
            kept.append(w)
    wd.climb({w.qid for w in kept if w.qid}, MAX_DEPTH)
    things, heads = [], Counter()
    nothing = []
    for w in kept:
        if w.qid:
            above = wd.up(w.qid, MAX_DEPTH)
            if any(above.get(c, 99) <= steps for c, steps in classes.items()) and not above.keys() & banned:
                things.append(w)
                heads[singular(norm(w.name).split()[-1])] += 1
            else:
                funnel["est-une-chose"].append(w.name)
        else:
            nothing.append(w)
    for w in nothing:
        head = singular(norm(w.name).split()[-1])
        if heads[head] >= MIN_HEAD_THINGS and len(norm(w.name).split()) > 1:
            things.append(w)
        else:
            funnel["est-une-chose"].append(w.name)
    return things


def merge_same(things: list[Word], wd: Wikidata) -> list[list[Word]]:
    """Same Wikidata item or same squashed name: one group."""
    parent = {w.id: w.id for w in things}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_key: dict[str, str] = {}
    for w in sorted(things, key=lambda x: (-x.work, x.id)):
        for key in (f"q:{w.qid}" if w.qid else None, f"n:{squash(w.name)}"):
            if key:
                if key in by_key:
                    parent[find(w.id)] = find(by_key[key])
                else:
                    by_key[key] = w.id
    groups: dict[str, list[Word]] = defaultdict(list)
    for w in things:
        groups[find(w.id)].append(w)
    return [sorted(g, key=lambda x: (-x.work, x.id)) for g in groups.values()]


def merge_groups(groups: list[list[Word]], co: dict[str, dict[str, int]], counts: dict[str, int]) -> list[list[Word]]:
    """Two groups whose lead words name almost the same studies are one (the studies of both, over their union)."""
    parent = list(range(len(groups)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    lead = [g[0].id for g in groups]
    for i, j in combinations(range(len(groups)), 2):
        a, b = lead[i], lead[j]
        both = max(co.get(a, {}).get(b, 0), co.get(b, {}).get(a, 0))
        union = counts[a] + counts[b] - both
        if union > 0 and both / union >= MERGE_JACCARD:
            parent[find(j)] = find(i)
    out: dict[int, list[list[Word]]] = defaultdict(list)
    for i, g in enumerate(groups):
        out[find(i)].append(g)
    return [[w for g in sorted(gs, key=lambda g: (-counts[g[0].id], g[0].id)) for w in g] for gs in out.values()]


def communities(nodes: list[str], weight: dict[tuple[str, str], float]) -> dict[str, int]:
    """Greedy modularity (Clauset-Newman-Moore) on the weighted links: deterministic, no parameter."""
    comm = {n: i for i, n in enumerate(sorted(nodes))}
    total = sum(weight.values())
    if total <= 0:
        return comm
    deg: dict[int, float] = defaultdict(float)
    link: dict[tuple[int, int], float] = defaultdict(float)
    for (a, b), w in weight.items():
        deg[comm[a]] += w
        deg[comm[b]] += w
        x, y = sorted((comm[a], comm[b]))
        link[(x, y)] += w
    while True:
        best, pair = 0.0, None
        for (x, y), w in sorted(link.items()):
            if x == y:
                continue
            gain = w / total - deg[x] * deg[y] / (2 * total * total)
            if gain > best + 1e-12:
                best, pair = gain, (x, y)
        if pair is None:
            break
        x, y = pair
        for k in [k for k in link if y in k]:
            w = link.pop(k)
            other = k[0] if k[1] == y else k[1]
            nk = tuple(sorted((x, x if other == y else other)))
            link[nk] += w
        deg[x] += deg.pop(y)
        for n, c in comm.items():
            if c == y:
                comm[n] = x
    return comm


def modularity(comm: dict[str, int], weight: dict[tuple[str, str], float]) -> float:
    total = sum(weight.values())
    if total <= 0:
        return 0.0
    inside, deg = 0.0, defaultdict(float)
    for (a, b), w in weight.items():
        deg[comm[a]] += w
        deg[comm[b]] += w
        inside += w if comm[a] == comm[b] else 0.0
    return inside / total - sum((d / (2 * total)) ** 2 for d in deg.values())


def build_theme(theme: Theme, oa: OpenAlex, wd: Wikidata, projects: list[list], today: dt.date) -> dict:
    now, before = windows(today)
    funnel: dict[str, list[str]] = defaultdict(list)
    topics = theme_topics(theme, oa)
    words = candidate_words(topics, oa, now)
    n_words = len(words)
    things = pick_things(words, theme, oa, wd, funnel)
    n_things = len(things)
    tf = "primary_topic.id:" + "|".join(sorted(topics))
    yr = lambda y: f"publication_year:{y[0]}-{y[1]}"  # noqa: E731
    theme_now, theme_before = oa.count(f"{tf},{yr(now)}"), oa.count(f"{tf},{yr(before)}")
    theme_fr = oa.count(f"{tf},{yr(now)},authorships.countries:FR")
    theme_top = oa.count(f"{tf},{yr(now)},citation_normalized_percentile.is_in_top_10_percent:true")

    # Measures of the lead word of each group (the most studied of the words merged by name), ten words a call.
    groups = merge_same(things, wd)

    def many(ids: list[str], extra: str, years: tuple[int, int]) -> dict[str, int]:
        """The count of each word, ten at a time (a word missing from the 200 first of a batch is asked alone); each is kept by itself."""
        tail = f",{extra}" if extra else ""
        span = f"{years[0]}-{years[1]}"
        need = [k for k in ids if word_key(tf, span, extra, k) not in oa.calls]
        for i in range(0, len(need), BATCH):
            chunk = need[i : i + BATCH]
            got = oa.groups(f"{tf},keywords.id:{'|'.join(chunk)},publication_year:{span}{tail}")
            for k in chunk:
                oa.calls[word_key(tf, span, extra, k)] = got[k][1] if k in got else oa.count(f"{tf},keywords.id:{k},publication_year:{span}{tail}")
        return {k: oa.calls[word_key(tf, span, extra, k)] for k in ids}

    studied = sorted(groups, key=lambda g: (-g[0].work, g[0].id))[:KEEP_STUDIED]
    specific = sorted(groups, key=lambda g: (-g[0].work / g[0].works_all, g[0].id))[:KEEP_SPECIFIC]
    chosen = {g[0].id for g in studied} | {g[0].id for g in specific}
    kept_groups = [g for g in groups if g[0].id in chosen]
    funnel["selection"] = [g[0].name for g in groups if g[0].id not in chosen]
    c_now = many(sorted(g[0].id for g in kept_groups), "", now)
    kept_groups.sort(key=lambda g: (-c_now[g[0].id], g[0].id))
    ids = sorted(g[0].id for g in kept_groups)
    c_before = many(ids, "", before)
    c_fr = many(ids, "authorships.countries:FR", now)
    c_top = many(ids, "citation_normalized_percentile.is_in_top_10_percent:true", now)

    # The words studied with each lead word (one call each), then the groups whose studies overlap are merged.
    co: dict[str, dict[str, int]] = {}
    counts: dict[str, int] = dict(c_now)
    for i in ids:
        g = oa.ask("works", filter=f"{tf},keywords.id:{i},{yr(now)}", group_by="keywords.id", per_page=200)
        counts[i] = g["count"]
        co[i] = {k: c for k, _, c in g["groups"] if k != i}
    kept_groups = merge_groups(kept_groups, co, counts)
    kept_groups.sort(key=lambda g: (-c_now[g[0].id], g[0].id))
    funnel["doublons"] = [x.name for g in kept_groups for x in g[1:]]
    points = []

    for g in kept_groups:
        lead = g[0]
        fr = wd.calls.get(lead.qid or "", {}).get("fr")
        names = [x.name for x in g]
        stage = cordis_for(names, projects)
        n_now, n_before = c_now[lead.id], c_before[lead.id]
        share_now, share_before = n_now / theme_now, (n_before / theme_before if theme_before else 0.0)
        momentum = round(share_now / share_before, 2) if n_before >= MIN_MOMENTUM_BASE and share_before > 0 else None
        dom_topic = max((t for x in g for t in x.topics), key=lambda t: sum(x.topics.get(t, 0) for x in g))
        points.append({
            "id": lead.id, "nom": fr or lead.name, "nomVerifie": bool(fr), "nomAnglais": lead.name,
            "aussiAppele": [x.name for x in g[1:]], "wikidata": lead.qid,
            "famille": "", "sujet": dom_topic,
            "travail": n_now, "avant": n_before, "elan": momentum,
            "portee": round(c_top[lead.id] / n_now, 3) if n_now else None,
            "france": {"etudes": c_fr[lead.id], "part": round(c_fr[lead.id] / n_now, 3) if n_now else None},
            "argent": {"euros": stage["euros"], "projets": stage["projets"]},
            "stade": {"valeur": stage["stade"], "idee": stage["idee"], "essai": stage["essai"], "terrain": stage["terrain"],
                      "projets": stage["idee"] + stage["essai"] + stage["terrain"], "ecartes": stage["csa"]},
        })
    by_id = {p["id"]: p for p in points}

    # Links: the lead words, studied together (ratio to the expected number).
    links = []
    for a, b in combinations(sorted(by_id), 2):
        both = max(co.get(a, {}).get(b, 0), co.get(b, {}).get(a, 0))
        if both < LINK_MIN:
            continue
        lift = both * theme_now / (counts[a] * counts[b])
        if lift >= LINK_LIFT:
            links.append({"a": a, "b": b, "ensemble": both, "rapport": round(lift, 1)})
    degree: dict[str, list[dict]] = defaultdict(list)
    for lk in sorted(links, key=lambda x: (-x["rapport"], -x["ensemble"], x["a"], x["b"])):
        degree[lk["a"]].append(lk)
        degree[lk["b"]].append(lk)
    keep = {id(lk) for p in by_id for lk in degree[p][:LINKS_PER_POINT]}
    shown = [lk for lk in links if id(lk) in keep]

    # Families: two ways, then the more readable.
    weight = {(lk["a"], lk["b"]): lk["ensemble"] / (counts[lk["a"]] + counts[lk["b"]] - lk["ensemble"]) for lk in links}
    comm = communities(sorted(by_id), weight)
    size = Counter(comm.values())
    by_topic = {p["id"]: ("t", p["sujet"]) for p in points}
    apart = Counter(by_topic[i] for i in by_id if size[comm[i]] < MIN_FAMILY)  # points no link joins: filed by their topic
    by_link = {i: ("l", comm[i]) if size[comm[i]] >= MIN_FAMILY else by_topic[i] if apart[by_topic[i]] >= MIN_FAMILY else ("x", 0) for i in by_id}
    test = {}
    chosen = {}
    for method, assign in (("liens", by_link), ("sujets", by_topic)):
        fam: dict = defaultdict(list)
        for pid, f in assign.items():
            fam[f].append(pid)
        small = [f for f, members in fam.items() if len(members) < MIN_FAMILY or f[0] == "x"]
        n_in = sum(len(v) for f, v in fam.items() if f not in small)
        inside = sum(lk["ensemble"] for lk in links if assign[lk["a"]] == assign[lk["b"]])
        every = sum(lk["ensemble"] for lk in links) or 1
        test[method] = {"familles": len(fam) - len(small), "petites": sum(len(fam[f]) for f in small), "plusGrande": max(len(v) for v in fam.values()) if fam else 0,
                        "partDesPointsEnFamille": round(n_in / len(points), 3) if points else 0.0,
                        "partDesLiensDedans": round(inside / every, 3)}
        chosen[method] = (assign, fam, small)
    assign, fam, small = chosen[FAMILY_METHOD]
    families = []
    rest = [p for f in small for p in fam[f]]
    for f, members in sorted(fam.items(), key=lambda kv: (-len(kv[1]), str(kv[0]))):
        if f in small:
            continue
        members.sort(key=lambda i: (-by_id[i]["travail"], i))
        lead_pt = by_id[members[0]]
        families.append({"id": f"f{len(families) + 1}", "nom": f"Autour de : {lead_pt['nom']}", "nomVerifie": lead_pt["nomVerifie"],
                         "tete": lead_pt["id"], "points": members})
    if rest:
        rest.sort(key=lambda i: (-by_id[i]["travail"], i))
        families.append({"id": f"f{len(families) + 1}", "nom": "Points isolés", "nomVerifie": True, "tete": None, "points": rest})
    for f in families:
        for pid in f["points"]:
            by_id[pid]["famille"] = f["id"]
    for p in points:
        p.pop("sujet")
    points.sort(key=lambda p: (-p["travail"], p["id"]))
    funnel_out = [{"id": rid, "texte": text, "ecartes": len(funnel.get(rid, [])), "exemples": sorted(funnel.get(rid, []), key=lambda s: (len(s), s))[:6]}
                  for rid, text in RULES]
    return {
        "slug": theme.slug, "titre": theme.title, "question": theme.question, "rempli": True,
        "sousDomaines": [{"id": str(i), "nom": n} for i, n in theme.subfields], "sujets": len(topics),
        "etudes": {"travail": theme_now, "avant": theme_before, "france": theme_fr, "partFrance": round(theme_fr / theme_now, 3),
                   "top10": round(theme_top / theme_now, 3)},
        "mots": {"candidats": n_words, "choses": n_things, "points": len(points)},
        "regles": funnel_out, "familles": families, "points": points, "liens": shown,
        "essaiFamilles": {"gardee": FAMILY_METHOD, "liens": test["liens"], "sujets": test["sujets"]},
        "absent": None,
    }


def empty_theme(theme: Theme) -> dict:
    return {"slug": theme.slug, "titre": theme.title, "question": theme.question, "rempli": False, "sousDomaines": [], "sujets": 0,
            "etudes": None, "mots": {"candidats": 0, "choses": 0, "points": 0}, "regles": [], "familles": [], "points": [], "liens": [],
            "essaiFamilles": None, "absent": "Ce thème n'est pas encore rempli : aucun sous-domaine n'est choisi pour lui."}


# ─── Page ──────────────────────────────────────────────────────────────────────

def derive(oa: OpenAlex, wd: Wikidata, projects: list[list], stamps: dict, today: dt.date | None = None, generated_at: str | None = None,
           themes: list[Theme] | None = None) -> bytes:
    today = today or dt.date.today()
    themes = themes or load_themes()
    now, before = windows(today)
    out = [build_theme(t, oa, wd, projects, today) if t.filled else empty_theme(t) for t in themes]
    pts = [p for t in out for p in t["points"]]
    src = load_sources()
    sources = [{"id": sid, "label": label, "publisher": src[sid].publisher, "url": url, "licence": src[sid].licence, "date": stamps.get(sid),
                "fetchedAt": (generated_at or now_iso())[:10]}
               for sid, label, url in (("arbre-openalex", "OpenAlex : sujets, mots-clés et comptes d'études", "https://openalex.org/"),
                                       ("arbre-wikidata", "Wikidata : classes et noms français", "https://www.wikidata.org/"),
                                       ("arbre-cordis", "CORDIS : projets Horizon Europe", "https://cordis.europa.eu/"))]
    doc = {
        "version": m.ARBRE_VERSION, "generatedAt": generated_at or now_iso(),
        "fenetres": {"travail": {"de": now[0], "a": now[1]}, "avant": {"de": before[0], "a": before[1]}},
        "themes": out, "sources": sources,
        "couverture": {"themes": len(out), "themesRemplis": sum(t["rempli"] for t in out), "points": len(pts),
                       "liens": sum(len(t["liens"]) for t in out), "familles": sum(len(t["familles"]) for t in out),
                       "nomsFrancais": sum(p["nomVerifie"] for p in pts)},
        "limites": [
            "Un point est un mot-clé que l'on trouve dans des études scientifiques : l'activité de recherche n'est pas l'utilité d'une chose, ni sa réussite.",
            "Les études sont comptées dans la base mondiale OpenAlex, où l'anglais domine : une chose étudiée surtout dans une autre langue est sous-comptée.",
            "Des publications ne disent pas un avancement : un chiffre qui monte dit qu'on en parle plus, pas que la chose marche mieux.",
            "Les mots-clés sont attribués aux études par un algorithme d'OpenAlex, et les classes viennent de Wikidata, que chacun peut modifier : des erreurs restent possibles.",
            "L'argent européen et le stade viennent des projets Horizon Europe dont le titre ou le résumé contient le mot : ce n'est pas l'argent dépensé pour la chose, et un mot très courant en attrape trop.",
            "Un nom écrit avec `nomVerifie: false` est l'anglais de la source, à relire.",
        ],
    }
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


# ─── Checks ────────────────────────────────────────────────────────────────────

def verify(body: bytes, today: dt.date | None = None) -> list[Result]:
    today = today or dt.date.today()
    out: list[Result] = [("arbre:taille", len(body) <= MAX_BYTES, f"{len(body)} octets")]
    try:
        page = m.ArbreFile.model_validate(json.loads(body))
    except ValueError as exc:
        return [*out, ("arbre:contrat", False, str(exc)[:300])]
    out.append(("arbre:contrat", page.version == m.ARBRE_VERSION, f"contract/arbre.ts v{m.ARBRE_VERSION}"))
    slugs = [t.slug for t in page.themes]
    wanted = [t.slug for t in load_themes()]
    out.append(("arbre:themes", slugs == wanted and len(slugs) == 8, f"{len(slugs)} thèmes, dans l'ordre du fichier relu"))
    now, _ = windows(today)
    out.append(("arbre:fenetres", page.fenetres.travail.a == now[1] and page.fenetres.travail.de == now[0]
                and page.fenetres.avant.a - page.fenetres.travail.a == -GAP and page.fenetres.travail.a < today.year,
                f"{page.fenetres.travail.de}-{page.fenetres.travail.a} contre {page.fenetres.avant.de}-{page.fenetres.avant.a} : l'année en cours n'est pas comparée"))
    problems: dict[str, list[str]] = {k: [] for k in ("remplissage", "points", "familles", "liens", "mesures", "stade", "regles", "noms")}
    texts = [*page.limites]
    for t in page.themes:
        filled = t.rempli
        if filled == bool(t.absent):
            problems["remplissage"].append(t.slug)
        if not filled:
            if t.points or t.familles or t.liens:
                problems["remplissage"].append(f"{t.slug} : points sans thème rempli")
            continue
        n = len(t.points)
        if not MIN_POINTS <= n <= MAX_POINTS or n != t.mots.points:
            problems["points"].append(f"{t.slug} : {n} points")
        ids = [p.id for p in t.points]
        if len(set(ids)) != n:
            problems["points"].append(f"{t.slug} : identifiants en double")
        fam = {f.id: f for f in t.familles}
        placed = [i for f in t.familles for i in f.points]
        if sorted(placed) != sorted(ids) or any(p.famille not in fam or p.id not in fam[p.famille].points for p in t.points):
            problems["familles"].append(f"{t.slug} : un point sans famille ou dans deux")
        if any(lk.a not in ids or lk.b not in ids or lk.a >= lk.b or lk.ensemble < LINK_MIN or lk.rapport < LINK_LIFT for lk in t.liens):
            problems["liens"].append(f"{t.slug} : lien hors des points ou sous le seuil")
        for p in t.points:
            if p.travail < MIN_WORK or p.avant < 0 or (p.elan is not None and (not math.isfinite(p.elan) or p.elan < 0)):
                problems["mesures"].append(f"{p.id} travail={p.travail} élan={p.elan}")
            if p.portee is not None and not 0 <= p.portee <= 1 or p.france.etudes > p.travail or (p.france.part is not None and not 0 <= p.france.part <= 1):
                problems["mesures"].append(f"{p.id} portée/France hors de 0 à 1")
            if (p.elan is None) != (p.avant < MIN_MOMENTUM_BASE):
                problems["mesures"].append(f"{p.id} élan et base incohérents")
            st = p.stade
            if st.projets != st.idee + st.essai + st.terrain or (st.projets < MIN_STAGE_PROJECTS) != (st.valeur is None) \
                    or st.valeur not in (None, "idee", "essai", "terrain"):
                problems["stade"].append(f"{p.id} stade={st.valeur} sur {st.projets} projets")
            if not p.nomVerifie and p.nom != p.nomAnglais:
                problems["noms"].append(p.id)
            texts.append(p.nom)
        texts += [f.nom for f in t.familles]
        if [r.id for r in t.regles] != [r for r, _ in RULES] or t.mots.points != n:
            problems["regles"].append(t.slug)
    bad = [x for x in texts if FORBIDDEN_WORDS.search(x)]
    out.append(("arbre:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    for name, label in (("remplissage", "un thème rempli a des points, un thème vide le dit"), ("points", f"{MIN_POINTS} à {MAX_POINTS} points par thème rempli, sans doublon"),
                        ("familles", "chaque point est dans une seule famille"), ("liens", "chaque lien relie deux points et passe les seuils"),
                        ("mesures", "mesures dans leurs bornes, élan absent si la base est trop petite"),
                        ("stade", f"stade absent sous {MIN_STAGE_PROJECTS} projets, jamais deviné"), ("regles", "les règles publiées sont celles du code"),
                        ("noms", "un nom non vérifié est l'anglais de la source")):
        out.append((f"arbre:{name}", not problems[name], label if not problems[name] else "; ".join(problems[name][:4])))
    c = page.couverture
    pts = [p for t in page.themes for p in t.points]
    out.append(("arbre:couverture", c.points == len(pts) and c.themes == 8 and c.themesRemplis == sum(t.rempli for t in page.themes)
                and c.liens == sum(len(t.liens) for t in page.themes) and c.nomsFrancais == sum(p.nomVerifie for p in pts),
                f"{c.points} points, {c.liens} liens, {c.familles} familles"))
    out.append(("arbre:sources", all(s.licence and s.url for s in page.sources) and len(page.sources) == 3, "trois sources, chacune avec sa licence"))
    return out


# ─── Snapshots ─────────────────────────────────────────────────────────────────

def save(oa: OpenAlex, wd: Wikidata, projects: list[list], stamps: dict, day: str | None = None, root: Path | None = None,
         complete: bool = True) -> Path:
    folder = (root or SNAP) / (day or dt.date.today().isoformat())
    folder.mkdir(parents=True, exist_ok=True)
    files = {"openalex.json": json.dumps(oa.calls, ensure_ascii=False, separators=(",", ":")).encode(),
             "wikidata.json": json.dumps(wd.calls, ensure_ascii=False, separators=(",", ":")).encode(),
             "cordis.json.gz": gzip.compress(json.dumps(projects, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)}
    index = {}
    for name, body in files.items():
        (folder / name).write_bytes(body)
        index[name] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    (folder / "index.json").write_text(json.dumps({"fetchedAt": now_iso(), "complete": complete, "stamps": stamps, "items": index}, ensure_ascii=False, indent=1))
    return folder


def load(folder: Path, partial_ok: bool = False) -> tuple[dict, dict, list[list], dict, str]:
    idx = json.loads((folder / "index.json").read_text())
    if not idx.get("complete", True) and not partial_ok:
        raise RuntimeError(f"{folder.name} : instantané incomplet (une exécution s'est arrêtée) ; relancez avec --reuse")
    return (json.loads((folder / "openalex.json").read_bytes()), json.loads((folder / "wikidata.json").read_bytes()),
            json.loads(gzip.decompress((folder / "cordis.json.gz").read_bytes())), idx["stamps"], idx["fetchedAt"])


def newest(root: Path | None = None) -> Path:
    base = root or SNAP
    found = sorted((p for p in base.iterdir() if (p / "index.json").exists()), reverse=True) if base.exists() else []
    if not found:
        raise FileNotFoundError("aucun instantané : lancez `sillage arbre` sans --offline")
    return found[0]


def fetch_cordis(c: httpx.Client) -> tuple[list[list], str | None]:
    with tempfile.TemporaryDirectory(prefix="sillage-arbre-") as tmp:
        dest = Path(tmp) / "he.zip"
        download(CORDIS_URL, dest)
        rows = read_cordis(dest)
    stamp = None
    modified = c.head(CORDIS_URL).headers.get("last-modified")
    if modified:
        import email.utils

        stamp = email.utils.parsedate_to_datetime(modified).date().isoformat()
    return rows, stamp


# ─── Run ───────────────────────────────────────────────────────────────────────

def run(dest: Path | None = None, offline: bool = False, reuse: bool = False, today: dt.date | None = None) -> list[Result]:
    """Ask the sources (or read the newest snapshot), derive, check, and write only if every check passes."""
    import os

    today = today or dt.date.today()
    try:
        if offline:
            a, w, projects, stamps, fetched = load(newest())
            oa, wd = OpenAlex(a), Wikidata(w)
            body = derive(oa, wd, projects, stamps, today, generated_at=fetched)
        else:
            warm = load(newest(), partial_ok=True) if reuse and SNAP.exists() and any(SNAP.iterdir()) else None
            with httpx.Client(timeout=httpx.Timeout(120.0, connect=30.0), headers={"User-Agent": AGENT}, follow_redirects=True) as c:
                oa = OpenAlex(warm[0] if warm else None, c, os.environ.get("OPENALEX_API_KEY"))
                wd = Wikidata(warm[1] if warm else None, c)
                if warm:
                    projects, cordis_day = warm[2], warm[3].get("arbre-cordis")
                else:
                    print("  cordis ...", flush=True)
                    projects, cordis_day = fetch_cordis(c)
                stamps = {"arbre-openalex": today.isoformat(), "arbre-wikidata": today.isoformat(), "arbre-cordis": cordis_day}

                def keep():
                    save(oa, wd, projects, stamps, today.isoformat(), complete=False)
                    print(f"  … {oa.fresh} appels OpenAlex ({oa.cost:.4f} $), {wd.fresh} fiches Wikidata", flush=True)

                oa.autosave = wd.autosave = keep
                try:
                    body = derive(oa, wd, projects, stamps, today)
                except BaseException:
                    save(oa, wd, projects, stamps, today.isoformat(), complete=False)  # what was asked is kept: --reuse goes on from there
                    raise
            folder = save(oa, wd, projects, stamps, today.isoformat())
            print(f"  openalex : {oa.fresh} appels, {oa.cost:.4f} $ ; wikidata : {wd.fresh} fiches ; instantané {folder}", flush=True)
    except (OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError, zipfile.BadZipFile) as exc:
        return [("arbre:lecture", False, f"{type(exc).__name__} : {str(exc)[:300]}")]
    results = verify(body, today)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return results
