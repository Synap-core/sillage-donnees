"""`sillage votes`: how each group of the National Assembly voted → out/pages/votes.json + votes/ballots-NNN.json.

Reads the two snapshots `an-scrutins` (public ballots, XVIIe législature) and `an-acteurs` (official names and dates of
the groups), one archive entry at a time: nothing is unzipped to disk. Only per-group counts are kept; the lists of
members who voted are never read into the output, and the names of deputies are removed from titles. Nothing here
scores, ranks or orders groups by anything but their name. The page is written only if every check passes.
"""

from __future__ import annotations

import json
import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from . import models_votes as m
from .config import OUT
from .models_pages import PageSource
from .personnes import CIVILITY
from .snapshot import require
from .manifest import load_sources

DIR = OUT / "pages"
FILE = DIR / "votes.json"
SHARD_DIR = DIR / "votes"
MAX_BYTES = 1_500_000
SHARD_SIZE = 500  # ballots per shard
MAX_SEATS = 577  # seats of the National Assembly
MIN_SEATED = 500  # a ballot where the groups together hold fewer seats is not credible
BAD_GROUP = "PO0"  # a placeholder the source writes in place of the group reference in a few ballots
KNOWN_NOTVOTING_GAP = {1}  # ballot n° 1: the groups add up to 21 non-voters, the ballot says 10 (source, as published)
SCRUTIN_URL = "https://www.assemblee-nationale.fr/dyn/17/scrutins/{n}"
Result = tuple[str, bool, str]

KINDS = {"text": "Ensemble d'un texte", "article": "Article ou partie d'un texte", "amendment": "Amendement ou sous-amendement",
         "motion": "Motion (rejet préalable, censure, renvoi en commission...)", "other": "Autre scrutin"}
SCOPES = {"all": "Tous les scrutins publics", "texts": "Votes sur l'ensemble d'un texte seulement"}
RESULTS = {"adopté": "adopted", "rejeté": "rejected"}
POSITIONS = {"pour": "for", "contre": "against", "abstention": "abstention"}


def position_of(g: dict) -> str | None:
    """The option with the most votes inside the group; None when no vote was cast or two options tie.

    Sillage reads the four counts, not the `positionMajoritaire` the source publishes: that field contradicts the
    counts of the same group in about 3 % of cases and says « pour » for groups that cast no vote at all.
    """
    counts = {"for": g["for"], "against": g["against"], "abstention": g["abstention"]}
    top = max(counts.values())
    leaders = [k for k, v in counts.items() if v == top]
    return leaders[0] if top and len(leaders) == 1 else None


def plain(s: str) -> str:
    return unicodedata.normalize("NFKD", s.casefold()).encode("ascii", "ignore").decode()


# ─── Titles ────────────────────────────────────────────────────────────────────

_PARTICLE = r"(?:(?:d[eu]s?|d['’]|l[ae]|l['’]|von|van|el|al)\s*)*"
_NAME = _PARTICLE + r"[A-ZÀ-Þ][^\s,.;:()]*"
_FIRST = rf"(?:[a-zà-ÿ]+-[A-ZÀ-Þ][^\s,.;:()]*|{_NAME})"  # « jean-Philippe » is a typo of the source
_OFFICE = r"le\s+(?:Premier\s+ministre|rapporteur|président)"
_BARE = rf"{_FIRST}(?:\s+{_NAME})*"  # the rest of a list: « MM. Julien Dive, Laurent Wauquiez et Paul Christophe »
_PERSON = rf"(?i:MM?\.\s*|MM?\s+|Mmes?\s+|Mlle\s+)(?:{_OFFICE}|{_BARE})"
_SEP = r"(?:\s*,\s*|\s+et\s+)"
_PEOPLE = rf"{_PERSON}(?:{_SEP}(?:{_PERSON}|{_BARE}))*"
_COLLEAGUES = r"(?:\s+et\s+(?:\d+\s+députés?|plusieurs\s+de\s+(?:ses|leurs)\s+collègues|\d+\s+de\s+(?:ses|leurs)\s+collègues))?"
_CLAUSE = re.compile(rf",?\s*(?:déposée|formulée|présentée)\s+par\s+{_PEOPLE}{_COLLEAGUES},?")
_AUTHOR = re.compile(rf"(?:\s+(?:de|du|des|par))?\s+{_PEOPLE}{_COLLEAGUES}")
# « l'amendement n° 12 de Dupont à ... » : the source sometimes gives the surname without a civility.
_BARE_AUTHOR = re.compile(rf"(?<=n° \d)(\S*(?: \(rect\.\)| rectifié)?)\s+des?\s+{_BARE}{_COLLEAGUES}")


def mask_names(title: str) -> str:
    """The title as published, without the deputies who signed the amendment or the motion."""
    t = _CLAUSE.sub("", title)
    t = _AUTHOR.sub("", t)
    t = _BARE_AUTHOR.sub(r"\1", t)
    return " ".join(t.split())


def classify(title: str) -> tuple[str, bool]:
    """(kind, is a motion of censure): the first rule that matches. Rules read the shape of the official title."""
    t = plain(title.replace("’", "'")).strip()
    if t.startswith("la motion"):
        return "motion", t.startswith("la motion de censure")
    if re.match(r"l'am[a-z]*ment|l'sous-amendement|le sous-amendement|les amendements", t):
        return "amendment", False
    if t.startswith("l'ensemble") or t.startswith("la proposition de resolution") or t.startswith("le projet de loi"):
        return "text", False
    if re.match(r"l'a(?:r)?ticle|la (?:premiere|deuxieme|troisieme|seconde) partie|le titre|le chapitre", t):
        return "article", False
    return "other", False


# ─── Reading the two archives ──────────────────────────────────────────────────

def read_reference(zip_path: Path) -> dict[str, dict]:
    """The groups of the XVIIe législature in the referential: {id: name, short name, official first and last day}."""
    out = {}
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if "/organe/" not in n or not n.endswith(".json"):
                continue
            o = json.loads(z.read(n))["organe"]
            if o.get("codeType") != "GP" or o.get("legislature") != "17":
                continue
            life = o.get("viMoDe") or {}
            out[o["uid"]] = {"id": o["uid"], "name": o["libelle"], "short": o.get("libelleAbrev") or o.get("libelleAbrege") or o["libelle"],
                             "from": life.get("dateDebut"), "to": life.get("dateFin")}
    return out


def _int(v) -> int:
    return int(v or 0)


def read_ballots(zip_path: Path):
    """One dict per ballot, only the fields kept; the nominal lists (who voted what) are dropped on the spot."""
    with zipfile.ZipFile(zip_path) as z:
        for n in z.namelist():
            if not n.endswith(".json"):
                continue
            s = json.loads(z.read(n))["scrutin"]
            dossier = (s.get("objet") or {}).get("dossierLegislatif")
            dossier = dossier if isinstance(dossier, dict) else None
            dec = s["syntheseVote"]["decompte"]
            groups = []
            for g in (s.get("ventilationVotes") or {}).get("organe", {}).get("groupes", {}).get("groupe") or []:
                v, d = g["vote"], g["vote"]["decompteVoix"]
                groups.append({"id": g["organeRef"], "seats": _int(g["nombreMembresGroupe"]), "for": _int(d["pour"]),
                               "against": _int(d["contre"]), "abstention": _int(d["abstentions"]),
                               "notVoting": _int(d["nonVotants"]), "position": v["positionMajoritaire"]})
            yield {"number": int(s["numero"]), "date": s["dateScrutin"], "title": " ".join(s["titre"].split()),
                   "type": s["typeVote"]["codeTypeVote"], "sort": s["sort"]["code"],
                   "dossier": (dossier["dossierRef"], " ".join(dossier["libelle"].split())) if dossier else None,
                   "total": {"for": _int(dec["pour"]), "against": _int(dec["contre"]), "abstention": _int(dec["abstentions"]),
                             "notVoting": _int(dec["nonVotants"])}, "groups": groups}


# ─── Building ──────────────────────────────────────────────────────────────────

def _source(sid: str, man) -> PageSource:
    s = load_sources()[sid]
    return PageSource(id=sid, label=s.name, publisher=s.publisher, date=str(man.lastUpdated or man.fetchedAt)[:10],
                      url=s.url, licence=s.licence)


def _share(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def build(raw: list[dict], reference: dict[str, dict], sources: list[PageSource], stamp: str) -> tuple[dict, list[dict], list[Result]]:
    """(main document, shard documents, checks on the raw data). Nothing is written."""
    checks: list[Result] = []
    raw = sorted(raw, key=lambda b: b["number"])
    seen = Counter(b["number"] for b in raw)
    checks.append(("votes:numeros", all(c == 1 for c in seen.values()), f"{len(raw)} scrutins, {sum(c > 1 for c in seen.values())} numéro(s) en double"))

    ballots, problems = [], defaultdict(list)
    unknown, outside, kinds_seen = Counter(), Counter(), Counter()
    for b in raw:
        kind, censure = classify(b["title"])
        kinds_seen[kind] += 1
        if b["sort"] not in RESULTS:
            problems["résultat inconnu"].append(b["number"])
        if b["type"] == "MOC" and not censure:
            problems["motion de censure non reconnue"].append(b["number"])
        gs = b["groups"]
        usable = bool(gs) and all(g["id"] != BAD_GROUP for g in gs)
        if usable:
            for g in gs:
                if g["id"] not in reference:
                    unknown[g["id"]] += 1
                else:
                    life = reference[g["id"]]
                    if (life["from"] and b["date"] < life["from"]) or (life["to"] and b["date"] > life["to"]):
                        outside[g["id"]] += 1
            tot = {k: sum(g[k] for g in gs) for k in ("for", "against", "abstention", "notVoting")}
            if any(tot[k] != b["total"][k] for k in ("for", "against", "abstention")):
                problems["groupes ≠ total (pour, contre, abstention)"].append(b["number"])
            if tot["notVoting"] != b["total"]["notVoting"] and b["number"] not in KNOWN_NOTVOTING_GAP:
                problems["groupes ≠ total (non-votants)"].append(b["number"])
            seated = sum(g["seats"] for g in gs)
            if not MIN_SEATED <= seated <= MAX_SEATS or any(not 1 <= g["seats"] <= MAX_SEATS for g in gs):
                problems["effectifs implausibles"].append(b["number"])
            if any(g["position"] not in POSITIONS for g in gs):
                problems["position inconnue"].append(b["number"])
            if len({g["id"] for g in gs}) != len(gs):
                problems["groupe en double"].append(b["number"])
        ballots.append((b, kind, censure, usable))
    checks.append(("votes:groupes-connus", not unknown, f"groupes inconnus du référentiel : {dict(unknown)}" if unknown else "tous les groupes sont au référentiel"))
    checks.append(("votes:groupes-dates", not outside, f"{sum(outside.values())} scrutin(s) hors des dates officielles du groupe" if outside else "chaque groupe vote dans ses dates officielles"))
    for name, nums in sorted(problems.items()):
        checks.append((f"votes:{name}", False, f"{len(nums)} scrutin(s), par exemple {nums[:5]}"))
    if not problems:
        checks.append(("votes:totaux", True, "pour, contre, abstention de chaque scrutin = somme des groupes ; effectifs plausibles"))
    checks.append(("votes:une-nature", sum(kinds_seen.values()) == len(raw) and set(kinds_seen) <= set(KINDS), f"{dict(kinds_seen)}"))

    docs, subjects, labels, seats_of, published_gap, hard_gap, entries = [], {}, defaultdict(set), {}, 0, 0, 0
    for b, kind, censure, usable in ballots:
        ref = b["dossier"][0] if b["dossier"] else None
        if b["dossier"]:
            labels[ref].add(b["dossier"][1])
        if usable:
            seats_of[b["number"]] = {g["id"]: g["seats"] for g in b["groups"]}
        docs.append({
            "number": b["number"], "date": b["date"], "title": mask_names(b["title"]), "kind": kind, "censure": censure,
            "result": RESULTS.get(b["sort"], "rejected"), "url": SCRUTIN_URL.format(n=b["number"]), "subject": ref,
            "total": b["total"],
            "groups": [[g["id"], g["for"], g["against"], g["abstention"], g["notVoting"], position_of(g)]
                       for g in b["groups"]] if usable else None})
        if usable:
            published_gap += sum(position_of(g) != POSITIONS.get(g["position"]) for g in b["groups"])
            hard_gap += sum(position_of(g) not in (None, POSITIONS.get(g["position"])) for g in b["groups"])
            entries += len(b["groups"])
    checks.append(("votes:position-publiee", True, f"{published_gap} positions de groupe sur {entries} ({100 * published_gap / entries:.1f} %) "
                   f"diffèrent de la position publiée par la source (dont {hard_gap} contradictions franches) : Sillage lit le décompte"))
    many = {r: sorted(v) for r, v in labels.items() if len(v) > 1}
    checks.append(("votes:sujets-un-libelle", not many, f"{len(many)} dossier(s) à plusieurs libellés" if many else "un libellé par dossier"))
    for r, v in labels.items():
        subjects[r] = mask_names(sorted(v)[0])

    # Groups: only those with a ballot, by official name (accents and case ignored), never merged.
    present = sorted({g[0] for d in docs for g in d["groups"] or [] if g[0] in reference}, key=lambda i: (plain(reference[i]["name"]), i))
    positions, first, final = defaultdict(int), {}, {}
    for d in docs:
        for gid, *_ in d["groups"] or []:
            positions[gid] += 1
            first.setdefault(gid, d["date"])
            final[gid] = d["date"]
    seat_rows = defaultdict(lambda: defaultdict(list))  # group -> month -> [(ballot number, seats)]
    for d in docs:
        for gid, seats in seats_of.get(d["number"], {}).items():
            seat_rows[gid][d["date"][:7]].append((d["number"], seats))
    groups = []
    for gid in present:
        ref = reference[gid]
        series = [{"month": mo, "seats": max(rows)[1], "min": min(s for _, s in rows), "max": max(s for _, s in rows)}
                  for mo, rows in sorted(seat_rows[gid].items())]
        groups.append({"id": gid, "name": ref["name"], "shortName": ref["short"], "from": ref["from"], "to": ref["to"],
                       "firstBallot": first[gid], "lastBallot": final[gid], "ballots": positions[gid],
                       "unaffiliated": plain(ref["name"]).startswith("non inscrit"), "seats": series})

    # Agreement: pairs of political groups, on the ballots where both have a position.
    order = [g["id"] for g in groups if not g["unaffiliated"]]
    agreement = []
    positions_of = {d["number"]: {g[0]: g[5] for g in d["groups"]} for d in docs if d["groups"]}
    for scope in SCOPES:
        inside = [d for d in docs if d["groups"] and (scope == "all" or d["kind"] == "text")]
        pairs = []
        for i, a in enumerate(order):
            for b in order[i + 1:]:
                same = both = 0
                for pos in (positions_of[d["number"]] for d in inside):
                    if pos.get(a) and pos.get(b):
                        both += 1
                        same += pos[a] == pos[b]
                pairs.append({"a": a, "b": b, "same": same, "both": both, "share": _share(same, both)})
        agreement.append({"scope": scope, "label": SCOPES[scope], "ballots": len(inside), "pairs": pairs})

    turnout = []
    for scope in SCOPES:
        inside = [d for d in docs if d["groups"] and (scope == "all" or d["kind"] == "text")]
        cast, seats, n = Counter(), Counter(), Counter()
        for d in inside:
            for gid, f, c, a, nv, pos in d["groups"]:
                cast[gid] += f + c + a
                seats[gid] += seats_of[d["number"]][gid]
                n[gid] += 1
        turnout.append({"scope": scope, "label": SCOPES[scope], "groups": [
            {"group": g["id"], "ballots": n[g["id"]], "cast": cast[g["id"]], "seats": seats[g["id"]],
             "share": round(cast[g["id"]] / seats[g["id"]], 4)} for g in groups if n[g["id"]]]})

    by_kind = Counter(d["kind"] for d in docs)
    by_month: dict[str, Counter] = defaultdict(Counter)
    for d in docs:
        by_month[d["date"][:7]][d["kind"]] += 1
    linked = [d for d in docs if d["subject"]]
    unlinked = Counter(d["kind"] for d in docs if not d["subject"])
    per_subject, texts = Counter(d["subject"] for d in linked), Counter(d["subject"] for d in linked if d["kind"] == "text")
    detail = sum(d["groups"] is not None for d in docs)
    shards = [docs[i:i + SHARD_SIZE] for i in range(0, len(docs), SHARD_SIZE)]
    shard_index = [{"file": f"votes/ballots-{i + 1:03d}.json", "fromNumber": s[0]["number"], "toNumber": s[-1]["number"],
                    "from": min(d["date"] for d in s), "to": max(d["date"] for d in s), "count": len(s)} for i, s in enumerate(shards)]
    kind_counts = lambda c: [{"kind": k, "label": label, "count": c[k]} for k, label in KINDS.items() if c[k]]  # noqa: E731
    unlinked_pct = round(100 * sum(unlinked.values()) / len(docs))
    nothing = [d["number"] for d in docs if d["groups"] is None]
    main = {
        "version": m.VOTES_VERSION, "generatedAt": stamp, "sources": [s.model_dump(mode="json") for s in sources],
        "from": docs[0]["date"], "to": max(d["date"] for d in docs), "groups": groups,
        "ballots": {"total": len(docs), "censure": sum(d["censure"] for d in docs), "byKind": kind_counts(by_kind),
                    "byMonth": [{"month": mo, "total": sum(c.values()),
                                 "kinds": [{"kind": k, "count": c[k]} for k in KINDS if c[k]]} for mo, c in sorted(by_month.items())],
                    "groupDetail": {"known": detail, "total": len(docs)},
                    "key": [d for d in docs if d["kind"] == "text" or d["censure"]], "shards": shard_index},
        "subjects": {"coverage": {"known": len(linked), "total": len(docs)}, "unlinked": kind_counts(unlinked),
                     "items": [{"id": r, "label": subjects[r], "ballots": per_subject[r], "texts": texts[r]}
                               for r in sorted(per_subject, key=lambda r: (plain(subjects[r]), r))]},
        "agreement": agreement, "turnout": turnout,
        "limits": limits(len(docs), docs[0]["date"], max(d["date"] for d in docs), unlinked_pct, nothing, groups, round(100 * published_gap / entries), round(100 * hard_gap / entries, 1)),
    }
    shard_docs = [{"version": m.VOTES_VERSION, "generatedAt": stamp, "ballots": s} for s in shards]
    return main, shard_docs, checks


MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def fr_date(day: str) -> str:
    y, mo, d = day.split("-")
    return f"{int(d)}{'er' if d == '01' else ''} {MONTHS[int(mo) - 1]} {y}"


def limits(total: int, start: str, end: str, unlinked_pct: int, nothing: list[int], groups: list[dict], gap_pct: int, hard_pct: float) -> list[str]:
    twin = sorted({g["shortName"] for g in groups if sum(x["shortName"] == g["shortName"] for x in groups) > 1})
    out = [
        f"Seuls les scrutins publics sont comptés : {total} scrutins du {fr_date(start)} au {fr_date(end)}. La plupart des amendements sont "
        "votés à main levée, sans décompte ni position de groupe publiés : ils manquent ici, sans que rien ne dise s'ils "
        "auraient été votés autrement.",
        "Beaucoup de scrutins publics ont lieu avec peu de députés présents : un groupe peut peser très peu sur un scrutin. "
        "La participation d'un groupe est la part de ses membres qui ont voté (pour, contre ou abstention). Elle ne dit pas "
        "qui était absent ni pourquoi : un député peut être en commission, en circonscription ou avoir donné procuration.",
        "Les « non-votants » sont des membres présents qui n'ont pas pris part au vote (la présidence de séance, par exemple). "
        "Les absents ne sont dans aucun des quatre chiffres.",
        "La position d'un groupe est le choix (pour, contre, abstention) qui a reçu le plus de voix dans le groupe. Elle n'est pas "
        "donnée quand aucune voix n'est exprimée ou en cas d'égalité. Elle cache les divisions internes : lisez les quatre chiffres "
        f"du groupe. Sillage la lit sur le décompte, pas sur le champ « position majoritaire » de la source : celui-ci diffère du décompte "
        f"dans environ {gap_pct} % des cas (égalité, groupe sans aucune voix, ou {str(hard_pct).replace(".", ",")} % de contradictions franches).",
        "L'accord entre deux groupes est un fait sur des scrutins (même position, quand les deux en ont une), pas sur des idées : deux "
        "groupes peuvent voter pareil pour des raisons opposées, et voter autrement sur un texte qu'ils soutiennent par "
        "ailleurs. Tous les scrutins comptent pareil, un amendement comme un texte entier, et un petit groupe comme un "
        "grand. Le nombre de scrutins derrière chaque part est toujours donné ; une part sur peu de scrutins ne dit presque rien.",
        "Les groupes changent au fil de la législature : chacun garde son identifiant, son nom officiel et ses dates, et deux "
        "groupes ne sont jamais fusionnés" + (f" (deux groupes portent le sigle {', '.join(twin)} : ce sont deux groupes distincts)." if twin else "."),
        "Les non-inscrits ne forment pas un groupe politique : leur « position majoritaire » n'a pas de sens commun et ils sont "
        "laissés hors du tableau d'accords.",
        f"Le sujet d'un scrutin n'est donné que lorsque l'Assemblée le rattache à un dossier législatif : {unlinked_pct} % des "
        "scrutins ne le sont pas (« non rattaché »). Aucun sujet n'est déduit des mots du titre.",
        "Dans les titres, les noms des députés auteurs d'un amendement ou d'une motion sont retirés ; aucun député n'est nommé.",
    ]
    if nothing:
        out.append(f"Pour {len(nothing)} scrutin(s) (par exemple le n° {nothing[0]}), la source ne donne pas de référence de groupe "
                   "utilisable : seuls les totaux du scrutin sont publiés, ils ne comptent ni dans les accords ni dans la participation.")
    out.append("Sillage ne note ni ne classe personne : les groupes et les paires sont dans l'ordre alphabétique du nom officiel.")
    return out


# ─── Checks, writing ───────────────────────────────────────────────────────────

_LEFT_AUTHOR = re.compile(r"n° \d+\S* (?:\(rect\.\) )?des? [A-ZÀ-Þ]")  # « n° 12 de Dupont » : an author left in
_SOFT = re.compile(r"\b(?:score|classement|loyaut\w*|fid[ée]lit\w*|gauche|droite)\b", re.I)


def _texts(doc, skip=()):  # every string of a document, but under the skipped keys
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k not in skip:
                yield from _texts(v, skip)
    elif isinstance(doc, list):
        for v in doc:
            yield from _texts(v, skip)
    elif isinstance(doc, str):
        yield doc


def dump(doc: dict) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def verify(main: bytes, shards: dict[str, bytes], previous: int | None = None) -> list[Result]:
    """Every check on the bytes to be written or published. `previous`: ballots of the last run."""
    out: list[Result] = []
    sizes = {"votes.json": len(main)} | {k: len(v) for k, v in shards.items()}
    big = [f"{k} {n}" for k, n in sizes.items() if n > MAX_BYTES]
    out.append(("votes:taille", not big, f"{len(sizes)} fichier(s), le plus gros {max(sizes.values())} octets (maximum {MAX_BYTES})"))
    try:
        doc = json.loads(main)
        page = m.VotesPage.model_validate(doc)
        parts = {k: m.VotesShard.model_validate(json.loads(v)) for k, v in shards.items()}
    except ValueError as exc:
        return [*out, ("votes:contrat", False, str(exc)[:300])]
    out.append(("votes:contrat", page.version == m.VOTES_VERSION, f"contract/votes.ts v{m.VOTES_VERSION}"))
    all_ballots = [b for k in sorted(parts) for b in parts[k].ballots]
    b = page.ballots
    listed = [s.file for s in b.shards]
    ok = (listed == sorted(shards) and b.total == len(all_ballots) == sum(s.count for s in b.shards) == sum(k.count for k in b.byKind)
          == sum(x.total for x in b.byMonth) == b.groupDetail.total == page.subjects.coverage.total
          and [x.number for x in all_ballots] == sorted({x.number for x in all_ballots}))
    out.append(("votes:comptes", ok, f"{b.total} scrutins en {len(listed)} fichier(s)"))
    ids = {g.id for g in page.groups}
    names = [g.name for g in page.groups]
    out.append(("votes:ordre-alphabetique", [plain(n) for n in names] == sorted(plain(n) for n in names) and len(ids) == len(names),
                f"{len(ids)} groupes"))
    sums, seats_ok, known_kind = True, True, True
    for x in all_ballots:
        if x.groups is None:
            continue
        gs = {g[0] for g in x.groups}
        if not gs <= ids:
            known_kind = False
        t = x.total
        sums &= (sum(g[1] for g in x.groups), sum(g[2] for g in x.groups), sum(g[3] for g in x.groups)) == (t.for_, t.against, t.abstention)
    out.append(("votes:groupes-connus-et-totaux", known_kind and sums, "chaque groupe est dans la liste ; les groupes font le total"))
    for g in page.groups:
        seats_ok &= bool(g.seats) and all(1 <= s.min <= s.seats <= s.max <= MAX_SEATS for s in g.seats)
    out.append(("votes:effectifs", seats_ok, "effectifs entre 1 et 577"))
    with_detail = sum(x.groups is not None for x in all_ballots)
    out.append(("votes:detail", with_detail == b.groupDetail.known, f"{with_detail} scrutins avec détail par groupe"))
    sub_ids = {s.id for s in page.subjects.items}
    linked = sum(x.subject is not None for x in all_ballots)
    out.append(("votes:sujets", {x.subject for x in all_ballots if x.subject} == sub_ids and linked == page.subjects.coverage.known
                and page.subjects.coverage.known + sum(k.count for k in page.subjects.unlinked) == b.total,
                f"{linked} rattachés, {b.total - linked} non rattachés"))
    keys = {x.number for x in b.key}
    out.append(("votes:cles", keys == {x.number for x in all_ballots if x.kind == "text" or x.censure} and all(
        x.kind == "motion" for x in all_ballots if x.censure), f"{len(keys)} scrutins sur un texte entier ou motions de censure"))
    pairs_ok = all(p.same <= p.both and (p.share is None) == (p.both == 0) for s in page.agreement for p in s.pairs)
    by_name = {g.id: i for i, g in enumerate(page.groups)}
    ordered = all([(by_name[p.a], by_name[p.b]) for p in s.pairs] == sorted((by_name[p.a], by_name[p.b]) for p in s.pairs) for s in page.agreement)
    out.append(("votes:accords", pairs_ok and ordered, f"{len(page.agreement[0].pairs)} paires, ordre alphabétique, jamais triées par valeur"))
    ours = list(_texts(doc["limits"])) + [k["label"] for k in doc["ballots"]["byKind"]] + [s["label"] for s in doc["agreement"]]
    out.append(("votes:vocabulaire", not any(_SOFT.search(t) for t in ours), "ni note, ni classement, ni gauche/droite dans nos textes"))
    named = [t for body in (main, *shards.values()) for t in _texts(json.loads(body), ("url",)) if CIVILITY.search(t) or _LEFT_AUTHOR.search(t)]
    out.append(("votes:personnes", not named, f"{len(named)} texte(s) avec une civilité" if named else "aucun député nommé"))
    forbidden = [k for body in (main, *shards.values()) for k in re.findall(r'"(acteurRef|mandatRef|votant\w*)"', body.decode())]
    out.append(("votes:pas-de-liste-nominative", not forbidden, "aucune liste de votants"))
    out.append(("votes:pas-moins-que-la-derniere-fois", previous is None or b.total >= previous,
                f"{b.total} scrutins (dernier passage : {previous if previous is not None else 'aucun'})"))
    return out


def previous_total(path: Path = FILE) -> int | None:
    try:
        return json.loads(path.read_bytes())["ballots"]["total"]
    except (OSError, ValueError, KeyError):
        return None


def read_files(root: Path | None = None) -> tuple[bytes, dict[str, bytes]] | None:
    """The written page: (votes.json, {shard path: bytes}), or None if there is none."""
    root = root or DIR
    if not (root / "votes.json").exists():
        return None
    main = (root / "votes.json").read_bytes()
    files = [s["file"] for s in json.loads(main)["ballots"]["shards"]]
    return main, {f: (root / f).read_bytes() for f in files}


def build_files(dest: Path | None = None) -> tuple[bytes, dict[str, bytes], list[Result]]:
    scrutins, sman = require("an-scrutins")
    acteurs, aman = require("an-acteurs")
    reference = read_reference(acteurs)
    raw = list(read_ballots(scrutins))
    stamp = max(str(sman.fetchedAt), str(aman.fetchedAt)).replace("+00:00", "Z")
    main, shard_docs, checks = build(raw, reference, [_source("an-scrutins", sman), _source("an-acteurs", aman)], stamp)
    shards = {s["file"]: dump(d) for s, d in zip(main["ballots"]["shards"], shard_docs)}
    return dump(main), shards, checks


def run(dest: Path | None = None) -> list[Result]:
    """Build, check and write the page: nothing is written if a check fails."""
    root = dest or DIR
    try:
        main, shards, results = build_files()
    except (OSError, ValueError, KeyError, FileNotFoundError) as exc:
        return [("votes:construction", False, f"{type(exc).__name__}: {str(exc)[:300]}")]
    results += verify(main, shards, previous_total(root / "votes.json"))
    if all(ok for _, ok, _ in results):
        (root / "votes").mkdir(parents=True, exist_ok=True)
        for old in (root / "votes").glob("ballots-*.json"):
            old.unlink()
        for name, body in shards.items():
            (root / name).write_bytes(body)
        (root / "votes.json").write_bytes(main)
    return results
