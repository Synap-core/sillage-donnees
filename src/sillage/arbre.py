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
import statistics
import tempfile
import time
import traceback
import unicodedata
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
import yaml
from pydantic import ValidationError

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
MIN_WORK = 100  # studies of the theme that carry the word, in the window (counted topic by topic: a floor)
MAX_SPREAD = 8.0  # effective number of topics (exp of the entropy) above which a word is general...
SPREAD_SHARE = 0.15  # ... or this share of the theme's topics when it has many: rice is studied in 20 of the 164 topics of agriculture
MAX_DEPTH = 3  # steps up the Wikidata classes (a process is accepted at one step only: deeper, Wikidata calls data processing a manufacturing process)
SUB_OVERLAP = 0.5  # a point that is a direct subclass of another, with this share of its studies in common, is only another name
LINK_LIFT = 4.0  # joint studies / expected joint studies
LINK_MIN = 10  # at least this many studies together
LINKS_PER_POINT = 6  # the strongest links shown for each point
MIN_MOMENTUM_BASE = 15  # fewer studies in the comparison years: no momentum, never a ratio of small numbers
MIN_STAGE_PROJECTS = 5  # fewer projects: the stage is null, never guessed
AGE_SHARE = 0.10  # the age of a point: the first year it reaches this share of its present yearly volume in the theme
MAX_POINTS = 90
REPORT = False  # `--mesure-regles`: the log says what each candidate rule would let in and out; the page is not changed
SERIES_FROM = 2010  # the yearly counts of a point start here, for the small curve of its card
EXPLAIN_MAX = 200
EXPLAIN_MIN_WORDS = 5  # a Wikidata description shorter than this says too little
PER_FAMILY = 8  # points of each family; with the families of the theme, never more than MAX_POINTS
TOP_STUDIED = 4  # ... of which the most studied; the other places go to those that move most, so that hemp is not hidden by plywood
REFERENCE_MIN = 10  # things with a momentum needed to say how the ordinary thing of the domain moves
FAMILY_DEPTH = 4  # steps up the Wikidata classes to find the family
MIN_POINTS = 30
BATCH = 10
CALL_USD = 0.0001  # what OpenAlex bills a count, a group or a keyword call
BUDGET_USD = 0.08  # OpenAlex without a key shares a free budget of about 0.10 dollar a day: stop far before
BUDGET_KEY_USD = 0.40  # with a free key the day is 1 dollar: one run never takes it all
WORLD_SHARE = 0.20  # under this share of its studies in the domain, a thing is studied mostly elsewhere
ALONE_LINKS = 2  # ... and with fewer links than this to the other points, it leaves the domain
MAX_OR = 100  # OpenAlex refuses (400) a filter with more values than this
WIKIPEDIA_LICENCE = "CC BY-SA 4.0"

RULES = [
    ("assez-etudie", f"Au moins {MIN_WORK} études du thème portent le mot sur les trois dernières années pleines (le nombre d'études DANS le thème, pas la part du mot qui est dans le thème : un mot courant est étudié ailleurs aussi)."),
    ("pas-general", f"Le mot n'est pas dispersé sur beaucoup de sujets sans rapport (au plus {MAX_SPREAD:g} sujets « équivalents », ou {int(SPREAD_SHARE * 100)} % des sujets d'un grand domaine)."),
    ("est-une-chose", "Wikidata range le mot parmi les classes relues du domaine (une matière, un procédé, une machine, une technique...), "
                      f"à {MAX_DEPTH} niveaux au plus, et parmi aucune des classes écartées (une maladie, une pollution...)."),
    ("article-francais", "La fiche Wikidata du mot a un article dans Wikipédia en français : cela dit que la chose est connue et donne son nom et son explication. "
                         "Quand OpenAlex ne donne pas de fiche, on prend celle de l'article anglais du même titre, si elle porte aussi ce nom (jamais une page d'homonymes). "
                         "Un mot sans fiche, ou sans article français, est écarté."),
    ("famille", "Le mot entre dans une des grandes familles relues du domaine : la classe Wikidata la plus proche décide. Sinon il est écarté."),
    ("doublons", "Les doublons sont fusionnés : même fiche Wikidata, même nom au pluriel ou avec un tiret près, ou une sous-classe directe de l'autre "
                 f"avec plus de {int(SUB_OVERLAP * 100)} % d'études communes (quand les deux ont été comptés). L'autre nom devient « aussi appelé »."),
    ("plafond", f"Chaque famille garde {PER_FAMILY} points au plus : les {TOP_STUDIED} plus étudiés, puis ceux dont la part grandit le plus, pour que toutes restent visibles et que le thème ne dépasse pas {MAX_POINTS} points."),
    ("etudie-ailleurs", f"Une chose sort du domaine si moins de {int(WORLD_SHARE * 100)} % de ses études mondiales y sont ET si elle a moins de {ALONE_LINKS} liens "
                        "avec les autres points : elle est étudiée surtout ailleurs, et presque sans rapport avec le reste."),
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
    families: tuple[tuple[str, str, tuple[str, ...]], ...] = ()  # (id, French name, Wikidata classes), nearest class first
    neighbours: tuple[tuple[int, str], ...] = ()  # neighbouring sub-fields: only for the candidate-rule report, never for the page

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
                         tuple(x["id"] for x in t.get("classes_exclues", [])),
                         tuple((f["id"], f["nom"], tuple(f["classes"])) for f in t.get("familles", [])), pairs("sous_domaines_voisins")))
    return out


def windows(today: dt.date) -> tuple[tuple[int, int], tuple[int, int]]:
    last = today.year - 1
    now = (last - WINDOW + 1, last)
    return now, (now[0] - GAP, now[1] - GAP)


# ─── The two APIs, recorded: a live run records, a replay reads ────────────────

class Budget(RuntimeError):
    pass


BATCH_FILTER = re.compile(r"^(?P<tf>primary_topic\.(?:subfield\.)?id:[^,]*),keywords\.id:(?P<ids>[^,]*),publication_year:(?P<years>[\d-]+)(?:,(?P<extra>.*))?$")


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
        cap = BUDGET_KEY_USD if self.key else BUDGET_USD
        if self.cost > cap:
            raise Budget(f"OpenAlex : budget de {cap} $ dépassé ({self.cost:.4f} $), arrêt")
        # The key travels in a header, never in the address: an address ends up in error messages, and this repository's logs are public.
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        for n in range(5):
            r = self.client.get(f"{OPENALEX}/{path}", params=params, headers=headers)
            wait = r.headers.get("retry-after", "") if r.status_code == 429 else ""
            if wait.isdigit() and int(wait) > 900:  # the day's allowance is spent (it refills once a day): waiting two minutes changes nothing
                raise Budget(f"OpenAlex : budget du jour épuisé, de nouveau disponible dans {int(wait) / 3600:.1f} h")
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
                cl = (e.get("claims") or {})
                ids_of = lambda p: [c["mainsnak"]["datavalue"]["value"]["id"] for c in cl.get(p, [])  # noqa: E731
                                    if c.get("mainsnak", {}).get("datavalue")]
                lab = (e.get("labels") or {})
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


    # Cards: what the French Wikipedia and Wikimedia Commons say of an item (free, kept in the snapshot like the rest).

    def _json(self, url: str, params: dict) -> dict:
        if self.client is None:
            raise KeyError(f"réponse absente de l'instantané : {url[:60]} {str(params)[:80]}")
        for n in range(6):
            r = self.client.get(url, params=params)
            if r.status_code in (429, 500, 502, 503, 504) and n < 5:
                time.sleep(_retry_after(r, n))
                continue
            r.raise_for_status()
            break
        time.sleep(self.pause)
        self._fresh()
        return r.json()

    def cards(self, qids) -> None:
        """For each item: the title of its French article, its French description, the file of its image (P18)."""
        todo = sorted({q for q in qids if q and f"card:{q}" not in self.calls})
        for i in range(0, len(todo), 50):
            chunk = todo[i : i + 50]
            ents = self._json(WIKIDATA, {"action": "wbgetentities", "ids": "|".join(chunk), "props": "sitelinks|descriptions|claims",
                                         "languages": "fr", "sitefilter": "frwiki", "format": "json"}).get("entities", {})
            for q in chunk:
                e = ents.get(q, {})
                title = (e.get("sitelinks") or {}).get("frwiki", {}).get("title")
                image = next((c["mainsnak"]["datavalue"]["value"] for c in (e.get("claims") or {}).get("P18", [])
                              if c.get("mainsnak", {}).get("datavalue") and c.get("rank") != "deprecated"), None)
                self.calls[f"card:{q}"] = {"titre": title, "description": (e.get("descriptions") or {}).get("fr", {}).get("value"), "image": image}

    def by_title(self, names) -> None:
        """For words OpenAlex gives no item: the item of the English article with exactly that title (redirects followed), kept only when the
        item itself carries the word as its label or an alias. A page of homonyms gives nothing: `lime` stays unknown, `hydrated lime` is found."""
        todo = sorted({n for n in names if n and f"en:{n}" not in self.calls})
        if self.client is None:
            return  # an older snapshot: the word stays without an item, as before
        for i in range(0, len(todo), 50):
            chunk = todo[i : i + 50]
            d = self._json("https://en.wikipedia.org/w/api.php", {"action": "query", "prop": "pageprops", "ppprop": "wikibase_item|disambiguation", "redirects": 1,
                                                                  "titles": "|".join(n[:1].upper() + n[1:] for n in chunk), "format": "json"}).get("query", {})
            step = {x["from"]: x["to"] for x in d.get("normalized", [])} | {x["from"]: x["to"] for x in d.get("redirects", [])}
            page = {p.get("title"): (p.get("pageprops") or {}) for p in d.get("pages", {}).values()}
            hit = {}
            for n in chunk:
                t = n[:1].upper() + n[1:]
                for _ in range(3):
                    t = step.get(t, t)
                props = page.get(t, {})
                if props.get("wikibase_item") and "disambiguation" not in props:
                    hit[n] = props["wikibase_item"]
            ents = self._json(WIKIDATA, {"action": "wbgetentities", "ids": "|".join(sorted(set(hit.values()))), "props": "labels|aliases",
                                         "languages": "en", "format": "json"}).get("entities", {}) if hit else {}
            for n in chunk:
                e = ents.get(hit.get(n), {})
                said = [(e.get("labels") or {}).get("en", {}).get("value", "")] + [a["value"] for a in (e.get("aliases") or {}).get("en", [])]
                self.calls[f"en:{n}"] = hit[n] if n in hit and squash(n) in {squash(x) for x in said if x} else None

    def extracts(self, titles) -> None:
        """The first sentences of each French article (CC BY-SA 4.0): Wikipedia cuts after `subsp.`, inside a parenthesis, so three are asked and
        `first_sentence` keeps the first real one."""
        todo = sorted({t for t in titles if t and f"wp:{t}" not in self.calls})
        for i in range(0, len(todo), 20):
            chunk = todo[i : i + 20]
            d = self._json("https://fr.wikipedia.org/w/api.php", {"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1, "exsentences": 3,
                                                                  "exlimit": 20, "redirects": 1, "titles": "|".join(chunk), "format": "json"}).get("query", {})
            back = {x["to"]: x["from"] for x in d.get("redirects", [])} | {x["to"]: x["from"] for x in d.get("normalized", [])}
            found = {}
            for page in d.get("pages", {}).values():
                t = page.get("title", "")
                found[back.get(back.get(t, t), back.get(t, t))] = (page.get("extract") or "").strip() or None
            for t in chunk:
                self.calls[f"wp:{t}"] = found.get(t)

    def images(self, files) -> None:
        """Author and licence of each Commons file."""
        todo = sorted({f for f in files if f and f"cm:{f}" not in self.calls})
        for i in range(0, len(todo), 40):
            chunk = todo[i : i + 40]
            d = self._json("https://commons.wikimedia.org/w/api.php", {"action": "query", "prop": "imageinfo", "iiprop": "extmetadata|url",
                                                                       "iiextmetadatafilter": "Artist|LicenseShortName", "titles": "|".join(f"File:{f}" for f in chunk),
                                                                       "format": "json"}).get("query", {})
            back = {x["to"]: x["from"] for x in d.get("normalized", [])}
            found = {}
            for page in d.get("pages", {}).values():
                info = (page.get("imageinfo") or [{}])[0]
                meta = info.get("extmetadata") or {}  # MediaWiki writes an empty map as []
                found[back.get(page.get("title", ""), page.get("title", ""))] = {
                    "auteur": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))).strip() or None,
                    "licence": meta.get("LicenseShortName", {}).get("value") or None, "page": info.get("descriptionurl")}
            for f in chunk:
                self.calls[f"cm:{f}"] = found.get(f"File:{f}") or found.get(f"File:{f.replace('_', ' ')}")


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


def max_spread(n_topics: int) -> float:
    return max(MAX_SPREAD, SPREAD_SHARE * n_topics)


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


def theme_filter(theme: Theme, topics: dict[str, str]) -> str:
    """The studies of the domain, as one OpenAlex filter: its whole sub-fields when nothing is added or removed (three domains have more
    topics than a filter may name), else its topics one by one."""
    if theme.subfields and not theme.topics and not theme.dropped:
        return "primary_topic.subfield.id:" + "|".join(str(i) for i, _ in sorted(theme.subfields))
    if len(topics) > MAX_OR:
        raise ValueError(f"{theme.slug} : {len(topics)} sujets nommés un par un, OpenAlex en accepte {MAX_OR}")
    return "primary_topic.id:" + "|".join(sorted(topics))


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


def wiki_url(title: str) -> str:
    return "https://fr.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="_(),'!:")


ABBREVIATIONS = re.compile(r"(?:\b(?:subsp|ssp|var|spp?|cv|env|ex|cf|etc|al|St|Ste|fl|syn|c\.-à-d|p|vol|no)|\b[A-Z])\.$")


def first_sentence(text: str | None) -> str | None:
    """The first sentence, once the parentheses are gone: a full stop after an abbreviation or an initial does not end it.
    A text left with an open parenthesis was cut in the middle: what follows it is dropped, and a stump says nothing."""
    if not text:
        return None
    for _ in range(4):
        text = re.sub(r"\s+\([^()]*\)", "", text)
    for m in re.finditer(r"\.(?=\s+[A-ZÀ-Þ«]|\s*$)", text):
        if not ABBREVIATIONS.search(text[: m.end()]) and text[: m.end()].count("(") == text[: m.end()].count(")"):
            return text[: m.end()]
    if text.count("(") > text.count(")"):
        text = text[: text.rindex("(")].strip()
        return text if len(text.split()) >= 6 else None
    return text


def short_text(text: str | None, limit: int = EXPLAIN_MAX) -> str | None:
    """An explanation in plain text: no parenthesis (pronunciations, dates), one line, at most `limit` characters, cut at a word."""
    if not text:
        return None
    formula = re.compile(r"[A-Z][a-z]?\d|^[-–—]|\d{2,}")
    for _ in range(4):  # a parenthesis glued to a word is part of its name (`poly(alcool vinylique)`): kept without brackets, unless it is a formula
        text = re.sub(r"(?<=\w)\(([^()]*)\)", lambda m: "" if formula.search(m.group(1)) else " " + m.group(1), text)
    for _ in range(4):  # a parenthesis after a space is an aside; a formula's subscript glued after it (`(C3H6)n`) goes with it
        text = re.sub(r"\s*\([^()]*\)[a-z]{0,2}(?![\wéèêàâîôûç])", "", text)
    text = re.sub(r"\s*\[[^\]]*\]", "", text)
    text = re.sub(r"\s*[—–]\s*\w{0,2}\s*[—–]", "", text)  # `poly —n —`: a formula with its brackets lost
    text = re.sub(r"\s+", " ", text).strip().replace(" ,", ",").replace(" .", ".")
    if not text:
        return None
    if len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:")
        text = cut + "…"
    return text


def clean_title(title: str) -> str:
    """The title of a French article without its disambiguation: `Pisé (construction)` -> `Pisé`."""
    return re.sub(r"\s+\([^)]*\)\s*$", "", title).strip()


def pick_things(words: dict[str, Word], theme: Theme, oa: OpenAlex, wd: Wikidata, funnel: dict, min_work: int = MIN_WORK) -> list[Word]:
    """Rules 1 to 4: from the candidate words to the things that have a French article."""
    classes, banned = dict(theme.classes), set(theme.banned)
    first = []
    widest = max_spread(len({t for w in words.values() for t in w.topics}))
    for w in sorted(words.values(), key=lambda x: x.id):
        if w.work < min_work:
            funnel["assez-etudie"].append(w.name)
        elif spread(w.topics) > widest:
            funnel["pas-general"].append(w.name)
        else:
            first.append(w)
    read_keywords({w.id: w for w in first}, oa)
    wd.by_title({w.name for w in first if not w.qid})
    for w in first:
        w.qid = w.qid or wd.calls.get(f"en:{w.name}")
    with_item = [w for w in first if w.qid]
    funnel["article-francais"] += [w.name for w in first if not w.qid]  # no Wikidata item: nothing to say it is known
    wd.climb({w.qid for w in with_item}, MAX_DEPTH)
    things = []
    for w in with_item:
        above = wd.up(w.qid, MAX_DEPTH)
        if any(above.get(c, 99) <= steps for c, steps in classes.items()) and not above.keys() & banned:
            things.append(w)
        else:
            funnel["est-une-chose"].append(w.name)
    wd.cards({w.qid for w in things})
    known = []
    for w in things:
        if wd.calls[f"card:{w.qid}"]["titre"]:
            known.append(w)
        else:
            funnel["article-francais"].append(w.name)
    return known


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


def merge_sub(groups: list[list[Word]], wd: Wikidata, co: dict[str, dict[str, int]], counts: dict[str, int]) -> list[list[Word]]:
    """A point that is a direct subclass of another and shares most of its studies with it is another name of it.
    Only when both were counted: a pair that cannot be judged stays two points."""
    parent = list(range(len(groups)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in combinations(range(len(groups)), 2):
        a, b = groups[i][0], groups[j][0]
        direct = b.qid in wd.calls.get(a.qid, {}).get("up", []) or a.qid in wd.calls.get(b.qid, {}).get("up", [])
        if not direct or a.id not in counts or b.id not in counts:
            continue
        both = max(co.get(a.id, {}).get(b.id, 0), co.get(b.id, {}).get(a.id, 0))
        if both / min(counts[a.id], counts[b.id]) > SUB_OVERLAP:
            parent[find(j)] = find(i)
    out: dict[int, list[list[Word]]] = defaultdict(list)
    for i, g in enumerate(groups):
        out[find(i)].append(g)
    return [[w for g in sorted(gs, key=lambda g: (-g[0].work, g[0].id)) for w in g] for gs in out.values()]


def family_of(qid: str, theme: Theme, wd: Wikidata) -> tuple[str, str] | None:
    """The family of a point: the nearest of the reviewed classes of the theme in its Wikidata ancestry (ties: the list's order)."""
    above = wd.up(qid, FAMILY_DEPTH)
    best: tuple[int, int, str, str] | None = None
    for rank, (fid, name, classes) in enumerate(theme.families):
        steps = min((above[c] for c in classes if c in above), default=None)
        if steps is not None and (best is None or (steps, rank) < best[:2]):
            best = (steps, rank, fid, name)
    return (best[2], best[3]) if best else None


def age_of(by_year: dict[int, int], last_full: int, work: int | None) -> int | None:
    """The first year the point reaches AGE_SHARE of its present yearly volume in the theme (the mean of the last three full years)."""
    recent = [by_year.get(y, 0) for y in range(last_full - WINDOW + 1, last_full + 1)]
    volume = sum(recent) / WINDOW
    if volume <= 0:
        return None
    return next((y for y in sorted(by_year) if y <= last_full and by_year[y] >= AGE_SHARE * volume), None)


def world_counts(ids: list[str], oa: OpenAlex, now: tuple[int, int]) -> dict[str, int]:
    """Studies in the world over the window, every domain together. Each answer also lists the words studied alongside: only the words asked count.
    A word missing from its answer, or never asked (offline), is simply not known."""
    ids = sorted(ids)
    out: dict[str, int] = {}
    for i in range(0, len(ids), BATCH):
        chunk = ids[i : i + BATCH]
        try:
            res = oa.groups(f"keywords.id:{'|'.join(chunk)},publication_year:{now[0]}-{now[1]}")
        except KeyError:
            continue
        out |= {k: v[1] for k, v in res.items() if k in chunk}
    return out


def report_rules(theme: Theme, words: dict[str, Word], points: list[dict], leads: dict[str, Word], oa: OpenAlex, wd: Wikidata,
                 topics: dict[str, str], now: tuple[int, int]) -> None:
    """Candidate rules, measured and only logged (`--mesure-regles`): what each would let in and out of THIS domain, with names.
    A: a thing with 30 to 99 studies in the domain enters when it has at least MIN_WORK in the domain widened to its neighbouring sub-fields.
    B: a point leaves when its studies in the domain are under a share of all its studies in the world over the same years."""
    span = f"{now[0]}-{now[1]}"
    print(f"REGLE-CANDIDATE [{theme.slug}] mesure sur les années {span} ; la page n'est pas changée", flush=True)
    near = {k: w for k, w in words.items() if 30 <= w.work < MIN_WORK and spread(w.topics) <= max_spread(len(topics))}
    if theme.neighbours and near:
        wide = dict(topics)
        for sid, _ in theme.neighbours:
            for t in oa.ask("topics", filter=f"subfield.id:{sid}", per_page=200, select="id,display_name")["results"]:
                wide[t["id"].rsplit("/", 1)[-1]] = t["display_name"]
        ok = pick_things(near, theme, oa, wd, defaultdict(list), min_work=30)
        ok = [w for w in ok if family_of(w.qid, theme, wd)]
        got: dict[str, int] = {}
        for i in range(0, len(ok), BATCH):
            chunk = ok[i : i + BATCH]
            for j in range(0, len(wide), MAX_OR):  # a study has one primary topic: the parts add up
                part = "|".join(sorted(wide)[j : j + MAX_OR])
                for k, v in oa.groups(f"primary_topic.id:{part},keywords.id:{'|'.join(w.id for w in chunk)},publication_year:{span}").items():
                    if k in {w.id for w in chunk}:  # the answer also lists the words studied alongside
                        got[k] = got.get(k, 0) + v[1]
        enter = sorted(((got.get(w.id, 0), w.name) for w in ok if got.get(w.id, 0) >= MIN_WORK), reverse=True)
        print(f"REGLE-CANDIDATE A voisins ({', '.join(n for _, n in theme.neighbours)}) : {len(ok)} choses connues entre 30 et {MIN_WORK - 1} études, "
              f"{len(enter)} entreraient avec {MIN_WORK} études ou plus dans le domaine élargi : " + "; ".join(f"{n} ({c})" for c, n in enter), flush=True)
        print("REGLE-CANDIDATE A écartées restantes : " + "; ".join(w.name for w in ok if got.get(w.id, 0) < MIN_WORK), flush=True)
    else:
        print("REGLE-CANDIDATE A voisins : pas de `sous_domaines_voisins` dans le fichier relu ou aucun mot proche du seuil", flush=True)
    total = world_counts(list(leads), oa, now)
    shares = sorted(((p["travail"] / total[p["id"]], p["nom"], p["travail"], total[p["id"]]) for p in points if p["travail"] and total.get(p["id"])))
    print("REGLE-CANDIDATE B part du domaine (études du domaine / études dans le monde, mêmes années), du plus bas au plus haut : "
          + "; ".join(f"{n} {sh:.0%} ({a}/{b})" for sh, n, a, b in shares), flush=True)
    for cut in (0.05, 0.10, 0.20):
        out = [n for sh, n, _, _ in shares if sh < cut]
        print(f"REGLE-CANDIDATE B seuil {cut:.0%} : sortiraient {len(out)} sur {len(shares)} : " + "; ".join(out), flush=True)


def build_theme(theme: Theme, oa: OpenAlex, wd: Wikidata, projects: list[list], today: dt.date) -> dict:
    now, before = windows(today)
    funnel: dict[str, list[str]] = defaultdict(list)
    topics = theme_topics(theme, oa)
    words = candidate_words(topics, oa, now)
    n_words = len(words)
    things = pick_things(words, theme, oa, wd, funnel)
    wd.climb({w.qid for w in things}, FAMILY_DEPTH)
    family: dict[str, str] = {}
    kept = []
    for w in things:
        f = family_of(w.qid, theme, wd)
        if f:
            family[w.id] = f[0]
            kept.append(w)
        else:
            funnel["famille"].append(w.name)
    things = kept
    n_things = len(things)
    tf = theme_filter(theme, topics)
    yr = lambda y: f"publication_year:{y[0]}-{y[1]}"  # noqa: E731
    theme_now, theme_before = oa.count(f"{tf},{yr(now)}"), oa.count(f"{tf},{yr(before)}")
    theme_fr = oa.count(f"{tf},{yr(now)},authorships.countries:FR")
    theme_top = oa.count(f"{tf},{yr(now)},citation_normalized_percentile.is_in_top_10_percent:true")

    # Duplicates, part one: same item or same name. Part two needs the counts, asked or already kept.
    groups = merge_same(things, wd)
    live = oa.client is not None  # offline, what the snapshot does not hold stays null and says it must be measured

    def cooc(i: str) -> dict | None:
        params = {"filter": f"{tf},keywords.id:{i},{yr(now)}", "group_by": "keywords.id", "per_page": 200}
        key = oa._key("works", params)
        if key not in oa.calls and not live:
            return None
        return oa.ask("works", **params)

    co: dict[str, dict[str, int]] = {}
    counts: dict[str, int] = {}
    for g in groups:
        c = cooc(g[0].id)
        if c:
            counts[g[0].id] = c["count"]
            co[g[0].id] = {k: n for k, _, n in c["groups"] if k != g[0].id}
    groups = merge_sub(groups, wd, co, counts)
    groups.sort(key=lambda g: (-g[0].work, g[0].id))
    # Measures: the snapshot's, else asked when the run may ask, else null with `aMesurer`.
    def many(extra: str, years: tuple[int, int], ids: list[str]) -> dict[str, int | None]:
        tail = f",{extra}" if extra else ""
        span = f"{years[0]}-{years[1]}"
        need = [k for k in ids if word_key(tf, span, extra, k) not in oa.calls]
        if live:
            for i in range(0, len(need), BATCH):
                chunk = need[i : i + BATCH]
                got = oa.groups(f"{tf},keywords.id:{'|'.join(chunk)},publication_year:{span}{tail}")
                for k in chunk:
                    oa.calls[word_key(tf, span, extra, k)] = got[k][1] if k in got else oa.count(f"{tf},keywords.id:{k},publication_year:{span}{tail}")
        return {k: oa.calls.get(word_key(tf, span, extra, k)) for k in ids}

    # Momentum: how the share of a thing moved, against how the ordinary thing of the domain moved (the median of all of them, `repere`).
    # Without it, a domain whose newest studies carry fewer keywords (agriculture: 0.6) would say that everything slows down.
    every = sorted(g[0].id for g in groups)
    c_now, c_before = many("", now, every), many("", before, every)
    raw = {i: (c_now[i] / theme_now) / (c_before[i] / theme_before) for i in every
           if c_now[i] is not None and c_before[i] is not None and c_before[i] >= MIN_MOMENTUM_BASE and theme_before}
    reference = round(statistics.median(raw.values()), 3) if len(raw) >= REFERENCE_MIN else 1.0
    momentum_of = {i: round(r / reference, 2) for i, r in raw.items()} if reference else {}

    by_family: dict[str, list[list[Word]]] = defaultdict(list)
    for g in groups:  # already the most studied first
        by_family[family[g[0].id]].append(g)
    chosen: set[str] = set()
    for members in by_family.values():
        rest = sorted(members[TOP_STUDIED:], key=lambda g: (-momentum_of.get(g[0].id, 0), -g[0].work, g[0].id))
        chosen |= {g[0].id for g in (members[:TOP_STUDIED] + rest)[:PER_FAMILY]}
    kept_groups = [g for g in groups if g[0].id in chosen][:MAX_POINTS]
    kept_ids = {g[0].id for g in kept_groups}
    funnel["plafond"] = [g[0].name for g in groups if g[0].id not in kept_ids]
    groups = kept_groups
    funnel["doublons"] = [x.name for g in groups for x in g[1:]]
    ids = sorted(kept_ids)

    c_fr, c_top = many("authorships.countries:FR", now, ids), many("citation_normalized_percentile.is_in_top_10_percent:true", now, ids)
    years_of: dict[str, dict[int, int] | None] = {}
    for i in ids:
        params = {"filter": f"{tf},keywords.id:{i}", "group_by": "publication_year", "per_page": 200}
        got = oa.calls.get(oa._key("works", params)) or (oa.ask("works", **params) if live else None)
        years_of[i] = {int(k): n for k, _, n in got["groups"]} if got else None

    # Cards: names, explanations, images.
    leads = {g[0].id: g for g in groups}
    cards = {i: wd.calls[f"card:{g[0].qid}"] for i, g in leads.items()}
    described = {i: c["description"] for i, c in cards.items() if c["description"] and len(c["description"].split()) >= EXPLAIN_MIN_WORDS}
    wd.extracts({c["titre"] for i, c in cards.items() if i not in described})
    wd.images({c["image"] for c in cards.values()})

    points = []
    for g in groups:
        lead = g[0]
        card = cards[lead.id]
        title = clean_title(card["titre"])
        names = [x.name for x in g]
        stage = cordis_for(names, projects)
        n_now, n_before = c_now[lead.id], c_before[lead.id]
        portee = round(c_top[lead.id] / n_now, 3) if c_top[lead.id] is not None and n_now else None
        age = age_of(years_of[lead.id], now[1], n_now) if years_of[lead.id] else None
        missing = [m_ for m_, v in (("travail", n_now), ("avant", n_before), ("france", c_fr[lead.id]), ("portee", portee), ("age", age), ("annees", years_of[lead.id])) if v is None]
        momentum = momentum_of.get(lead.id)
        text = short_text(first_sentence(wd.calls.get(f"wp:{card['titre']}")))
        if lead.id in described:
            expl = {"texte": short_text(described[lead.id]), "source": "Wikidata", "url": f"https://www.wikidata.org/wiki/{lead.qid}", "licence": "CC0"}
        else:
            expl = {"texte": text, "source": "Wikipédia", "url": wiki_url(card["titre"]), "licence": WIKIPEDIA_LICENCE} if text else None
        img = wd.calls.get(f"cm:{card['image']}") if card["image"] else None
        fam_id = family[lead.id]
        dom_topic = max((t for x in g for t in x.topics), key=lambda t: sum(x.topics.get(t, 0) for x in g))
        points.append({
            "id": lead.id, "nom": title, "nomVerifie": True, "nomAnglais": lead.name,
            "aussiAppele": [x.name for x in g[1:]], "wikidata": lead.qid,
            "wikipedia": {"titre": card["titre"], "url": wiki_url(card["titre"]), "licence": WIKIPEDIA_LICENCE},
            "explication": expl,
            "image": {"fichier": card["image"], "auteur": img["auteur"] if img else None, "licence": img["licence"] if img else None,
                      "page": img["page"] if img else "https://commons.wikimedia.org/wiki/File:" + quote(card["image"].replace(" ", "_"), safe="_(),'!:")} if card["image"] else None,
            "famille": fam_id, "sujet": dom_topic,
            "travailPlancher": lead.work, "travail": n_now, "avant": n_before, "elan": momentum,
            "portee": portee,
            "france": {"etudes": c_fr[lead.id], "part": round(c_fr[lead.id] / n_now, 3) if c_fr[lead.id] is not None and n_now else None},
            "age": age,
            "annees": {"de": SERIES_FROM, "valeurs": [years_of[lead.id].get(y, 0) for y in range(SERIES_FROM, now[1] + 1)]} if years_of[lead.id] else None,
            "domaines": [theme.slug],
            "argent": {"euros": stage["euros"], "projets": stage["projets"]},
            "stade": {"valeur": stage["stade"], "idee": stage["idee"], "essai": stage["essai"], "terrain": stage["terrain"],
                      "projets": stage["idee"] + stage["essai"] + stage["terrain"], "ecartes": stage["csa"]},
            "aMesurer": bool(missing), "mesuresManquantes": missing,
        })
    by_id = {p["id"]: p for p in points}

    world = world_counts(list(by_id), oa, now)

    # Links: the points that were counted together with their neighbours (ratio to the expected number).
    links = []
    for a, b in combinations(sorted(by_id), 2):
        if a not in counts or b not in counts:
            continue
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
    # Studied mostly elsewhere AND tied to almost nothing here: out. A material everybody studies (clay, hemp) has links and stays.
    away = {i for i, p in by_id.items() if world.get(i) and p["travail"] and p["travail"] / world[i] < WORLD_SHARE and len(degree[i]) < ALONE_LINKS}
    funnel["etudie-ailleurs"] = [g[0].name for g in groups if g[0].id in away]
    points = [p for p in points if p["id"] not in away]
    by_id = {p["id"]: p for p in points}
    links = [lk for lk in links if lk["a"] in by_id and lk["b"] in by_id]
    keep = {id(lk) for p in by_id for lk in degree[p][:LINKS_PER_POINT]}
    shown = [lk for lk in links if id(lk) in keep]

    # Families: from Wikidata classes, in French, the same for every run.
    names = {fid: name for fid, name, _ in theme.families}
    order = [fid for fid, _, _ in theme.families]
    families = []
    for fid in order:
        members = sorted((p["id"] for p in points if p["famille"] == fid), key=lambda i: (-by_id[i]["travailPlancher"], i))
        if members:
            families.append({"id": fid, "nom": names[fid], "tete": members[0], "points": members})
    for p in points:
        p.pop("sujet")
    points.sort(key=lambda p: (-p["travailPlancher"], p["id"]))
    wait = [p for p in points if p["aMesurer"]]
    n_missing = len(wait)
    calls_tomorrow = (math.ceil(sum(1 for p in wait if p["travail"] is None) / BATCH) * 4 + sum(1 for p in wait if p["travail"] is None)
                      + sum(1 for p in wait if "age" in p["mesuresManquantes"]))
    if REPORT and live:
        try:
            report_rules(theme, words, points, {g[0].id: g[0] for g in groups}, oa, wd, topics, now)
        except (Budget, httpx.HTTPError, KeyError) as exc:  # a report for the reader of the log: it never costs the page
            print(f"REGLE-CANDIDATE non mesurée : {type(exc).__name__} : {str(exc)[:200]}", flush=True)
    funnel_out = [{"id": rid, "texte": text, "ecartes": len(funnel.get(rid, [])), "exemples": sorted(funnel.get(rid, []), key=lambda s: (len(s), s))[:6]}
                  for rid, text in RULES]
    return {
        "slug": theme.slug, "titre": theme.title, "question": theme.question, "rempli": True,
        "sousDomaines": [{"id": str(i), "nom": n} for i, n in theme.subfields], "sujets": len(topics),
        "etudes": {"travail": theme_now, "avant": theme_before, "france": theme_fr, "partFrance": round(theme_fr / theme_now, 3), "repere": reference,
                   "top10": round(theme_top / theme_now, 3)},
        "mots": {"candidats": n_words, "choses": n_things, "points": len(points)},
        "regles": funnel_out, "familles": families, "points": points, "liens": shown,
        "prochainAppel": {"points": n_missing, "appels": calls_tomorrow, "coutUsd": round(calls_tomorrow * CALL_USD, 4)} if n_missing else None,
        "absent": None, "calculeLe": today.isoformat(),
    }


def empty_theme(theme: Theme, why: str | None = None) -> dict:
    return {"slug": theme.slug, "titre": theme.title, "question": theme.question, "rempli": False, "sousDomaines": [], "sujets": 0,
            "etudes": None, "mots": {"candidats": 0, "choses": 0, "points": 0}, "regles": [], "familles": [], "points": [], "liens": [],
            "prochainAppel": None, "calculeLe": None,
            "absent": why or ("Ce thème n'est pas encore calculé : un domaine est refait par jour." if theme.filled
                              else "Ce thème n'est pas encore rempli : aucun sous-domaine n'est choisi pour lui.")}


# ─── Page ──────────────────────────────────────────────────────────────────────

def still_valid(previous: dict[str, dict], notes: list[str]) -> dict[str, dict]:
    """The published themes that today's contract still accepts. One written before a change of the contract is dropped (it counts as never
    published, until its turn comes): kept, it would make the whole file refused, and no other domain could be published any more."""
    kept = {}
    for slug, theme in previous.items():
        try:
            m.ArbreTheme.model_validate(theme)
        except ValidationError as exc:
            where = ".".join(str(x) for x in exc.errors()[0]["loc"])
            notes.append(f"{slug} : version publiée écartée, écrite avant un changement du contrat ({where}) ; à recalculer")
            continue
        kept[slug] = theme
    return kept


def derive(oa: OpenAlex, wd: Wikidata, projects: list[list], stamps: dict, today: dt.date | None = None, generated_at: str | None = None,
           themes: list[Theme] | None = None, only: set[str] | None = None, previous: dict | None = None, notes: list[str] | None = None) -> bytes:
    """`only`: the slugs of the themes to compute now (default: every filled one). The others are kept as `previous` published them
    (a dict slug -> theme), or empty. A theme that cannot be finished (budget, source down) keeps its previous version, and `notes` says so:
    the published file is never made poorer by an incomplete run."""
    today = today or dt.date.today()
    themes = themes or load_themes()
    notes = notes if notes is not None else []
    previous = still_valid(previous or {}, notes)
    now, before = windows(today)
    out: list[dict] = []
    failed: list[BaseException] = []
    built_ok = 0
    for t in themes:
        if not t.filled or (only is not None and t.slug not in only):
            kept = previous.get(t.slug)
            out.append(kept if kept and kept.get("slug") == t.slug and "calculeLe" in kept and (t.filled or not kept["rempli"]) else empty_theme(t))
            continue
        try:
            built = build_theme(t, oa, wd, projects, today)
        except Exception as exc:  # whatever the surprise in an answer, one domain never takes the others down, and never the published page
            if not isinstance(exc, (Budget, httpx.HTTPError, KeyError, RuntimeError)):
                traceback.print_exc()  # a defect of ours, not a source that is down: the log shows where
            failed.append(exc)
            if t.slug not in previous:
                notes.append(f"{t.slug} : pas calculé, rien de publié avant ({type(exc).__name__} : {str(exc)[:120]})")
                out.append(empty_theme(t))
                continue
            notes.append(f"{t.slug} : gardé tel que publié ({type(exc).__name__} : {str(exc)[:120]})")
            out.append(previous[t.slug])
            continue
        old = previous.get(t.slug)
        if old and old["rempli"] and len(built["points"]) < 0.7 * len(old["points"]):
            notes.append(f"{t.slug} : gardé tel que publié ({len(built['points'])} points contre {len(old['points'])} : passage appauvri)")
            out.append(old)
            continue
        out.append(built)
        built_ok += 1
    if failed and not built_ok:
        raise failed[0]  # nothing was computed: the run fails, it does not publish an unchanged page as if it had worked
    where: dict[str, list[str]] = defaultdict(list)  # one Wikidata item is one thing, whatever the domain
    for t in out:
        for pt in t["points"]:
            where[pt["wikidata"]].append(t["slug"])
    for t in out:
        for pt in t["points"]:
            pt["domaines"] = [t["slug"]] + sorted(x for x in where[pt["wikidata"]] if x != t["slug"])
    pts = [p for t in out for p in t["points"]]
    src = load_sources()
    sources = [{"id": sid, "label": label, "publisher": src[sid].publisher, "url": url, "licence": src[sid].licence, "date": stamps.get(sid),
                "fetchedAt": (generated_at or now_iso())[:10]}
               for sid, label, url in (("arbre-openalex", "OpenAlex : sujets, mots-clés et comptes d'études", "https://openalex.org/"),
                                       ("arbre-wikidata", "Wikidata : classes, fiches, descriptions françaises", "https://www.wikidata.org/"),
                                       ("arbre-wikipedia", "Wikipédia en français : titres et premières phrases des articles", "https://fr.wikipedia.org/"),
                                       ("arbre-commons", "Wikimedia Commons : une image libre par point (auteur et licence de chaque image)", "https://commons.wikimedia.org/"),
                                       ("arbre-cordis", "CORDIS : projets Horizon Europe", "https://cordis.europa.eu/"))]
    doc = {
        "version": m.ARBRE_VERSION, "generatedAt": generated_at or now_iso(),
        "fenetres": {"travail": {"de": now[0], "a": now[1]}, "avant": {"de": before[0], "a": before[1]}},
        "themes": out, "sources": sources,
        "couverture": {"themes": len(out), "themesRemplis": sum(t["rempli"] for t in out), "points": len(pts),
                       "liens": sum(len(t["liens"]) for t in out), "familles": sum(len(t["familles"]) for t in out),
                       "nomsFrancais": sum(p["nomVerifie"] for p in pts), "aMesurer": sum(p["aMesurer"] for p in pts)},
        "limites": [
            "Un domaine est refait par jour (le budget gratuit d'OpenAlex est par jour) : `calculeLe` dit la date du dernier calcul de chaque domaine ; un domaine qui n'a pas pu être refait garde sa version publiée. Les années comparées sont les trois dernières années complètes à cette date : début janvier, un domaine pas encore refait s'arrête un an plus tôt que les autres.",
            "Un point est un mot-clé que l'on trouve dans des études scientifiques : l'activité de recherche n'est pas l'utilité d'une chose, ni sa réussite.",
            "Les études sont comptées dans la base mondiale OpenAlex, où l'anglais domine : une chose étudiée surtout dans une autre langue est sous-comptée.",
            "Des publications ne disent pas un avancement : un chiffre qui monte dit qu'on en parle plus, pas que la chose marche mieux.",
            "Les mots-clés sont attribués aux études par un algorithme d'OpenAlex, et les classes viennent de Wikidata, que chacun peut modifier : des erreurs restent possibles.",
            "L'argent européen et le stade viennent des projets Horizon Europe dont le titre ou le résumé contient le mot : ce n'est pas l'argent dépensé pour la chose, et un mot très courant en attrape trop.",
            "Le nom d'un point est le titre de son article Wikipédia en français ; son explication est la description française de Wikidata (CC0) ou la première phrase de l'article (CC BY-SA 4.0, adresse donnée). Un mot sans article français n'est pas un point, même s'il est très étudié.",
            "Une mesure vide avec `aMesurer: true` n'a pas encore été comptée (budget d'OpenAlex du jour épuisé) : rien n'est inventé, `prochainAppel` dit ce qu'il faudra demander. Le « travail plancher » est un minimum sûr, compté sujet par sujet.",
            "L'âge d'un point est la première année où il atteint 10 % de son volume annuel actuel dans le thème : il dit depuis quand on en parle, pas depuis quand la chose existe.",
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
    problems: dict[str, list[str]] = {k: [] for k in ("remplissage", "points", "familles", "liens", "mesures", "stade", "regles", "noms", "fiches")}
    texts = [*page.limites]
    for t in page.themes:
        filled = t.rempli
        if filled == bool(t.absent):
            problems["remplissage"].append(t.slug)
        if filled and not t.calculeLe:
            problems["remplissage"].append(f"{t.slug} : date de calcul absente")
        if not filled:
            if t.points or t.familles or t.liens or t.prochainAppel:
                problems["remplissage"].append(f"{t.slug} : points sans thème rempli")
            continue
        n = len(t.points)
        if not MIN_POINTS <= n <= MAX_POINTS or n != t.mots.points:
            problems["points"].append(f"{t.slug} : {n} points")
        ids = [p.id for p in t.points]
        if len(set(ids)) != n:
            problems["points"].append(f"{t.slug} : identifiants en double")
        # a domain kept as published ends at the last full year of ITS day: on 1 January it is not redone yet, and it is still right
        last_year = windows(dt.date.fromisoformat(t.calculeLe) if t.calculeLe else today)[0][1]
        fam = {f.id: f for f in t.familles}
        placed = [i for f in t.familles for i in f.points]
        if sorted(placed) != sorted(ids) or any(p.famille not in fam or p.id not in fam[p.famille].points for p in t.points):
            problems["familles"].append(f"{t.slug} : un point sans famille ou dans deux")
        if any(lk.a not in ids or lk.b not in ids or lk.a >= lk.b or lk.ensemble < LINK_MIN or lk.rapport < LINK_LIFT for lk in t.liens):
            problems["liens"].append(f"{t.slug} : lien hors des points ou sous le seuil")
        for p in t.points:
            asked = {"travail": p.travail, "avant": p.avant, "france": p.france.etudes, "portee": p.portee, "age": p.age, "annees": p.annees}
            gaps = {k for k, v in asked.items() if v is None}
            if set(p.mesuresManquantes) != gaps or p.aMesurer != bool(gaps):
                problems["mesures"].append(f"{p.id} : mesures manquantes {p.mesuresManquantes} contre {sorted(gaps)}")
            if p.travailPlancher < MIN_WORK or (p.travail is not None and p.travail < p.travailPlancher):
                problems["mesures"].append(f"{p.id} plancher={p.travailPlancher} travail={p.travail}")
            if p.elan is not None and (not math.isfinite(p.elan) or p.elan < 0):
                problems["mesures"].append(f"{p.id} élan={p.elan}")
            if p.elan is not None and (p.avant is None or p.avant < MIN_MOMENTUM_BASE):
                problems["mesures"].append(f"{p.id} élan sur une base trop petite")
            if p.travail is not None and p.avant is not None and p.avant >= MIN_MOMENTUM_BASE and p.elan is None:
                problems["mesures"].append(f"{p.id} élan absent alors qu'il se calcule")
            if p.portee is not None and not 0 <= p.portee <= 1 or (p.france.etudes is not None and p.travail is not None and p.france.etudes > p.travail) \
                    or (p.france.part is not None and not 0 <= p.france.part <= 1):
                problems["mesures"].append(f"{p.id} portée/France hors de 0 à 1")
            if p.age is not None and not 1900 <= p.age <= today.year:
                problems["mesures"].append(f"{p.id} âge {p.age}")
            st = p.stade
            if st.projets != st.idee + st.essai + st.terrain or (st.projets < MIN_STAGE_PROJECTS) != (st.valeur is None) \
                    or st.valeur not in (None, "idee", "essai", "terrain"):
                problems["stade"].append(f"{p.id} stade={st.valeur} sur {st.projets} projets")
            if not p.nomVerifie or re.search(r"\s\(", p.nom) or not p.wikipedia.url.startswith("https://fr.wikipedia.org/wiki/") or p.wikipedia.licence != WIKIPEDIA_LICENCE:
                problems["noms"].append(p.id)
            e = p.explication
            if e is not None and (not e.texte or len(e.texte) > EXPLAIN_MAX + 1 or "(" in e.texte or not e.url.startswith("https://") or not e.licence):
                problems["fiches"].append(f"{p.id} explication trop longue, avec parenthèse ou sans source")
            if p.annees is not None and (p.annees.de != SERIES_FROM or len(p.annees.valeurs) != last_year - SERIES_FROM + 1 or min(p.annees.valeurs) < 0):
                problems["fiches"].append(f"{p.id} série par année hors des bornes")
            if p.domaines[:1] != [t.slug] or len(set(p.domaines)) != len(p.domaines):
                problems["fiches"].append(f"{p.id} domaines")
            if p.image is not None and not (p.image.fichier and p.image.page.startswith("https://commons.wikimedia.org/")):
                problems["fiches"].append(f"{p.id} image sans adresse")
            texts += [p.nom, p.explication.texte if p.explication else ""]
        texts += [f.nom for f in t.familles]
        if [r.id for r in t.regles] != [r for r, _ in RULES] or t.mots.points != n:
            problems["regles"].append(t.slug)
        if (t.prochainAppel is None) != (not any(p.aMesurer for p in t.points)):
            problems["mesures"].append(f"{t.slug} : prochain appel incohérent")
    bad = [x for x in texts if FORBIDDEN_WORDS.search(x)]
    out.append(("arbre:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    for name, label in (("remplissage", "un thème rempli a des points, un thème vide le dit"), ("points", f"{MIN_POINTS} à {MAX_POINTS} points par thème rempli, sans doublon"),
                        ("familles", "chaque point est dans une seule famille"), ("liens", "chaque lien relie deux points et passe les seuils"),
                        ("mesures", "mesures dans leurs bornes ; une mesure vide est dite « à mesurer », jamais inventée"),
                        ("stade", f"stade absent sous {MIN_STAGE_PROJECTS} projets, jamais deviné"), ("regles", "les règles publiées sont celles du code"),
                        ("noms", "le nom est le titre de l'article français, sans parenthèse"), ("fiches", "chaque point a une explication sourcée ; une image a son adresse")):
        out.append((f"arbre:{name}", not problems[name], label if not problems[name] else "; ".join(problems[name][:4])))
    c = page.couverture
    pts = [p for t in page.themes for p in t.points]
    out.append(("arbre:couverture", c.points == len(pts) and c.themes == 8 and c.themesRemplis == sum(t.rempli for t in page.themes)
                and c.liens == sum(len(t.liens) for t in page.themes) and c.nomsFrancais == sum(p.nomVerifie for p in pts)
                and c.aMesurer == sum(p.aMesurer for p in pts), f"{c.points} points, {c.liens} liens, {c.familles} familles, {c.aMesurer} à mesurer"))
    out.append(("arbre:sources", all(s.licence and s.url for s in page.sources) and len(page.sources) == 5, "cinq sources, chacune avec sa licence"))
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

def previous_themes(source: str | None) -> dict[str, dict]:
    """The themes as last published, by slug: `source` is a file, `store` (the public store of SILLAGE_DATA_URL), or None (the local page, if any)."""
    import os

    if source == "store" or (source is None and not FILE.exists() and os.environ.get("SILLAGE_DATA_URL")):
        from . import publish

        base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
        if not base:
            raise RuntimeError("SILLAGE_DATA_URL absent : impossible de lire la page publiée")
        with httpx.Client(timeout=60.0, headers={"User-Agent": AGENT}) as c:
            live = publish.read_live(c, base)
            doc = publish.live_json(c, base, live["files"], "arbre.json") if live else None
    else:
        path = Path(source) if source else FILE
        doc = json.loads(path.read_bytes()) if path.exists() else None
    return {t["slug"]: t for t in (doc or {}).get("themes", [])}


def run(dest: Path | None = None, offline: bool = False, reuse: bool = False, no_openalex: bool = False, today: dt.date | None = None,
        only: list[str] | None = None, previous: str | None = None, measure_rules: bool = False) -> list[Result]:
    """Ask the sources (or read the newest snapshot), derive, check, and write only if every check passes.
    `only`: the themes to compute (the others stay as `previous` published them)."""
    import os

    today = today or dt.date.today()
    notes: list[str] = []
    global REPORT
    REPORT = measure_rules
    try:
        known = {t.slug for t in load_themes()}
        if only and not set(only) <= known:
            raise ValueError(f"domaine inconnu : {sorted(set(only) - known)}")
        old = previous_themes(previous) if (only or previous) else {}
        kw = {"only": set(only) if only else None, "previous": old, "notes": notes}
        if offline:
            a, w, projects, stamps, fetched = load(newest())
            oa, wd = OpenAlex(a), Wikidata(w)
            body = derive(oa, wd, projects, stamps, today, generated_at=fetched, **kw)
        else:
            warm = load(newest(), partial_ok=True) if reuse and SNAP.exists() and any(SNAP.iterdir()) else None
            with httpx.Client(timeout=httpx.Timeout(120.0, connect=30.0), headers={"User-Agent": AGENT}, follow_redirects=True) as c:
                oa = OpenAlex(warm[0] if warm else None, None if no_openalex else c, os.environ.get("OPENALEX_API_KEY"))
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
                    body = derive(oa, wd, projects, stamps, today, **kw)
                except BaseException:
                    save(oa, wd, projects, stamps, today.isoformat(), complete=False)  # what was asked is kept: --reuse goes on from there
                    raise
            folder = save(oa, wd, projects, stamps, today.isoformat())
            print(f"  openalex : {oa.fresh} appels, {oa.cost:.4f} $ ; wikidata : {wd.fresh} fiches ; instantané {folder}", flush=True)
    except (OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError, zipfile.BadZipFile) as exc:
        return [("arbre:lecture", False, f"{type(exc).__name__} : {str(exc)[:300]}")]
    results = verify(body, today)
    for note in notes:
        print(f"  NOTE {note}", flush=True)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return results
