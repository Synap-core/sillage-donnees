"""`sillage medias-historique`: le nombre d'articles du panel par jour, par média et par rubrique, gardé dans le magasin publié.

Pourquoi : les relevés quotidiens (data/medias) ne vivent que dans le cache de GitHub, qui s'efface après 7 jours sans
lecture et qu'un travail raté peut remplacer par un cache vide. Ce fichier est la mémoire durable : on y ajoute les jours
du jour, on ne retire rien, et il se relit dans le magasin publié à chaque exécution.

Ce qu'il contient : des comptes, rien d'autre. Ni titre, ni adresse, ni résumé, ni nom de personne : seulement, pour chaque
jour, le nombre d'articles, par média du panel et par rubrique (les huit rubriques de `rubriques.py`, plus « Non classé »).
Les articles sont déjà publics ; on ne republie donc aucun article.

Règles :
- le jour d'un article est celui de sa date de publication (UTC), à défaut le jour où nous l'avons vu pour la première fois ;
- un jour déjà publié n'est remplacé que par un compte au moins aussi grand : un cache perdu ne peut pas effacer le passé ;
- seuls les médias ouverts (`access: ouvert`, panel.yaml) sont comptés ;
- une seule exception au « rien perdu » : quand des médias sont retirés du suivi, leurs comptes passés sortent du fichier
  publié (`--retrait`). Les comptes des médias gardés, eux, ne peuvent toujours pas baisser. Une fois le fichier sans les
  médias retirés publié, l'exception n'a plus d'effet ;
- aucun jour publié ne disparaît ; la somme des médias et la somme des rubriques sont égales au total du jour.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from collections import Counter
from pathlib import Path

from pydantic import Field

from ..check import FORBIDDEN_WORDS
from ..config import OUT
from ..models import IsoDay, Model
from ..models_pages import Stamp
from ..personnes import plain
from . import flux, rubriques

FILE = OUT / "pages" / "medias-historique.json"
VERSION = 1
MAX_BYTES = 1_500_000
Result = tuple[str, bool, str]
CATEGORIES = (*rubriques.CATEGORIES, rubriques.UNCLASSIFIED)
RETRAIT = "gh workflow run medias.yml -f dry_run=false -f retrait=true"
LIMITS = [
    "Le décompte commence le jour où Sillage a commencé à garder les relevés : il n'y a rien avant.",
    "Seuls les articles listés par les flux publics des médias du panel sont comptés : un média peut ne mettre qu'une "
    "partie de ses articles dans son flux, et les médias du panel changent au fil du temps.",
    "Seuls les médias qui laissent lire leurs titres sans réserve sont comptés. Les autres ont été retirés le "
    "28 décembre 2026, y compris pour les jours passés.",
    "La rubrique vient de la section indiquée par le flux, ou à défaut du premier mot de l'adresse de l'article. Jamais du titre.",
    "Un article sans date de publication est compté le jour où il a été vu pour la première fois.",
]


class Day(Model):
    day: IsoDay
    articles: int
    byCategory: dict[str, int]
    byOutlet: dict[str, int]


class Coverage(Model):
    days: int
    articles: int


class Historique(Model):
    version: int
    generatedAt: Stamp
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    coverage: Coverage
    categories: list[str]
    days: list[Day]
    limits: list[str]


def day_of(article: dict) -> str:
    return (article.get("published") or article["first_seen"])[:10]


def count(articles: list[dict]) -> dict[str, dict]:
    """{jour: {"articles", "byCategory", "byOutlet"}} pour des articles du magasin."""
    days: dict[str, dict] = {}
    for a in articles:
        d = days.setdefault(day_of(a), {"outlets": Counter(), "cats": Counter()})
        d["outlets"][a["outlet"]] += 1
        d["cats"][rubriques.category(a.get("section") or "", a["url"])] += 1
    return {k: {"day": k, "articles": sum(v["outlets"].values()),
                "byCategory": {c: v["cats"][c] for c in CATEGORIES if v["cats"][c]},
                "byOutlet": dict(sorted(v["outlets"].items()))} for k, v in sorted(days.items())}


def merge(previous: list[dict], fresh: dict[str, dict]) -> list[dict]:
    """Les jours déjà publiés, plus les jours nouveaux ; un jour change seulement si le nouveau compte est plus grand."""
    days = {d["day"]: d for d in previous}
    for k, d in fresh.items():
        if k not in days or d["articles"] > days[k]["articles"]:
            days[k] = d
    return [days[k] for k in sorted(days)]


def build(articles: list[dict], previous: dict | None, now: dt.datetime) -> dict:
    days = merge((previous or {}).get("days", []), count(articles))
    return {"version": VERSION, "generatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "from": days[0]["day"], "to": days[-1]["day"],
            "coverage": {"days": len(days), "articles": sum(d["articles"] for d in days)},
            "categories": list(CATEGORIES), "days": days, "limits": LIMITS}


def dump(doc: dict) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def withdrawn(doc: dict | None, panel: list[dict] | None = None) -> list[str]:
    """Médias comptés dans un fichier publié et qui ne sont plus ouverts."""
    names = {o["name"] for o in flux.open_outlets(panel)}
    return sorted({n for d in (doc or {}).get("days", []) for n in d["byOutlet"]} - names)


def without_withdrawn(doc: dict, panel: list[dict] | None = None) -> dict:
    """Le fichier publié, comme si seuls les médias ouverts avaient été comptés. Les rubriques publiées ne sont pas
    séparées par média : pour un jour touché, elles deviennent « Non classé » (le cache, s'il a le jour, les redonne)."""
    gone = set(withdrawn(doc, panel))
    if not gone:
        return doc
    days = []
    for d in doc["days"]:
        by = {k: v for k, v in d["byOutlet"].items() if k not in gone}
        if by == d["byOutlet"]:
            days.append(d)
        elif by:
            n = sum(by.values())
            days.append({"day": d["day"], "articles": n, "byCategory": {rubriques.UNCLASSIFIED: n}, "byOutlet": by})
    return doc | {"days": days, "coverage": {"days": len(days), "articles": sum(d["articles"] for d in days)}}


def verify(body: bytes, previous: dict | None = None, panel: list[dict] | None = None) -> list[Result]:
    out: list[Result] = [("historique:taille", len(body) <= MAX_BYTES, f"{len(body)} octets (maximum {MAX_BYTES})")]
    try:
        doc = json.loads(body)
        page = Historique.model_validate(doc)
    except ValueError as exc:
        return [*out, ("historique:contrat", False, str(exc)[:300])]
    out.append(("historique:contrat", page.version == VERSION, f"version {VERSION}"))
    texts = [t for d in page.days for t in (*d.byOutlet, *d.byCategory)] + page.limits
    bad = [t for t in texts if FORBIDDEN_WORDS.search(t)]
    out.append(("historique:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    closed = withdrawn(doc, panel)
    out.append(("historique:acces", not closed, "médias ouverts seulement" if not closed
                else f"{len(closed)} média(s) non ouvert(s) compté(s) : {closed[:3]}"))
    names = [d.day for d in page.days]
    out.append(("historique:jours", bool(names) and names == sorted(set(names)), f"{len(names)} jours, du {page.from_} au {page.to}"))
    unknown = sorted({c for d in page.days for c in d.byCategory} - set(page.categories))
    out.append(("historique:rubriques", not unknown and set(page.categories) == set(CATEGORIES),
                "rubriques connues" if not unknown else f"rubrique inconnue : {unknown}"))
    sums = [d.day for d in page.days if not d.articles == sum(d.byOutlet.values()) == sum(d.byCategory.values()) > 0]
    if page.coverage != Coverage(days=len(page.days), articles=sum(d.articles for d in page.days)):
        sums.append("couverture")
    out.append(("historique:comptes", not sums, "chaque jour : médias et rubriques font le total" if not sums else f"jours qui ne font pas le compte : {sums[:3]}"))
    if previous:
        old = {d["day"]: d["articles"] for d in previous.get("days", [])}
        new = {d.day: d.articles for d in page.days}
        lost = sorted(k for k, n in old.items() if new.get(k, 0) < n)
        out.append(("historique:rien-perdu", not lost, "aucun jour publié n'a perdu d'articles" if not lost
                    else f"{len(lost)} jour(s) publié(s) en perte ou absents, p. ex. {lost[:3]}"))
    return out


def live_previous() -> dict | None:
    """Le fichier déjà publié, lu dans le magasin ; None s'il n'y en a pas encore. Illisible : une erreur."""
    import httpx

    from .. import publish
    from ..config import USER_AGENT

    base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
    if not base:
        return json.loads(FILE.read_bytes()) if FILE.exists() else None
    with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
        live = publish.read_live(client, base)
        return publish.live_json(client, base, live["files"], FILE.name) if live else None


def run(store: Path = flux.STORE, dest: Path | None = None, previous: dict | None = None, now: dt.datetime | None = None,
        use_live: bool = True, retrait: bool = False, panel: list[dict] | None = None) -> tuple[list[Result], list[str]]:
    """Compte les articles du magasin, ajoute-les à l'historique publié, écrit le fichier si tout est bon. Rend (contrôles, avertissements)."""
    articles = flux.open_articles(store, panel)
    if not articles:
        return [("historique:articles", False, f"aucun article dans {store} : lancez `sillage medias-flux`")], []
    previous = live_previous() if previous is None and use_live else previous
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0)
    warnings = []
    if gone := withdrawn(previous, panel):
        if not retrait:
            return [("historique:retrait", False, f"l'historique publié compte encore {len(gone)} médias retirés : "
                     f"lancez une fois `{RETRAIT}`")], []
        previous = without_withdrawn(previous, panel)
        # Un jour que le cache compte aussi bien reprend ses rubriques : `merge` ne remplace qu'un compte plus petit.
        fresh = count(articles)
        previous["days"] = [fresh[d["day"]] if fresh.get(d["day"], {}).get("articles", 0) >= d["articles"] else d
                            for d in previous["days"]]
        blind = [d["day"] for d in previous["days"] if d not in fresh.values() and set(d["byCategory"]) == {rubriques.UNCLASSIFIED}]
        warnings.append(f"retrait de {len(gone)} médias de l'historique publié (une seule fois)" +
                        (f" ; {len(blind)} jour(s) sans rubrique, le cache ne les a plus : {blind[:3]}" if blind else ""))
    if previous and previous.get("from") and previous["days"] and min(map(day_of, articles)) > previous["days"][0]["day"]:
        warnings.append("le cache des articles ne remonte plus aussi loin que l'historique publié : il a sans doute été "
                        "perdu. L'historique publié est gardé tel quel ; seuls les jours nouveaux sont ajoutés.")
    body = dump(build(articles, previous, now))
    results = verify(body, previous, panel)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return results, warnings
