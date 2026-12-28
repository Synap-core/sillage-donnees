"""`sillage pages`: the public site's Radar and Médias files → out/pages/radar.json, medias.json (contract/pages.ts).

Pure derivations from the latest snapshots and the article store. A page is written only if its checks pass. Nothing
here names a natural person (quoted press headlines excepted), scores or ranks anyone, or computes a signal.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import biens, radar
from . import models_pages as m
from .check import FORBIDDEN_WORDS
from .config import OUT
from .manifest import load_sources
from .medias import flux, ownership, rubriques, sujets
from .personnes import CIVILITY, Detector, first_names, plain
from .snapshot import latest, require

DIR = OUT / "pages"
FILES = {"radar": DIR / "radar.json", "medias": DIR / "medias.json"}
MODELS = {"radar": m.RadarPage, "medias": m.MediasPage}
MAX_BYTES = 1_500_000
WINDOW_DAYS = 7
MAX_TOPICS = 150  # the most recent: keeps the file small whatever the week holds
FACT_CHECK_DESKS = ("factcheck-franceinfo-vrai-ou-fake", "factcheck-lemonde-verification",
                    "factcheck-liberation-checknews")
Result = tuple[str, bool, str]

BODIES = {"bordeaux": ("ville", "Ville de Bordeaux"), "bordeaux-metropole": ("metropole", "Bordeaux Métropole (28 communes)")}
KINDS = {"sale": "Cession ou vente", "lease": "Bail", "rental": "Location ou loyer", "occupation": "Occupation",
         "transfer": "Transfert de propriété", "provision": "Mise à disposition", "exchange": "Échange"}
# A title matching several rules takes the first of these.
KIND_OF_RULE = [("echange-de-bien", "exchange"), ("mise-a-disposition-de-bien", "provision"), ("bail", "lease"),
                ("transfert-de-bien", "transfer"), ("cession", "sale"), ("vente", "sale"), ("location", "rental"),
                ("occupation", "occupation")]
_GUARANTEE = re.compile(r"\bgarantie\b", re.I)
_POSITIONS = re.compile(r"\babst|\bvotes? contre|\bvote pour|\bs.abstient", re.I)

OWNER_KINDS = {
    "commune": "Communes", "intercommunalite": "Intercommunalités et syndicats", "departement": "Départements",
    "region": "Régions", "etat": "État (ministères)", "action-sociale": "Centres communaux d'action sociale",
    "secours": "Service d'incendie et de secours", "hopital": "Établissements hospitaliers",
    "consulaire": "Chambres consulaires", "etablissement-industriel-commercial": "Établissements publics industriels et commerciaux",
    "autre-public": "Autres organismes publics"}

OWNER_TYPES = {"personne-ou-famille": "Personne physique ou famille", "etat": "État (français ou étranger)",
               "association-ou-fondation": "Association ou fondation",
               "autre-organisation": "Autre organisation (entreprise, banque, groupe)", "non-renseigne": "Non renseigné"}
MEDIA_TYPES = {"pqn": "Presse quotidienne nationale", "pqr": "Presse régionale", "magazine": "Magazines et autres titres",
               "pure-player": "Sites d'information", "tv": "Télévision", "radio": "Radio"}


def _source(sid: str, man, **over) -> m.PageSource:
    s = load_sources()[sid]
    return m.PageSource(**{"id": sid, "label": s.name, "publisher": s.publisher,
                           "date": str(man.lastUpdated or man.fetchedAt)[:10], "url": s.url, "licence": s.licence} | over)


def _stamp(values) -> str:
    """The newest input date, as a second-precision UTC stamp: same inputs, same bytes."""
    d = max(dt.datetime.fromisoformat(v.replace("Z", "+00:00")) for v in values)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _counts(cls, key: str, labels: dict, counter: Counter):
    return [cls(**{key: k, "label": label, "count": counter[k]}) for k, label in labels.items() if counter[k]]


# ─── Radar ─────────────────────────────────────────────────────────────────────

def detector() -> Detector:
    """Officials of Bordeaux and the Métropole (current mandates, plus every session president since 2015) and the
    first names of the national list of municipal councillors."""
    national = list(radar.read_rows(require(radar.SRC_CM)[0]))
    local = [r for r in national if r["Code de la commune"] == radar.INSEE_BORDEAUX]
    local += radar.read_rows(require(radar.SRC_EPCI)[0], lambda r: r["N° SIREN"] == radar.SIREN_METROPOLE)
    officials = {(r[radar.PRENOM], r[radar.NOM]) for r in local}
    for sid in radar.SRC_DELIB.values():
        for r in radar.read_rows(require(sid)[0]):
            words = CIVILITY.sub("", r.get("sea_president") or "").split()
            if len(words) >= 2:
                officials.add((words[0], " ".join(words[1:])))
    return Detector(officials, first_names(r[radar.PRENOM] for r in national))


def vote_result(raw: str) -> str | None:
    t = plain(raw)
    if "unanimite" in t:
        return "unanimous-of-votes-cast" if ("votants" in t or "suffrages exprimes" in t) else "unanimous"
    return "majority" if "majorite" in t else None


def kind_of(rules: list[str]) -> str:
    return next(kind for rule, kind in KIND_OF_RULE if rule in rules)


def decisions(rows_by_body: dict[str, list[dict]], who: Detector, sources: list[m.PageSource]) -> m.Decisions:
    excluded: Counter = Counter()
    items, seen = [], Counter()
    for slug, rows in rows_by_body.items():
        body = BODIES[slug][0]
        for r in rows:
            title = " ".join(r["tech_delibs_dde_titre"].split())
            rules = radar.matched_rules(title)
            if not rules:
                continue
            date, raw = r["tech_delibs_dde_dt_vote"].strip(), r["tech_delibs_dde_resultat"]
            if "retire" in plain(raw):
                excluded["withdrawnFromAgenda"] += 1
            elif not date:
                excluded["withoutVoteDate"] += 1
            elif _GUARANTEE.search(title):
                excluded["loanGuarantees"] += 1  # a guarantee on a social landlord's loan, not an act on public property
            else:
                note = r["vote_complement"] or ""
                seen["positions"] += bool(_POSITIONS.search(note))
                seen["nonparticipation"] += bool(radar.non_participation(note))
                url = r["delib_url"].strip()
                if reason := who.reason(title):
                    seen["property-company" if reason == "property-company" else "person"] += 1
                items.append((date, body, r["tech_delibs_dde_numero"].strip(), m.DecisionRow(
                    date=date, object=None if reason else title, kind=kind_of(rules), body=body,
                    result=vote_result(raw), url=url if url.startswith("http") else None)))
    rows = [x[3] for x in sorted(items, key=lambda x: x[:3], reverse=True)]
    n = len(rows)
    years = sorted({int(r.date[:4]) for r in rows})
    periods = {b: (min(d), max(d)) for b, _ in BODIES.values() if (d := [r.date for r in rows if r.body == b])}
    # whole for every body: after the year the last one started, before the year the first one stopped
    first_whole = max(int(a[:4]) for a, _ in periods.values()) + 1
    last_whole = min(int(z[:4]) for _, z in periods.values()) - 1
    by_year = []
    for y in range(years[0], years[-1] + 1):
        kinds = Counter(r.kind for r in rows if int(r.date[:4]) == y)
        by_year.append(m.DecisionYear(year=y, total=sum(kinds.values()), complete=first_whole <= y <= last_whole,
                                      kinds=[m.KindCount(kind=k, count=kinds[k]) for k in KINDS if kinds[k]]))
    votes = Counter(r.result for r in rows)
    bodies = Counter(r.body for r in rows)
    cov = lambda known: m.Coverage(known=known, total=n)  # noqa: E731
    return m.Decisions(
        sources=sources, **{"from": rows[-1].date}, to=rows[0].date, total=n,
        excluded=m.DecisionsExcluded(**{k: excluded[k] for k in m.DecisionsExcluded.model_fields}),
        masked=m.DecisionsMasked(person=seen["person"], propertyCompany=seen["property-company"]),
        byBody=[m.BodyCount(body=b, label=label, count=bodies[b], **{"from": periods[b][0]}, to=periods[b][1])
                for b, label in BODIES.values() if b in periods],
        byKind=_counts(m.KindLabel, "kind", KINDS, Counter(r.kind for r in rows)),
        byYear=by_year,
        votes=[m.ResultCount(result=k, count=votes[k]) for k in ("unanimous", "unanimous-of-votes-cast", "majority", None)
               if votes[k]],
        coverage=m.DecisionsCoverage(
            voteResult=cov(n - votes[None]), groupPositions=cov(seen["positions"]),
            nonParticipation=cov(seen["nonparticipation"]), object=cov(sum(r.object is not None for r in rows)),
            link=cov(sum(r.url is not None for r in rows))),
        limits=[
            "Une décision est retenue quand son intitulé parle d'un bail, d'une location, d'une occupation, d'une vente, d'une "
            "cession, d'une mise à disposition ou d'un transfert de bien. Un intitulé peut contenir ces mots sans concerner un "
            "bien, ou concerner un bien sans les contenir.",
            "« Cession ou vente » ne dit pas le sens : la collectivité peut vendre ou acquérir. Une mise à disposition n'est "
            "pas forcément gratuite.",
            "Les sources ne publient ni montant ni bénéficiaire.",
            "Les deux sources ne commencent pas la même année : les premières années ne concernent que la Métropole, et "
            "les années ne se comparent pas sans cela.",
            "Bordeaux Métropole couvre 28 communes : ses décisions ne concernent pas toutes la ville de Bordeaux.",
            "Les garanties d'emprunt des bailleurs sociaux, les affaires retirées et les lignes sans date de vote ne sont pas comptées.",
            "La non-participation d'un élu au vote et les positions des groupes ne figurent que si le texte libre de la "
            "source les dit (quasiment jamais à la Métropole) : leur absence ne prouve rien.",
            "Un intitulé qui peut nommer une personne, ou une société immobilière souvent familiale, n'est pas repris : "
            "il se lit sur la page officielle.",
        ],
        rows=rows)


def owner_kind(form: str) -> str:
    if form.startswith("71"):
        return "etat"
    if form.startswith("721"):
        return "commune"
    if form.startswith("722"):
        return "departement"
    if form.startswith("723"):
        return "region"
    if form.startswith(("734", "735")):
        return "intercommunalite"
    return {"7361": "action-sociale", "7372": "secours", "7364": "hopital", "7381": "consulaire"}.get(
        form, "etablissement-industriel-commercial" if form in biens.EPIC else "autre-public")


def holdings(rows: list[dict], source: m.PageSource) -> m.Holdings:
    kept, stats = biens.select(rows)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in kept:
        groups[owner_kind(str(r["forme_juridique"]).strip())].append(r)
    year = max(int(r["millesime"]) for r in rows)
    lines = [m.HoldingLine(ownerKind=k, label=label, premises=len(groups[k]),
                           owners=len({r["numero_siren"] for r in groups[k]}),
                           parcels=len({biens.parcel(r) for r in groups[k]}))
             for k, label in OWNER_KINDS.items() if groups[k]]
    return m.Holdings(
        sources=[source], asOf=f"{year}-01-01", commune="Bordeaux", premises=len(kept),
        byKind=sorted(lines, key=lambda x: (-x.premises, x.ownerKind)),
        coverage=m.Coverage(known=len(kept), total=stats["rows"]),
        excluded=m.HoldingsExcluded(
            noValidSiren=stats.get("droppedNoSiren", 0), individual=stats.get("droppedIndividual", 0),
            notPublicBody=stats.get("outOfScopeNotPublic", 0), otherRight=stats.get("outOfScopeRight", 0)),
        limits=[
            "Des locaux (lots cadastraux), pas des surfaces ni des valeurs : un immeuble de bureaux compte pour autant de locaux qu'il en contient.",
            "Commune de Bordeaux seulement ; les terrains sans local ne sont pas comptés.",
            "Les offices HLM sont hors champ (leurs logements sont comptés dans « non publics »).",
            "Les biens dont le propriétaire n'a pas de SIREN valide sont écartés, dont ceux inscrits au nom de la direction "
            "de l'immobilier de l'État : la part de l'État est sous-estimée.",
            "Retraitement par un tiers des fichiers de la DGFiP, à confronter au fichier officiel avant citation.",
        ])


def build_radar() -> m.RadarPage:
    delib, sources, stamps = {}, [], []
    for slug, sid in radar.SRC_DELIB.items():
        path, man = require(sid)
        delib[slug] = list(radar.read_rows(path))
        sources.append(_source(sid, man))
        stamps.append(man.fetchedAt)
    path, man = require(biens.SOURCE)
    columns, rows = biens.read_rows(path)
    ok = biens.check_columns(columns)
    if not ok[1]:
        raise ValueError(ok[2])
    stamps.append(man.fetchedAt)
    return m.RadarPage(version=m.PAGES_VERSION, generatedAt=_stamp(stamps), city="Bordeaux",
                       decisions=decisions(delib, detector(), sources), holdings=holdings(rows, _source(biens.SOURCE, man)))


# ─── Médias ────────────────────────────────────────────────────────────────────

def window(articles: list[dict], panel: list[dict]) -> tuple[list[dict], set[str], list[dict] | None]:
    """Articles of the OPEN outlets of the panel over the last WINDOW_DAYS, their names, and the groups of
    medias/sujets.py (from 2 outlets: the spread counts the others as seen by one outlet only). No groups (None) when
    too few outlets are open for a shared topic to mean anything."""
    names = {o["name"] for o in flux.open_outlets(panel)}
    articles = [a for a in articles if a["outlet"] in names]
    if not articles:
        raise ValueError("no article in data/medias: run `sillage medias-flux`")
    cutoff = max(map(sujets._time, articles)) - dt.timedelta(days=WINDOW_DAYS)
    arts = sorted((a for a in articles if sujets._time(a) >= cutoff), key=lambda a: a["canonical_url"])
    return arts, names, sujets.group(arts, sorted(names), min_outlets=2) if sujets.enough(panel) else None


def topics(articles: list[dict], panel: list[dict], win=None) -> tuple[m.Panel, m.Topics, m.Spread]:
    """Topics and their spread over the last WINDOW_DAYS of the store, with the grouping of medias/sujets.py."""
    arts, names, groups = win or window(articles, panel)
    shown = groups is not None
    note = None if shown else (
        f"Les sujets repris par plusieurs médias ne sont plus publiés : {len(names)} médias sur {len(panel)} laissent lire "
        f"leurs titres sans réserve, et il en faut au moins {sujets.MIN_PANEL} pour que ce chiffre dise quelque chose.")
    dates = {a["url"]: a["published"] or None for a in arts}
    listed = []
    for s in groups or []:
        if s["outletCount"] < sujets.METHOD["minOutlets"]:
            continue
        known = sorted(d for by in s["articles"].values() for a in by if (d := dates[a["url"]]))
        firsts = [min(by, key=lambda a: (dates[a["url"]] is None, dates[a["url"]] or "", a["url"]))
                  for by in s["articles"].values()]
        listed.append(m.Topic(
            id=s["id"], outletCount=s["outletCount"], articleCount=s["articleCount"],
            first=known[0] if known else None, last=known[-1] if known else None,
            articles=sorted((m.TopicArticle(title=a["title"], outlet=o, published=dates[a["url"]], url=a["url"])
                             for o, a in zip(s["articles"], firsts)), key=lambda a: (a.published or "~", a.outlet))))
    listed.sort(key=lambda t: (t.last or "", t.first or "", t.id), reverse=True)
    days = sorted(sujets._time(a).date().isoformat() for a in arts)
    seen = sorted({a["outlet"] for a in arts})
    stamp = max(a["first_seen"] for a in arts)
    source = m.PageSource(id="medias-flux", label="Flux RSS et Atom publics des médias suivis (titre, lien, date)",
                          publisher="Les médias qui le permettent", date=stamp[:10], url=None, licence=None)
    grouped = sum(s["articleCount"] for s in groups or [])
    buckets = [m.SpreadBucket(label="1 média", minOutlets=1, maxOutlets=1, topics=len(arts) - grouped,
                              articles=len(arts) - grouped)] if shown else []
    for label, lo, hi in (("2 médias", 2, 2), ("3 à 5 médias", 3, 5), ("6 à 10 médias", 6, 10), ("11 médias ou plus", 11, None)) if shown else ():
        inside = [s for s in groups if lo <= s["outletCount"] <= (hi or len(names))]
        buckets.append(m.SpreadBucket(label=label, minOutlets=lo, maxOutlets=hi, topics=len(inside),
                                      articles=sum(s["articleCount"] for s in inside)))
    method = sujets.SENTENCE if shown else note
    return (
        m.Panel(size=len(panel), coverage=m.Coverage(known=len(seen), total=len(names)),
                outlets=sorted((m.PanelOutlet(name=o["name"], type=o["type"]) for o in panel), key=lambda o: plain(o.name))),
        m.Topics(sources=[source], method=method, windowDays=WINDOW_DAYS, **{"from": days[0]}, to=days[-1],
                 minOutlets=sujets.METHOD["minOutlets"], total=len(listed),
                 coverage=m.TopicsCoverage(datedArticles=m.Coverage(known=sum(bool(a["published"]) for a in arts),
                                                                    total=len(arts))),
                 items=listed[:MAX_TOPICS], published=shown, note=note),
        m.Spread(sources=[source], articles=len(arts), buckets=buckets, limits=[
            method, "Les flux ne donnent que les articles récents ou à la une : ne pas trouver un média sur un sujet ne "
                    "veut pas dire qu'il ne l'a pas traité."]))


MAX_LATEST = 10
MAX_LINKS = 5
# The title matcher is measured on one labelled day (sillage medias-mesure), not yet on a second unseen day: until it
# is, no per-outlet topic field is public.
COVERAGE = m.OutletsCoverage(checked=False, precision=None, recall=None, sample=None, method="title-embeddings-v2")
TOPIC_FIELDS = ("weekTopics", "topicIds", "sharesTopicsWith")
OUTLET_LIMITS = [
    "D'après les titres des flux publics de chaque média : ni texte d'article, ni auteur.",
    "Les flux sont partiels et de longueurs différentes : un flux court couvre forcément moins de sujets. Le nombre "
    "d'articles lus est donné pour chaque média.",
    "Un sujet est reconnu à partir des mots des titres seulement : un média peut avoir traité un sujet sans être compté.",
    "Les rubriques viennent de la rubrique du flux ou du premier segment du lien, rangées par une table écrite à la main "
    "(huit catégories) ; le reste est « Non classé ». Sous la moitié d'articles classés, aucune répartition n'est montrée.",
    "Le type du propriétaire n'est donné que si le nom du média est identique, une fois normalisé, à une ligne de la "
    "source ; aucun nom de propriétaire n'est repris.",
    "Ni note, ni classement : l'ordre est alphabétique.",
]


TOPIC_LIMIT = "Un sujet est reconnu"  # said only while topics are published


def outlets(arts: list[dict], groups: list[dict] | None, panel: list[dict], subjects: m.Topics,
            owners: dict[str, set[str]] | None, coverage: m.OutletsCoverage = COVERAGE) -> tuple[list[m.MediaOutlet], m.OutletsInfo]:
    """One card per panel outlet, from the same window and the same groups as the topics and the spread."""
    slug_of = {o["name"]: o["id"] for o in panel}
    if len({a["url"] for a in arts}) != len(arts):  # each article is counted once, here and below
        raise ValueError("an article appears twice in the window")
    listed = {t.id: {a.outlet for a in t.articles} for t in subjects.items}
    cards, unmatched = [], 0
    for o in sorted(panel, key=lambda o: (plain(o["name"]), o["id"])):
        name = o["name"]
        mine = [a for a in arts if a["outlet"] == name]
        dated = sorted((a for a in mine if a["published"]), key=lambda a: a["title"])
        dated.sort(key=lambda a: a["published"], reverse=True)  # most recent first, ties by title
        topic_ids = sorted(i for i, who in listed.items() if name in who)
        with_: Counter[str] = Counter()
        for i in topic_ids:
            with_.update(slug_of[x] for x in listed[i] if x != name)
        cats = Counter(rubriques.category(a["section"], a["url"]) for a in mine)
        unclassified = cats.pop(rubriques.UNCLASSIFIED, 0)
        share = (len(mine) - unclassified) / len(mine) if mine else None
        enough = share is not None and share >= rubriques.MIN_SHARE
        note = None if enough else (
            "Ce média n'est pas lu : il réserve la lecture automatique de ses titres, ou son accord n'est pas clair."
            if not flux.is_open(o) else
            "Aucun article lu dans la semaine." if share is None else
            f"Moins de la moitié des articles ({len(mine) - unclassified} sur {len(mine)}) ont une rubrique reconnue : "
            "aucune répartition n'est montrée.")
        types = owners.get(ownership.norm(name)) if owners is not None else None
        unmatched += types is None
        cards.append(m.MediaOutlet(
            slug=o["id"], name=name, type=o["type"], site=o["site"], articles=len(mine),
            dated=len(dated),
            weekTopics=m.WeekTopics(covered=len(topic_ids), total=len(listed)) if coverage.checked else None,
            topicIds=topic_ids if coverage.checked else None,
            firstArticle=min((a["published"] for a in dated), default=None),
            latest=[m.LatestArticle(title=a["title"], url=a["url"], published=a["published"]) for a in dated[:MAX_LATEST]],
            sections=m.OutletSections(
                items=sorted((m.SectionCount(label=k, articles=v) for k, v in cats.items()), key=lambda c: plain(c.label))
                if enough else [], unclassified=unclassified, share=None if share is None else round(share, 3),
                enough=enough, note=note),
            sharesTopicsWith=[m.OutletLink(slug=s, topics=n) for s, n in
                              sorted(with_.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_LINKS]] if coverage.checked else None,
            ownerType=None if types is None else (next(iter(types)) if len(types) == 1 else "plusieurs"),
            access=o["access"], accessWhy=o.get("accessWhy"), accessChecked=o.get("accessChecked")))
    if sum(c.articles for c in cards) != len(arts):
        raise ValueError("outlets do not add up to the articles of the window")
    return cards, m.OutletsInfo(coverage=coverage, ownerUnmatched=unmatched, limits=[
        x for x in OUTLET_LIMITS if groups is not None or not x.startswith(TOPIC_LIMIT)])


def owner_type(name: str, persons: set[str]) -> str:
    if name in persons:
        return "personne-ou-famille"
    if name.startswith("République"):
        return "etat"
    if re.match(r"(Fondation|Fonds de dotation|Association|Les Amis)\b", name, re.I):
        return "association-ou-fondation"
    return "autre-organisation"


def final_owner_types(tables: dict[str, list[dict]]) -> list[tuple[str, set[str]]]:
    """(media type, types of the final owners) of each outlet still published: the chain is followed up to the
    owners for whom the source records no owner."""
    return [(kind, types) for _, kind, types in _owner_rows(tables)]


def _owner_rows(tables: dict[str, list[dict]]) -> list[tuple[str, str, set[str]]]:
    """(name in the source, media type, types of the final owners) of each outlet still published."""
    persons = ownership.person_names(tables)
    above: dict[tuple[str, str], list[str]] = defaultdict(list)
    for table, target in (("organisation-media.tsv", "media"), ("personne-media.tsv", "media"),
                          ("organisation-organisation.tsv", "org"), ("personne-organisation.tsv", "org")):
        for r in tables.get(table, []):
            if r["origine"]:
                above[(target, r["cible"])].append(r["origine"])
    out = []
    for row in tables["medias.tsv"]:
        name = row["Nom"].strip()
        if not name or row["Disparu"].strip() or (kind := ownership.mediatype(row)) is None:
            continue
        stack, done, types = list(above[("media", row["Nom"])]), set(), set()
        while stack:
            owner = stack.pop()
            if owner in done:
                continue
            done.add(owner)
            if owner not in persons and above.get(("org", owner)):
                stack += above[("org", owner)]
            else:
                types.add(owner_type(owner, persons))
        out.append((name, kind, types or {"non-renseigne"}))
    return out


def _mdiplo_tables(path: Path) -> dict[str, list[dict]]:
    spec = dict(load_sources()[ownership.MDIPLO].raw["expected_tables"])
    for name in ("personne-media.tsv", "personne-organisation.tsv", "organisation-organisation.tsv", "organisation-media.tsv"):
        spec.setdefault(name, ["origine", "cible"])
    return ownership.load_tables(json.loads(path.read_text()), spec)


def owner_types_by_name(tables: dict[str, list[dict]]) -> dict[str, set[str]]:
    """Types of the final owners by exact normalised outlet name (never a name of an owner)."""
    out: dict[str, set[str]] = defaultdict(set)
    for name, _, types in _owner_rows(tables):
        out[ownership.norm(name)] |= types
    return dict(out)


def ownership_block(tables: dict[str, list[dict]], source: m.PageSource) -> m.Ownership:
    outlets = final_owner_types(tables)

    def by_type(subset):
        c = Counter(t for _, types in subset for t in types)
        return [m.OwnerTypeCount(type=t, label=label, outlets=c[t]) for t, label in OWNER_TYPES.items() if c[t]]

    by_media = []
    for kind, label in MEDIA_TYPES.items():
        if subset := [o for o in outlets if o[0] == kind]:
            by_media.append(m.MediaTypeOwnership(mediaType=kind, label=label, outlets=len(subset), byOwnerType=by_type(subset)))
    return m.Ownership(
        sources=[source], outlets=len(outlets),
        coverage=m.OwnershipCoverage(owner=m.Coverage(known=sum("non-renseigne" not in t for _, t in outlets), total=len(outlets))),
        severalTypes=sum(len(t) > 1 for _, t in outlets), byOwnerType=by_type(outlets), byMediaType=by_media,
        limits=[
            "La liste est celle de la source (Le Monde diplomatique et Acrimed), pas le panel des sujets, et pas toute la presse.",
            "La chaîne de propriété est suivie jusqu'au dernier propriétaire que la source connaît, sans pondérer les parts : "
            "un propriétaire minoritaire compte comme un autre.",
            "Le type est déduit : personne ou famille (liste de la source), État (« République … »), association ou fondation "
            "(d'après son nom) ; toute autre organisation reste « autre », même si elle appartient en fait à une association.",
            "La source est mise à jour irrégulièrement (dernière fois fin 2024) : la date indiquée est celle de la lecture.",
        ])


def fact_checks(feeds: list[tuple[str, list[dict], m.PageSource]]) -> m.FactChecks:
    items: dict[str, m.FactCheck] = {}
    for publisher, entries, _ in feeds:
        for i in entries:
            items.setdefault(i["url"], m.FactCheck(title=i["title"], publisher=publisher, date=i["date"], url=i["url"]))
    rows = sorted(items.values(), key=lambda f: (f.date, f.url), reverse=True)
    return m.FactChecks(sources=[s for _, _, s in feeds], total=len(rows), items=rows, limits=[
        "Vérifications publiées par ces rédactions, lues dans leurs flux publics : les plus récentes seulement, pas leurs archives.",
        "Titre, rédaction, date et lien : aucun verdict n'est repris ni déduit."])


def build_medias(store: Path = flux.STORE) -> m.MediasPage:
    config = flux.load_panel()
    articles = flux.open_articles(store, config)
    if not articles:
        raise ValueError("no article of an open outlet in data/medias: run `sillage medias-flux`")
    win = window(articles, config)
    panel, subjects, spread = topics(articles, config, win)
    stamps = [max(a["first_seen"] for a in articles)]
    owners, owner_map = None, None
    if found := latest(ownership.MDIPLO):
        tables = _mdiplo_tables(found[0])
        owners = ownership_block(tables, _source(ownership.MDIPLO, found[1]))
        owner_map = owner_types_by_name(tables)
        stamps.append(found[1].fetchedAt)
    feeds = []
    for sid in FACT_CHECK_DESKS:
        if found := latest(sid):
            reviewer = load_sources()[sid].raw["reviewer"]
            feeds.append((reviewer, json.loads(found[0].read_text()), _source(sid, found[1])))
            stamps.append(found[1].fetchedAt)
    return m.MediasPage(version=m.PAGES_VERSION, generatedAt=_stamp(stamps), panel=panel, topics=subjects, spread=spread,
                        ownership=owners, factChecks=fact_checks(feeds),
                        **dict(zip(("outlets", "outletsInfo"), outlets(win[0], win[2], config, subjects, owner_map))))


# ─── Gate and output ───────────────────────────────────────────────────────────

def dump(page: m.RadarPage | m.MediasPage) -> bytes:
    doc = page.model_dump(mode="json", by_alias=True)
    for card in doc.get("outlets") or []:  # a field not measured is absent, never null or zero
        for key in TOPIC_FIELDS:
            if card.get(key) is None:
                card.pop(key, None)
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def _strings(value, skip: tuple[str, ...] = ()):
    if isinstance(value, dict):
        for k, v in value.items():
            if k not in skip:
                yield from _strings(v, skip)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v, skip)
    elif isinstance(value, str):
        yield value


def _owner_names() -> list[str]:
    """Natural persons (and families) of the ownership source, as they could appear in a text."""
    found = require(ownership.MDIPLO)
    names = ownership.person_names(_mdiplo_tables(found[0]))
    return [p for n in names if (p := plain(re.sub(r"^(Famille|Ayant droit de)\s+", "", n)))]


def outlet_problems(page: m.MediasPage) -> list[str]:
    """Arithmetic the outlets block owes to the rest of the file; empty when it holds."""
    cards = page.outlets
    if cards is None or page.outletsInfo is None:
        return ["pas de bloc outlets"]
    bad: list[str] = []
    ids = {t.id for t in page.topics.items}
    slugs = [c.slug for c in cards]
    if slugs != [c.slug for c in sorted(cards, key=lambda c: (plain(c.name), c.slug))] or len(set(slugs)) != len(slugs):
        bad.append("ordre alphabétique ou slugs en double")
    if len(cards) != page.panel.size:
        bad.append("un média du panel manque")
    if sum(c.articles for c in cards) != page.spread.articles:
        bad.append("les articles lus ne font pas le total du bloc spread")
    checked = page.outletsInfo.coverage.checked
    if checked and page.topics.total == len(page.topics.items) and any(c.weekTopics and c.weekTopics.total != page.topics.total for c in cards):
        bad.append("total de sujets différent du bloc topics")
    for c in cards:
        where = c.slug
        if c.dated > c.articles or len(c.latest) > min(MAX_LATEST, c.dated):
            bad.append(f"{where}: dates ou articles cités en trop")
        if (c.firstArticle is None) != (c.dated == 0) or any(x.published < (c.firstArticle or "") for x in c.latest):
            bad.append(f"{where}: premier article incohérent")
        order = [(x.published, x.title) for x in c.latest]
        if any(p[0] < q[0] or (p[0] == q[0] and p[1] > q[1]) for p, q in zip(order, order[1:])):
            bad.append(f"{where}: articles récents mal ordonnés")
        if not checked:
            pass
        elif None in (c.weekTopics, c.topicIds, c.sharesTopicsWith):
            bad.append(f"{where}: champs de sujets absents alors que la mesure est faite")
        elif c.weekTopics.total != len(ids) or c.weekTopics.covered != len(c.topicIds) or not set(c.topicIds) <= ids:
            bad.append(f"{where}: sujets hors du bloc topics")
        s = c.sections
        if sum(i.articles for i in s.items) + s.unclassified > c.articles or s.enough != (
                s.share is not None and s.share >= rubriques.MIN_SHARE):
            bad.append(f"{where}: rubriques incohérentes")
        if (not s.enough and (s.items or s.note is None)) or (s.enough and sum(i.articles for i in s.items) + s.unclassified != c.articles):
            bad.append(f"{where}: répartition montrée à tort ou comptes qui ne tombent pas juste")
        if checked and c.sharesTopicsWith is not None and (len(c.sharesTopicsWith) > MAX_LINKS
                        or any(x.slug not in slugs or x.slug == c.slug for x in c.sharesTopicsWith)):
            bad.append(f"{where}: liens de sujets communs")
    if page.outletsInfo.ownerUnmatched != sum(c.ownerType is None for c in cards):
        bad.append("compte des propriétaires non reconnus")
    return bad


def access_problems(page: m.MediasPage) -> list[str]:
    """Nothing of an outlet that may not be read is in the file, and no topic is claimed when none was computed."""
    cards = page.outlets or []
    closed = {c.name for c in cards if c.access != "ouvert"}
    bad = [f"{c.slug}: droit de lecture sans raison ni date" for c in cards if not (c.access and c.accessWhy and c.accessChecked)]
    bad += [f"{c.slug}: articles d'un média non ouvert" for c in cards if c.name in closed and (c.articles or c.latest or c.firstArticle)]
    bad += [f"{t.id}: sujet avec un média non ouvert" for t in page.topics.items if closed & {a.outlet for a in t.articles}]
    if not page.topics.published and (page.topics.items or page.topics.total or page.spread.buckets or not page.topics.note):
        bad.append("sujets non publiés mais présents, ou sans explication")
    return bad


def without_withdrawn(live: dict, panel: list[dict] | None = None) -> dict:
    """The published page as if only the open outlets had been read: what the loss rules must compare with, the one time
    outlets are withdrawn. Once the new page is out it changes nothing: those outlets have no article any more."""
    cards = live.get("outlets")
    if not cards:
        return live
    slugs = {o["id"] for o in flux.open_outlets(panel)}
    kept = [c["articles"] for c in cards if c["slug"] in slugs]
    if sum(kept) == sum(c["articles"] for c in cards):
        return live
    return live | {"spread": live["spread"] | {"articles": sum(kept)},
                   "panel": live["panel"] | {"coverage": {"known": sum(n > 0 for n in kept), "total": len(kept)}}}


def coverage_problems(doc: dict) -> list[str]:
    """The switch of the per-outlet topic fields, read on the file itself (an absent key and a null differ)."""
    info = doc.get("outletsInfo")
    if info is None:
        return [] if doc.get("outlets") is None else ["outlets sans outletsInfo"]
    cov, cards = info["coverage"], doc.get("outlets") or []
    measures = [cov.get(k) for k in ("precision", "recall", "sample")]
    if not cov["checked"]:
        bad = [f"{c['slug']}: {k} publié sans mesure" for c in cards for k in TOPIC_FIELDS if k in c]
        return (["mesures données alors que checked est faux"] if any(v is not None for v in measures) else []) + bad
    bad = []
    if any(v is None for v in measures) or not all(0 <= v <= 1 for v in measures[:2] if v is not None) or (
            measures[2] is not None and measures[2] <= 0):
        bad.append("checked sans précision, rappel et taille d'échantillon valides")
    return bad + [f"{c['slug']}: {k} absent" for c in cards for k in TOPIC_FIELDS if c.get(k) is None]


def verify(name: str, body: bytes) -> list[Result]:
    """Every check on the bytes to be written or published."""
    out: list[Result] = [(f"pages:{name}:taille", len(body) <= MAX_BYTES, f"{len(body)} octets (maximum {MAX_BYTES})")]
    try:
        doc = json.loads(body)
        page = MODELS[name].model_validate(doc)
    except ValueError as exc:
        return [*out, (f"pages:{name}:contrat", False, str(exc)[:300])]
    out.append((f"pages:{name}:contrat", page.version == m.PAGES_VERSION, f"contract/pages.ts v{m.PAGES_VERSION}"))
    # Everything but what is quoted from the press (titles, their links) and official links.
    quoted = ("url", "title") if name == "medias" else ("url",)
    ours = list(_strings(doc, quoted))
    bad = [t for t in _strings(doc, quoted + ("object",)) if FORBIDDEN_WORDS.search(t)]  # « object » is quoted too
    out.append((f"pages:{name}:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {len(bad)} texte(s)"))
    if name == "radar":
        who = detector()
        named = sum(who.reason(t) is not None for t in ours)
        out.append((f"pages:{name}:personnes", named == 0, f"{named} texte(s) pouvant nommer une personne"))
        d = page.decisions
        sums = (d.total == len(d.rows) == sum(y.total for y in d.byYear) == sum(k.count for k in d.byKind)
                == sum(v.count for v in d.votes) == sum(b.count for b in d.byBody))
        out.append((f"pages:{name}:comptes", d.total > 0 and sums and page.holdings.premises
                    == sum(x.premises for x in page.holdings.byKind) > 0,
                    f"{d.total} décisions, {page.holdings.premises} locaux"))
    else:
        text = f" {plain(' '.join(ours))} "
        named = sum(f" {n} " in text for n in _owner_names())
        out.append((f"pages:{name}:personnes", named == 0, f"{named} propriétaire(s) personne physique hors titres cités"))
        total = sum(b.articles for b in page.spread.buckets)
        shown = page.topics.published
        out.append((f"pages:{name}:comptes", page.spread.articles > 0 and total == (page.spread.articles if shown else 0) and len(page.topics.items) <= page.topics.total,
                    f"{page.spread.articles} articles, {page.topics.total} sujets, {page.factChecks.total} vérifications"))
        closed = access_problems(page)
        out.append((f"pages:{name}:acces", not closed,
                    f"{sum(c.access == 'ouvert' for c in page.outlets or [])} médias ouverts, rien des autres" if not closed
                    else "; ".join(closed[:5])))
        problems = outlet_problems(page) + coverage_problems(doc)
        out.append((f"pages:{name}:fiches", not problems,
                    f"{len(page.outlets or [])} médias" if not problems else "; ".join(problems[:5])))
    return out


def run(only: str | None = None, dest: Path | None = None) -> list[Result]:
    """Build, check and write each page on its own: a failing one is not written, the other still is."""
    results: list[Result] = []
    for name in [only] if only else list(FILES):
        try:
            body = dump(build_radar() if name == "radar" else build_medias())
        except (OSError, ValueError, KeyError) as exc:
            results.append((f"pages:{name}:construction", False, f"{type(exc).__name__}: {str(exc)[:300]}"))
            continue
        checks = verify(name, body)
        results += checks
        if all(ok for _, ok, _ in checks):
            path = (dest or DIR) / f"{name}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
    return results
