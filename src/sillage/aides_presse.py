"""`sillage aides-presse`: public aid to the press by title and group → out/pages/aides-presse.json (contract/aides-presse.ts).

Sources: the Ministry of Culture's two files (Licence Ouverte), read from the latest snapshots, nothing downloaded.
A pure derivation: it adds, splits, divides (aid per copy) and matches names to the followed outlets; it never scores or
ranks. The file is written only if every check passes; a doubtful name (could name a person) is withheld and listed in
out/pages/aides-presse-a-verifier.json for a human.
"""

from __future__ import annotations

import csv
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from . import models_aides as m
from . import sobre
from .check import FORBIDDEN_WORDS
from .config import ROOT
from .manifest import load_sources
from .medias import flux
from .medias.ownership import norm
from .models_pages import Coverage
from .pages import DIR, _stamp, _strings, _source
from .personnes import Detector, first_names, plain
from .snapshot import latest, require

SRC_TITLES, SRC_GROUPS = "aides-presse-titres", "aides-presse-groupes"
FILE = DIR / "aides-presse.json"
REVIEW = DIR / "aides-presse-a-verifier.json"
ALLOWED = ROOT / "curated" / "aides-presse-noms-verifies.yaml"
MAX_BYTES = 1_500_000
Result = tuple[str, bool, str]

ROW_TOLERANCE = 1.0  # the source rounds each amount to the euro: a row's parts may miss its total by 1 €
NATIONAL_TOLERANCE = 10.0
MAX_ROW_TOTAL = 100_000_000  # the largest published row is 20 M€ (2023)
MAX_NATIONAL = 1_000_000_000
MAX_CIRCULATION = 1_000_000_000  # copies a year
MAX_PER_COPY = 100.0  # € per copy; the largest published is 1.25
PER_COPY_DIGITS = 6
RANKING = re.compile(r"\b(classements?|class[eé]e?s?|palmar[eè]s|top|meilleur\w*|pire\w*|champion\w*|podium|"
                     r"plus aid[eé]\w*|moins aid[eé]\w*|rang)\b", re.I)
QUOTED = ("name", "otherNames", "group", "title")  # names as the sources write them, in every file

# kind, label, source column (titles file), counted by the source as a direct aid
KINDS = [
    ("pluralism", "Aide au pluralisme", "Dont aides au pluralisme (aides directes) (en €)", True),
    ("carried-copy", "Aide à l'exemplaire porté (aide au portage avant 2023)",
     "Dont aide à l'exemplaire porté (aide au portage avant 2023) (aides directes) (en €)", True),
    ("posted-copy", "Aide à l'exemplaire posté", "Dont aide à l'exemplaire posté (aides directes) (en €)", True),
    ("fsdp", "Fonds stratégique pour le développement de la presse (FSDP)", "Dont FSDP (aides directes) (en €)", True),
    ("fseip", "Fonds de soutien à l'émergence et à l'innovation dans la presse (FSEIP)",
     "Dont FSEIP (aides directes) (en €)", True),
    ("distribution", "Aide à la distribution (aide filière)", "Aide filière (aide à la distribution) (2) (en €)", False),
    ("paper-exceptional", "Aide exceptionnelle papier", "Aide exceptionnelle papier (3) (en €)", False),
    ("social-modernisation", "Aide à la modernisation sociale", "Aide à la modernisation sociale (4) (en €)", False),
    ("publishers-exceptional", "Aide exceptionnelle au bénéfice de certains éditeurs de presse",
     "Aide exceptionnelle au bénéfice de certains éditeurs de presse (5) (en €)", False),
    ("overseas-exceptional", "Aide exceptionnelle au bénéfice des titres de presse ultra-marins",
     "Aide exceptionnelle au bénéfice des titres de presse ultra-marins (6) (en €)", False),
]
C_ID, C_NAME, C_DIRECT = "identifiant", "Bénéficiaires", "Aides directes (1) (en €)"
C_TOTAL = "Total des aides individuelles (1) + (2) + (3) + (4) + (5) + (6) (en €)"
C_CIRC, C_PER_COPY = "Diffusion annuelle (en exemplaires)", "Aide par exemplaire (en €)"
C_GROUP, C_YEAR = "Groupes ou sociétés de presse d'appartenance", "Année"
G_NAME, G_DIRECT, G_DIST, G_THIRD = "Groupe ou société de presse", "Aides directes (1) (en €)", \
    "Aide filière (aide à la distribution) (2) (en €)", "Aide aux tiers (modernisation sociale) (3) (en €)"
G_TOTAL, G_YEAR = "Total des aides (1) + (2) + (3) (en €)", "Année"

# A title matches an outlet by exact normalised name (see `outlet_key`). Each alias below is a name the source writes
# differently for the same title; it is listed in the file with its reason.
ALIASES = {
    "dna": ("LES DERNIERES NOUVELLES D'ALSACE / Dna.fr",
            "Le panel écrit le titre sans l'article « Les » ; la source l'écrit avec, suivi de son site."),
    "causeur": ("CAUSEUR MAGAZINE", "La source ajoute le mot « magazine » au nom du titre ; c'est le même titre."),
    "atlantico": ("atlantico.fr", "La source nomme ce titre en ligne par son adresse, sans autre nom."),
}


def outlet_key(name: str) -> str:
    """The normalised name of a title: what comes before « / » (the source writes « TITLE / site »), without accents,
    capitals, spaces or signs."""
    return norm(name.split(" / ")[0])


def clean(text: str) -> str:
    return " ".join(text.split())


# ─── Reading ───────────────────────────────────────────────────────────────────

def read_table(path: Path, expected: list[str]) -> list[dict[str, str]]:
    """Rows keyed by column name, or ValueError when the columns are not the expected ones, in order."""
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh, delimiter=";")
        header = [clean(c) for c in next(reader, [])]
        if header != expected:
            gone, new = [c for c in expected if c not in header], [c for c in header if c not in expected]
            raise ValueError(f"colonnes changées : absentes {gone}, nouvelles {new}" if gone or new
                             else f"colonnes dans un autre ordre : {header}")
        rows = []
        for n, r in enumerate(reader, start=2):
            if len(r) != len(header):
                raise ValueError(f"ligne {n} : {len(r)} colonnes au lieu de {len(header)}")
            rows.append(dict(zip(header, r)))
    return rows


def amount(raw: str, where: str, cents: bool = True) -> float | None:
    """A published amount: empty is None; anything else must be a finite number (a word such as « N.c. » stops the run).
    Euros are kept to the cent; `cents=False` keeps a ratio as written."""
    v = raw.strip()
    if not v:
        return None
    try:
        x = float(v)
    except ValueError:
        raise ValueError(f"{where} : montant illisible {raw!r}") from None
    if not math.isfinite(x):
        raise ValueError(f"{where} : montant illisible {raw!r}")
    return int(x) if x == int(x) else round(x, 2) if cents else x


def year_of(raw: str, where: str) -> int:
    if not re.fullmatch(r"\d{4}", raw.strip()):
        raise ValueError(f"{where} : année illisible {raw!r}")
    return int(raw)


def title_rows(rows: list[dict[str, str]]) -> list[dict]:
    out = []
    for i, r in enumerate(rows, start=2):
        where = f"titres, ligne {i}"
        circ = amount(r[C_CIRC], where)
        out.append({
            "id": r[C_ID].strip(), "name": clean(r[C_NAME]), "year": year_of(r[C_YEAR], where),
            "total": amount(r[C_TOTAL], where), "direct": amount(r[C_DIRECT], where),
            "kinds": {k: a for k, _, col, _ in KINDS if (a := amount(r[col], where)) is not None},
            "circulation": circ, "sourcePerCopy": amount(r[C_PER_COPY], where, cents=False), "group": clean(r[C_GROUP]), "line": i})
    return out


def group_rows(rows: list[dict[str, str]]) -> list[dict]:
    return [{"name": clean(r[G_NAME]), "year": year_of(r[G_YEAR], f"groupes, ligne {i}"),
             "total": amount(r[G_TOTAL], f"groupes, ligne {i}"), "direct": amount(r[G_DIRECT], f"groupes, ligne {i}"),
             "dist": amount(r[G_DIST], f"groupes, ligne {i}"), "third": amount(r[G_THIRD], f"groupes, ligne {i}"),
             "line": i} for i, r in enumerate(rows, start=2)]


# ─── Checks on the source rows (they fail the run) ─────────────────────────────

def source_checks(titles: list[dict], groups: list[dict], previous: dict | None, manifests: dict) -> list[Result]:
    out: list[Result] = []
    bad = []
    for r in titles:
        amounts = [r["total"], r["direct"], *r["kinds"].values()]
        if r["total"] is None or any(a is not None and a < 0 for a in amounts):
            bad.append(f"titres ligne {r['line']} : montant absent ou négatif")
        elif r["total"] > MAX_ROW_TOTAL:
            bad.append(f"titres ligne {r['line']} : {r['total']:.0f} € dépasse {MAX_ROW_TOTAL}")
        for label, v, top in (("diffusion", r["circulation"], MAX_CIRCULATION), ("aide par exemplaire", r["sourcePerCopy"], MAX_PER_COPY)):
            if v is not None and not 0 <= v <= top:
                bad.append(f"titres ligne {r['line']} : {label} {v} hors de 0 à {top}")
    for r in groups:
        if r["total"] is None or any(a is not None and a < 0 for a in (r["total"], r["direct"], r["dist"], r["third"])) \
                or r["total"] > MAX_ROW_TOTAL:
            bad.append(f"groupes ligne {r['line']} : montant absent, négatif ou absurde")
    for year, n in Counter(r["year"] for r in titles).items():
        total = sum(r["total"] or 0 for r in titles if r["year"] == year)
        if total > MAX_NATIONAL:
            bad.append(f"{year} : {total:.0f} € dépasse {MAX_NATIONAL}")
    out.append(("aides-presse:montants", not bad, "; ".join(bad[:4]) if bad else
                f"{len(titles)} lignes de titres, {len(groups)} de groupes : aucun montant négatif ni absurde"))

    dup = [f"{y} {i}" for (y, i), c in Counter((r["year"], r["id"]) for r in titles).items() if c > 1]
    dup += [f"{y} {k}" for (y, k), c in Counter((r["year"], outlet_key(r["name"])) for r in titles).items() if c > 1]
    dup += [f"groupe {y} {k}" for (y, k), c in Counter((r["year"], norm(r["name"])) for r in groups).items() if c > 1]
    out.append(("aides-presse:doublons", not dup, f"titre ou groupe en double dans une année : {sorted(set(dup))[:4]}" if dup
                else "aucun titre ni groupe en double dans une même année"))

    bad = []
    for r in titles:
        if r["total"] is not None and abs(sum(r["kinds"].values()) - r["total"]) > ROW_TOLERANCE:
            bad.append(f"titres ligne {r['line']} : parties {sum(r['kinds'].values()):.0f} ≠ total {r['total']:.0f}")
        direct = sum(a for k, _, _, d in KINDS if d and (a := r["kinds"].get(k)) is not None)
        if r["direct"] is not None and abs(direct - r["direct"]) > ROW_TOLERANCE:
            bad.append(f"titres ligne {r['line']} : aides directes {r['direct']:.0f} ≠ somme de leurs lignes {direct:.0f}")
    for r in groups:
        if r["total"] is not None and abs(sum(r[k] or 0 for k in ("direct", "dist", "third")) - r["total"]) > ROW_TOLERANCE:
            bad.append(f"groupes ligne {r['line']} : total ≠ (1) + (2) + (3)")
    for year in sorted({r["year"] for r in titles}):
        rows = [r for r in titles if r["year"] == year]
        gap = sum(r["total"] or 0 for r in rows) - sum(sum(r["kinds"].values()) for r in rows)
        if abs(gap) > NATIONAL_TOLERANCE:
            bad.append(f"{year} : somme des totaux et des parties différent de {gap:.0f} €")
    out.append(("aides-presse:totaux", not bad, "; ".join(bad[:4]) if bad else
                "total de chaque ligne = somme de ses parties (à 1 € près), pour chaque année"))

    floor = {SRC_TITLES: ("titleRows", len(titles)), SRC_GROUPS: ("groupRows", len(groups))}
    bad = []
    for sid, (key, n) in floor.items():
        need = load_sources()[sid].reconciliation.get("min_rows", 0)
        before = (previous or {}).get("counts", {}).get(key, 0)
        if n < max(need, before):
            bad.append(f"{sid} : {n} lignes, au moins {max(need, before)} attendues (minimum du catalogue {need}, dernière exécution {before})")
        if (rows := manifests[sid].rows) is not None and rows != n:
            bad.append(f"{sid} : {n} lignes lues, {rows} comptées à la collecte")
    out.append(("aides-presse:lignes", not bad, "; ".join(bad) if bad else
                f"{len(titles)} lignes de titres, {len(groups)} de groupes : pas moins que la dernière exécution"))
    return out


# ─── Names ─────────────────────────────────────────────────────────────────────

def detector() -> Detector:
    """First names of the national list of municipal councillors; no official to look for."""
    from . import radar

    return Detector([], first_names(r[radar.PRENOM] for r in radar.read_rows(require(radar.SRC_CM)[0])))


def allowed_names(path: Path = ALLOWED) -> set[str]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {clean(e["name"]) for e in doc.get("names") or []}


def blocked_names(path: Path = ALLOWED) -> set[str]:
    """Labels a human read and found to name a person (a surname alone, which no detector sees)."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {clean(e["name"]) for e in doc.get("blocked") or []}


INITIAL = re.compile(r"(?<![\w.])[A-Z]\.\s?-?[A-ZÀ-Þ][\w'-]{2,}")  # « A. DUPONT »: the detector needs a full first name


class Names:
    """Which names are withheld: those that could name a natural person and that no human has cleared."""

    def __init__(self, who: Detector, allowed: set[str], blocked: set[str] = frozenset()):
        self.who, self.allowed, self.blocked, self.review = who, allowed, blocked, {}

    def reason(self, name: str) -> str | None:
        if name in self.blocked:
            return "read-by-a-human"
        return "initial" if INITIAL.search(name) else self.who.reason(name)

    def withheld(self, name: str, kind: str) -> bool:
        if not name or name in self.allowed or (reason := self.reason(name)) is None:
            return False
        self.review[(kind, name)] = reason
        return True


# ─── The page ──────────────────────────────────────────────────────────────────

def _money(x: float) -> float:
    return round(x, 2)


def build(titles: list[dict], groups: list[dict], sources: list, stamp: str, panel: list[dict], names: Names,
          stated: dict | None) -> m.AidesPresse:
    years = sorted({r["year"] for r in titles})
    by_id: dict[str, list[dict]] = defaultdict(list)
    for r in titles:
        by_id[r["id"]].append(r)

    table = {outlet_key(o["name"]): o["id"] for o in panel}
    aliases = {outlet_key(name): (slug, name, why) for slug, (name, why) in ALIASES.items()}
    assert not set(table) & set(aliases) and {a[0] for a in aliases.values()} <= {o["id"] for o in panel}
    used_aliases: dict[str, m.OutletAlias] = {}
    slug_owner: dict[str, str] = {}

    out_titles, withheld_titles, flagged = [], 0, set()
    for tid, rows in by_id.items():
        rows.sort(key=lambda r: r["year"])
        forms = sorted({r["name"] for r in rows})
        latest_name = rows[-1]["name"]
        hidden = any(names.withheld(f, "titre") for f in forms)
        withheld_titles += hidden
        slugs = set()
        for f in forms:
            k = outlet_key(f)
            if k in table:
                slugs.add(table[k])
            elif k in aliases:
                slug, name, why = aliases[k]
                slugs.add(slug)
                used_aliases[slug] = m.OutletAlias(slug=slug, title=f, why=why)
        if len(slugs) > 1:
            raise ValueError(f"le titre {tid} correspond à plusieurs médias suivis : {sorted(slugs)}")
        slug = next(iter(slugs), None)
        if slug is not None:
            if slug in slug_owner:
                raise ValueError(f"le média {slug} correspond à deux titres : {slug_owner[slug]} et {tid}")
            slug_owner[slug] = tid
        year_rows = []
        for r in rows:
            label = r["group"]
            gone = bool(label) and names.withheld(label, "groupe")
            if gone:
                flagged.add(norm(label))
            circ = r["circulation"]
            per = round(r["total"] / circ, PER_COPY_DIGITS) if circ and circ > 0 else None
            year_rows.append(m.TitleYear(
                year=r["year"], total=r["total"], kinds=[m.KindAmount(kind=k, amount=r["kinds"][k]) for k, *_ in KINDS
                                                          if k in r["kinds"]],
                group=label if label and not gone else None,
                circulation=None if circ is None else int(circ), perCopy=per))
        out_titles.append(m.Title(id=tid, name=None if hidden else latest_name,
                                  otherNames=[] if hidden else [f for f in forms if f != latest_name],
                                  outletSlug=slug, years=year_rows))
    out_titles.sort(key=lambda t: (plain(t.name) if t.name else "~", t.id))

    # Groups: the Ministry's own lines where they exist, else the sum of the title rows that name the group.
    acc: dict[str, dict] = {}

    def entry(name: str, year: int) -> dict:
        e = acc.setdefault(norm(name), {"name": name, "last": year, "years": {}})
        if year >= e["last"]:
            e["name"], e["last"] = name, year
        return e

    for r in groups:
        entry(r["name"], r["year"])["years"][r["year"]] = m.GroupYear(year=r["year"], total=r["total"], titles=None, origin="groupes")
    sums: dict[tuple[str, int], list] = defaultdict(lambda: [0, 0, ""])
    for r in titles:
        if r["group"]:
            s = sums[(norm(r["group"]), r["year"])]
            s[0] += r["total"]
            s[1] += 1
            s[2] = r["group"]
    for (key, year), (total, n, label) in sums.items():
        e = entry(label, year)
        e["years"].setdefault(year, m.GroupYear(year=year, total=_money(total), titles=n, origin="titres"))
    out_groups, withheld_groups = [], 0
    for key, e in acc.items():
        if names.withheld(e["name"], "groupe") or key in flagged:
            withheld_groups += 1
        else:
            out_groups.append(m.Group(name=e["name"], years=[e["years"][y] for y in sorted(e["years"])]))
    out_groups.sort(key=lambda g: (plain(g.name), g.name))

    national = []
    for y in years:
        rows = [r for r in titles if r["year"] == y]
        total, parts = sum(r["total"] for r in rows), sum(sum(r["kinds"].values()) for r in rows)
        national.append(m.NationalYear(year=y, titles=len(rows), total=_money(total), kindsSum=_money(parts),
                                       difference=_money(total - parts)))
    figure = []
    if stated and (n := next((x for x in national if x.year == stated["year"]), None)):
        figure.append(m.StatedFigure(year=n.year, label=stated["label"], stated=stated["amount"], rows=n.total,
                                     difference=_money(stated["amount"] - n.total)))

    per = sum(t.years[i].perCopy is not None for t in out_titles for i in range(len(t.years)))
    matched = sorted(slug_owner)
    kind_info = [m.KindInfo(kind=k, label=label, direct=d, years=sorted({r["year"] for r in titles if k in r["kinds"]}))
                 for k, label, _, d in KINDS]
    gyears = sorted({r["year"] for r in groups})
    differs = sum(1 for r in titles if r["circulation"] and r["sourcePerCopy"] is not None
                  and abs(r["total"] / r["circulation"] - r["sourcePerCopy"]) > 0.01 * r["total"] / r["circulation"])
    return m.AidesPresse(
        version=m.AIDES_PRESSE_VERSION, generatedAt=stamp, years=years, latestYear=years[-1], sources=sources,
        kinds=kind_info,
        counts=m.AidesCounts(titleRows=len(titles), titles=len(out_titles), groupRows=len(groups), groups=len(out_groups),
                             withheldTitles=withheld_titles, withheldGroups=withheld_groups),
        national=national, stated=figure,
        outlets=m.OutletMatch(panel=len(panel), matched=len(matched),
                              unmatched=sorted(o["id"] for o in panel if o["id"] not in slug_owner),
                              aliases=sorted(used_aliases.values(), key=lambda a: a.slug)),
        perCopy=Coverage(known=per, total=len(titles)),
        limits=limits(years, gyears, differs, withheld_titles, stated, figure),
        titles=out_titles, groups=out_groups)


def limits(years: list[int], gyears: list[int], differs: int, withheld: int, stated: dict | None,
           figure: list[m.StatedFigure]) -> list[str]:
    last = years[-1]
    out = [
        f"Les données s'arrêtent en {last} : le fichier des titres couvre {years[0]} à {last}, celui des groupes "
        f"{gyears[0]} à {gyears[-1]}. Rien n'est dit des années suivantes.",
        "Seules les aides que le ministère de la Culture rattache à un titre sont comptées : aides directes (pluralisme, "
        "exemplaire porté ou posté, FSDP, FSEIP), aide à la distribution de la presse quotidienne nationale, aide à la "
        "modernisation sociale et aides exceptionnelles. Le périmètre change selon les années : un type d'aide n'existe "
        "que certaines années (voir `kinds`), et deux années ne se comparent qu'aide par aide.",
        "Ne sont pas dans les lignes : l'aide au transport postal, versée globalement à La Poste et non répartie par titre "
        "(119 M€ en 2016 et 103,8 M€ en 2019 selon les notices du ministère) ; les aides que le ministère n'a pas pu "
        "rattacher à un titre (projets collectifs et agences de presse du FSDP, programmes d'incubation non rattachés à un "
        "groupe : leurs montants sont dans les notices annuelles). Les fichiers ne contiennent aucun montant d'avantage "
        "fiscal, ni de taux de TVA.",
        "Un titre sans ligne n'est pas prouvé sans aide : les fichiers ne listent que les titres que le ministère "
        "rattache à une aide ; un nom écrit autrement, une aide non répartie ou un titre hors du périmètre donnent la "
        "même absence.",
    ]
    if figure:
        f = figure[0]
        fr = lambda x, d: f"{x / 1e6:.{d}f}".replace(".", ",")  # noqa: E731
        out.append(f"{stated['label']} : {fr(f.stated, 1)} M€. La somme des totaux des lignes de {f.year} (toutes les aides rattachées à un titre, distribution comprise) est de {fr(f.rows, 2)} M€ : "
                   f"{fr(f.difference, 2)} M€ d'écart, que les fichiers n'expliquent pas. Les notices lues (2016 et 2019) disent "
                   f"que des aides ne sont pas réparties par titre ; la notice de {f.year} n'a pas pu être lue.")
    out += [
        "La diffusion est la diffusion annuelle totale imprimée, en France et à l'étranger, abonnements pdf compris, "
        "d'après l'ACPM (notices 2016 et 2019) ; elle est vide pour la presse en ligne et les titres hors ACPM.",
        "L'aide par exemplaire est calculée par Sillage : total des aides de l'année divisé par la diffusion annuelle du "
        "même titre, seulement quand les deux existent et que la diffusion n'est pas nulle. Ce n'est pas le prix d'un "
        "exemplaire : le total contient des aides qui ne dépendent pas des exemplaires (investissement, modernisation "
        "sociale, aides exceptionnelles) et l'aide à la distribution, que le titre reverse à sa messagerie ; un libellé "
        f"peut réunir plusieurs titres. Pour {differs} lignes, la colonne du ministère diffère de plus de 1 % de ce calcul.",
        f"Groupes : de {gyears[0]} à {gyears[-1]}, le total est la ligne publiée par le ministère pour le groupe ; après, "
        "c'est la somme, faite par Sillage, des lignes de titres qui nomment ce groupe (le fichier des groupes s'arrête "
        f"en {gyears[-1]}), pas un total publié. Les libellés varient d'une année et d'un fichier à l'autre : seuls les "
        "libellés identiques, une fois normalisés (sans accents, capitales ni signes), sont réunis.",
        "Un titre est rattaché à un média suivi seulement si son nom normalisé (sans accents, capitales ni signes, sans le "
        "site écrit après « / ») est identique au sien, ou à un des alias de `outlets.aliases`, chacun justifié. La "
        "radio, la télévision et les sites sans titre imprimé n'ont pas de ligne : cela ne dit rien de leurs aides.",
    ]
    if withheld:
        out.append("Un nom qui peut désigner une personne n'est pas repris, titre ou groupe : ses montants restent dans les "
                   "totaux, et le nom se lit dans le fichier du ministère.")
    return out


# ─── Gate and output ───────────────────────────────────────────────────────────

def dump(page: m.AidesPresse) -> bytes:
    doc = page.model_dump(mode="json", by_alias=True)

    def tidy(v):
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, dict):
            return {k: tidy(x) for k, x in v.items()}
        if isinstance(v, list):
            return [tidy(x) for x in v]
        return v

    return json.dumps(tidy(doc), ensure_ascii=False, separators=(",", ":")).encode()


def verify(body: bytes, who: Detector | None = None, allowed: set[str] | None = None, panel: list[dict] | None = None,
           previous: dict | None = None) -> list[Result]:
    """Every check on the bytes to be written or published."""
    name = "aides-presse"
    out: list[Result] = [(f"{name}:taille", len(body) <= MAX_BYTES, f"{len(body)} octets (maximum {MAX_BYTES})")]
    try:
        doc = json.loads(body)
        page = m.AidesPresse.model_validate(doc)
    except ValueError as exc:
        return [*out, (f"{name}:contrat", False, str(exc)[:300])]
    out.append((f"{name}:contrat", page.version == m.AIDES_PRESSE_VERSION, f"contract/aides-presse.ts v{m.AIDES_PRESSE_VERSION}"))
    ours = list(_strings(doc, QUOTED + ("url", "id", "slug", "unmatched")))
    bad = [t for t in ours if FORBIDDEN_WORDS.search(t) or RANKING.search(t)]
    out.append((f"{name}:vocabulaire", not bad, "vocabulaire factuel, aucun mot de classement" if not bad else f"mot interdit : {bad[:2]}"))
    who = who or detector()
    allowed = allowed_names() if allowed is None else allowed
    quoted = [s for t in page.titles for s in (t.name, *t.otherNames, *(y.group for y in t.years)) if s]
    quoted += [g.name for g in page.groups] + [a.title for a in page.outlets.aliases]
    names = Names(who, allowed, blocked_names())
    named = sorted({t for t in quoted if t not in allowed and names.reason(t) is not None})
    out.append((f"{name}:personnes", not named, f"{len(named)} nom(s) pouvant nommer une personne" +
                (f" : {sobre.shown(named)}" if named else "")))

    problems: list[str] = []
    by_year: dict[int, list[m.TitleYear]] = defaultdict(list)
    for t in page.titles:
        if [y.year for y in t.years] != sorted({y.year for y in t.years}):
            problems.append(f"{t.id} : années en désordre ou en double")
        for y in t.years:
            by_year[y.year].append(y)
            if y.total < 0 or any(k.amount < 0 for k in y.kinds):
                problems.append(f"{t.id} {y.year} : montant négatif")
            if abs(sum(k.amount for k in y.kinds) - y.total) > ROW_TOLERANCE:
                problems.append(f"{t.id} {y.year} : parties ≠ total")
            good = y.circulation is not None and y.circulation > 0
            if (y.perCopy is not None) != good or (good and y.perCopy != round(y.total / y.circulation, PER_COPY_DIGITS)):
                problems.append(f"{t.id} {y.year} : aide par exemplaire incohérente")
    if sorted(by_year) != page.years or page.latestYear != max(page.years):
        problems.append("années du fichier ≠ années des titres")
    for n in page.national:
        rows = by_year[n.year]
        if (n.titles != len(rows) or abs(n.total - sum(y.total for y in rows)) > 0.005
                or abs(n.kindsSum - sum(k.amount for y in rows for k in y.kinds)) > 0.005
                or abs(n.difference - (n.total - n.kindsSum)) > 0.005 or abs(n.difference) > NATIONAL_TOLERANCE):
            problems.append(f"{n.year} : total national ≠ somme des lignes")
    for f in page.stated:
        if abs(f.difference - (f.stated - next(n.total for n in page.national if n.year == f.year))) > 0.005 or f.rows != next(
                n.total for n in page.national if n.year == f.year):
            problems.append(f"{f.year} : chiffre du ministère mal rapproché")
    c = page.counts
    if (c.titleRows != sum(len(t.years) for t in page.titles) or c.titles != len(page.titles) or c.groups != len(page.groups)
            or c.withheldTitles != sum(t.name is None for t in page.titles)):
        problems.append("comptes du bloc counts")
    if page.perCopy.total != c.titleRows or page.perCopy.known != sum(y.perCopy is not None for ys in by_year.values() for y in ys):
        problems.append("couverture de l'aide par exemplaire")
    for g in page.groups:
        if [y.year for y in g.years] != sorted({y.year for y in g.years}) or any(
                (y.origin == "groupes") != (y.titles is None) or y.total < 0 for y in g.years):
            problems.append(f"groupe {g.name} : années ou origine incohérentes")
    if [t.id for t in page.titles] != [t.id for t in sorted(page.titles, key=lambda t: (plain(t.name) if t.name else "~", t.id))] \
            or len({t.id for t in page.titles}) != len(page.titles):
        problems.append("titres : ordre alphabétique ou identifiants en double")
    if previous and c.titleRows < previous.get("counts", {}).get("titleRows", 0):
        problems.append(f"{c.titleRows} lignes de titres, moins que la dernière exécution ({previous['counts']['titleRows']})")
    out.append((f"{name}:comptes", not problems, "; ".join(problems[:4]) if problems else
                f"{c.titleRows} lignes, {c.titles} titres, {c.groups} groupes, années {page.years[0]} à {page.latestYear}"))

    panel = flux.load_panel() if panel is None else panel
    slugs = [t.outletSlug for t in page.titles if t.outletSlug]
    o = page.outlets
    ids = {p["id"] for p in panel}
    bad = []
    if len(set(slugs)) != len(slugs) or not set(slugs) <= ids:
        bad.append("média en double ou hors du panel")
    if o.panel != len(ids) or o.matched != len(slugs) or sorted(o.unmatched) != sorted(ids - set(slugs)):
        bad.append("comptes du rattachement aux médias")
    if {a.slug for a in o.aliases} - set(slugs) or any(ALIASES.get(a.slug, ("",))[0] and norm(ALIASES[a.slug][0].split(" / ")[0]) !=
                                                       outlet_key(a.title) for a in o.aliases):
        bad.append("alias inconnu ou non utilisé")
    out.append((f"{name}:medias", not bad, "; ".join(bad) if bad else f"{o.matched} médias sur {o.panel} rattachés"))
    return out


def run(dest: Path | None = None) -> list[Result]:
    """Read, check, build and write; the file is not written if a check fails."""
    sources = load_sources()
    target = dest or FILE
    try:
        (tpath, tman), (gpath, gman) = require(SRC_TITLES), require(SRC_GROUPS)
        titles = title_rows(read_table(tpath, sources[SRC_TITLES].expected_columns))
        groups = group_rows(read_table(gpath, sources[SRC_GROUPS].expected_columns))
    except (OSError, ValueError, KeyError) as exc:
        return [("aides-presse:colonnes", False, f"{type(exc).__name__}: {str(exc)[:300]}")]
    previous = json.loads(target.read_text()) if target.exists() else None
    results = source_checks(titles, groups, previous, {SRC_TITLES: tman, SRC_GROUPS: gman})
    if not all(ok for _, ok, _ in results):
        return results
    try:
        names = Names(detector(), allowed_names(), blocked_names())
        panel = flux.load_panel()
        page = build(titles, groups, [_source(SRC_TITLES, tman), _source(SRC_GROUPS, gman)], _stamp([tman.fetchedAt, gman.fetchedAt]),
                     panel, names, sources[SRC_TITLES].reconciliation.get("stated_total"))
        body = dump(page)
    except (OSError, ValueError, KeyError) as exc:
        return [*results, ("aides-presse:construction", False, f"{type(exc).__name__}: {str(exc)[:300]}")]
    checks = verify(body, names.who, names.allowed, panel, previous)
    results += checks
    if all(ok for _, ok, _ in checks):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        review = [{"kind": k, "name": n, "reason": r} for (k, n), r in sorted(names.review.items())]
        (target.parent / REVIEW.name).write_text(json.dumps(review, ensure_ascii=False, indent=1))
    return results
