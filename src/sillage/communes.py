"""`sillage communes`: the accounts of every commune → out/pages/communes.json, communes/index.json and one file per
department (contract/communes.ts).

Source: the OFGL's consolidated accounts (Licence Ouverte), read from the latest snapshot. A derivation that adds (former
communes of a merged one, the national total) and takes medians by size class; it never ranks or scores. The files are
written only if every check passes.
"""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

from . import models_communes as m
from .check import FORBIDDEN_WORDS
from .config import connect
from .manifest import load_sources
from .pages import DIR
from .snapshot import now_iso, require

SRC = "ofgl-communes"
FILE = DIR / "communes.json"
INDEX = "communes/index.json"
MAX_BYTES = 1_500_000
MIN_COMMUNES = 34_500  # a year with fewer accounts is a half-read or half-published year (34 873 in 2025)
MAX_YEARLY_MOVE = 0.25  # a national total that moves more in a year is a broken read, not a budget
FIRST_YEAR = 2018
Result = tuple[str, bool, str]

# id, label, definition, the source's name
INDICATORS = [
    ("depenses", "Dépenses", "Tout ce que la commune dépense dans l'année, sauf le remboursement de ses emprunts.",
     "Dépenses totales hors remb"),
    ("recettes", "Recettes", "Tout ce que la commune reçoit dans l'année, sauf ses nouveaux emprunts.",
     "Recettes totales hors emprunts"),
    ("fonctionnement", "Dépenses courantes", "Salaires, achats, subventions versées et intérêts : ce qui revient chaque année.",
     "Dépenses de fonctionnement"),
    ("recettes-fonctionnement", "Recettes courantes", "Impôts, dotations et ventes de services : ce qui revient chaque année.",
     "Recettes de fonctionnement"),
    ("personnel", "Personnel", "Salaires et cotisations des agents de la commune.", "Frais de personnel"),
    ("equipement", "Équipement", "Travaux, bâtiments, terrains et matériel de la commune.", "Dépenses d'équipement"),
    ("impots", "Impôts et taxes", "Impôts et taxes reçus, moins ce que la commune en reverse : le montant peut être négatif.",
     "Impôts et taxes"),
    ("etat", "Concours de l'État", "Dotations et compensations versées par l'État.", "Concours de l'Etat"),
    ("dette", "Dette", "Ce que la commune doit encore au 31 décembre.", "Encours de dette"),
]
IDS = [i for i, *_ in INDICATORS]
STRATA = {"0": "moins de 100 habitants", "1": "100 à 199 habitants", "2": "200 à 499 habitants", "3": "500 à 1 999 habitants",
          "4": "2 000 à 3 499 habitants", "5": "3 500 à 4 999 habitants", "6": "5 000 à 9 999 habitants",
          "7": "10 000 à 19 999 habitants", "8": "20 000 à 49 999 habitants", "9": "50 000 à 99 999 habitants",
          "10": "100 000 habitants et plus"}
BOUNDS = {"0": (0, 99), "1": (100, 199), "2": (200, 499), "3": (500, 1999), "4": (2000, 3499), "5": (3500, 4999),
          "6": (5000, 9999), "7": (10000, 19999), "8": (20000, 49999), "9": (50000, 99999), "10": (100000, 10**8)}


def dump(doc) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def read(path: Path) -> tuple[list[tuple], list[tuple]]:
    """(one row per commune, year and amount; one row per commune) of the snapshot."""
    con = connect()
    try:
        src = f"read_parquet('{path}')"
        got = [c for c, *_ in con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()]
        if set(got) != set(load_sources()[SRC].expected_columns):
            raise ValueError(f"colonnes changées : {sorted(set(got) ^ set(load_sources()[SRC].expected_columns))}")
        twice = con.execute(f"SELECT count(*) FROM (SELECT 1 FROM {src} GROUP BY exer, siren, agregat HAVING count(*) > 1)").fetchall()[0][0]
        if twice:
            raise ValueError(f"{twice} montant(s) publiés deux fois pour la même commune et la même année")
        amounts = con.execute(f"""SELECT com_code, year(exer), agregat, sum(montant), sum(ptot), count(DISTINCT siren)
                                  FROM {src} GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""").fetchall()
        # the commune as it is in its last account: the names and codes of the source are already those of 2025
        who = con.execute(f"""SELECT com_code, arg_max(com_name, exer), arg_max(dep_code, exer), arg_max(dep_name, exer),
                                     arg_max(epci_code, exer), arg_max(epci_name, exer), arg_max(tranche_population, exer),
                                     arg_max(siren, exer) FILTER (insee = com_code)
                              FROM {src} GROUP BY 1 ORDER BY 1""").fetchall()
    finally:
        con.close()
    return amounts, who


def derive(amounts: list[tuple], who: list[tuple], date: str, generated_at: str | None = None) -> tuple[bytes, dict[str, bytes]]:
    names = {source: i for i, _, _, source in INDICATORS}
    unknown = {a for _, _, a, *_ in amounts} ^ set(names)
    if unknown:
        raise ValueError(f"montants absents ou inconnus : {sorted(unknown)}")
    years = list(range(min(y for _, y, *_ in amounts), max(y for _, y, *_ in amounts) + 1))
    at = {y: n for n, y in enumerate(years)}
    empty = lambda: [None] * len(years)  # noqa: E731
    values: dict[str, dict[str, list]] = defaultdict(lambda: {i: empty() for i in IDS})
    people: dict[str, list] = defaultdict(empty)
    merged: dict[str, set[int]] = defaultdict(set)
    national = {i: [0.0] * len(years) for i in IDS}
    for code, year, name, amount, pop, parts in amounts:
        if amount is None:
            continue
        values[code][names[name]][at[year]] = round(amount)
        people[code][at[year]] = int(pop)
        national[names[name]][at[year]] += amount
        if parts > 1:
            merged[code].add(year)

    shards: dict[str, dict] = defaultdict(dict)
    departments, index = {}, []
    for code, name, dep, dep_name, epci, epci_name, stratum, siren in who:
        departments[dep] = dep_name
        index.append([code, name, dep])
        shards[dep][code] = {
            "name": name, "siren": siren, "group": {"siren": epci, "name": epci_name} if epci and epci_name else None,
            "stratum": stratum, "population": people[code], "values": values[code], "mergedYears": sorted(merged[code])}

    last, strata = len(years) - 1, []
    for code, label in STRATA.items():
        inside = [c for s in shards.values() for c in s.values() if c["stratum"] == code and c["population"][last]]
        med = lambda i: [c["values"][i][last] / c["population"][last] for c in inside if c["values"][i][last] is not None]  # noqa: B023, E731
        strata.append({"code": code, "label": label, "communes": len(inside),
                       "medians": {i: round(statistics.median(v)) if (v := med(i)) else None for i in IDS}})

    src = load_sources()[SRC]
    files = {f"communes/{d}.json": dump({"department": d, "communes": c}) for d, c in sorted(shards.items())}
    files[INDEX] = dump(sorted(index, key=lambda r: (r[1], r[0])))
    main = {
        "version": m.COMMUNES_VERSION, "generatedAt": generated_at or now_iso(), "years": years,
        "indicators": [{"id": i, "label": label, "definition": d, "sourceName": s} for i, label, d, s in INDICATORS],
        "national": {i: [round(v) for v in national[i]] for i in IDS}, "strata": strata,
        "departments": [{"code": d, "name": departments[d], "communes": len(shards[d]), "file": f"communes/{d}.json"}
                        for d in sorted(shards)],
        "index": INDEX,
        "coverage": {"communes": len(index),
                     "values": sum(v is not None for c in values.values() for s in c.values() for v in s),
                     "byYear": [sum(p[n] is not None for p in people.values()) for n in range(len(years))]},
        "source": {"label": src.name, "publisher": src.publisher, "date": date, "licence": src.licence, "url": src.url},
        "limits": src.limits,
    }
    return dump(main), files


def verify(main: bytes, files: dict[str, bytes]) -> list[Result]:
    """Every check on the bytes to be written or published: a failing one stops the run."""
    out: list[Result] = []
    sizes = {"communes.json": len(main)} | {k: len(b) for k, b in files.items()}
    big = [f"{k} {n}" for k, n in sizes.items() if n > MAX_BYTES]
    out.append(("communes:taille", not big, f"{len(sizes)} fichiers, {sum(sizes.values()) / 1e6:.1f} Mo, le plus gros "
                f"{max(sizes.values())} octets" if not big else f"trop gros : {big}"))
    try:
        page = m.CommunesFile.model_validate(json.loads(main))
        shards = {d.code: m.CommunesShard.model_validate(json.loads(files[d.file])) for d in page.departments}
        index = json.loads(files[page.index])
    except (ValueError, KeyError) as exc:
        return [*out, ("communes:contrat", False, str(exc)[:300])]
    out.append(("communes:contrat", page.version == m.COMMUNES_VERSION and [i.id for i in page.indicators] == IDS,
                f"contract/communes.ts v{m.COMMUNES_VERSION}"))
    ours = [page.limits, *([i.label, i.definition] for i in page.indicators)]
    bad = [t for texts in ours for t in texts if FORBIDDEN_WORDS.search(t)]
    out.append(("communes:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))

    every = {code: (d, c) for d, s in shards.items() for code, c in s.communes.items()}
    listed = {r[0]: r[2] for r in index}
    same = len(index) == len(every) and listed == {code: d for code, (d, _) in every.items()} \
        and all(d.communes == len(shards[d.code].communes) for d in page.departments)
    out.append(("communes:liste", same and page.coverage.communes == len(every), f"{len(every)} communes, {len(shards)} départements"))
    codes = [c for c, (_, v) in every.items() if not re.fullmatch(r"\d[\dAB]\d{3}", c) or not re.fullmatch(r"\d{9}", v.siren)]
    out.append(("communes:codes", not codes, "codes Insee et SIREN lisibles" if not codes else f"{codes[:5]}"))
    size = len(page.years)
    odd = [c for c, (_, v) in every.items() if len(v.population) != size or list(v.values) != IDS
           or any(len(s) != size for s in v.values.values())]
    out.append(("communes:séries", not odd and page.years[0] == FIRST_YEAR, f"{page.years[0]} à {page.years[-1]}" if not odd else f"{odd[:5]}"))
    holes = [c for c, (_, v) in every.items() if any((p is None) != (s[n] is None) for s in v.values.values()
                                                     for n, p in enumerate(v.population))]
    out.append(("communes:années entières", not holes, "neuf montants ou aucun, chaque année" if not holes else f"{len(holes)} : {holes[:5]}"))
    few = [f"{y} : {n}" for y, n in zip(page.years, page.coverage.byYear) if n < MIN_COMMUNES]
    out.append(("communes:couverture", not few and len(page.coverage.byYear) == size,
                f"{min(page.coverage.byYear)} à {max(page.coverage.byYear)} communes par an" if not few else f"trop peu : {few}"))

    off = []
    for i in IDS:
        for n, y in enumerate(page.years):
            total = sum(v.values[i][n] or 0 for _, v in every.values())
            if abs(total - page.national[i][n]) > len(every):  # each commune is rounded to the euro
                off.append(f"{i} {y} : {total} / {page.national[i][n]}")
    out.append(("communes:total national", not off, f"dépenses {page.years[-1]} : {page.national['depenses'][-1] / 1e9:.1f} Md€" if not off else f"{off[:3]}"))
    moves = [f"{i} {page.years[n]}" for i, s in page.national.items() for n in range(1, size)
             if s[n] <= 0 or abs(s[n] / s[n - 1] - 1) > MAX_YEARLY_MOVE]
    out.append(("communes:évolution", not moves, f"moins de {MAX_YEARLY_MOVE:.0%} par an" if not moves else f"{moves[:5]}"))
    parts = [(a, b) for a, b in (("fonctionnement", "depenses"), ("equipement", "depenses"), ("personnel", "fonctionnement"),
                                 ("recettes-fonctionnement", "recettes"), ("impots", "recettes-fonctionnement"))
             if any(x > y for x, y in zip(page.national[a], page.national[b]))]
    out.append(("communes:parties et total", not parts, "chaque partie est sous son total" if not parts else f"{parts}"))
    wrong = [c for c, (_, v) in every.items() if v.stratum not in BOUNDS or (v.population[-1] is not None
             and not BOUNDS[v.stratum][0] <= v.population[-1] <= BOUNDS[v.stratum][1])]
    # the source classes by the last population: a few are at a bound, never many
    out.append(("communes:tailles", len(wrong) <= len(every) * 0.001, f"{len(wrong)} hors de sa tranche {wrong[:3]}"))
    return out


def read_files(root: Path | None = None) -> tuple[bytes, dict[str, bytes]] | None:
    """The written page: (communes.json, {path: bytes}), or None if there is none."""
    root = root or FILE.parent
    if not (root / "communes.json").exists():
        return None
    main = (root / "communes.json").read_bytes()
    doc = json.loads(main)
    return main, {f: (root / f).read_bytes() for f in [doc["index"], *(d["file"] for d in doc["departments"])]}


def run(dest: Path | None = None) -> list[Result]:
    path, man = require(SRC)
    try:
        main, files = derive(*read(path), man.lastUpdated or man.fetchedAt[:10])
    except ValueError as exc:
        return [("communes:lecture", False, str(exc))]
    results = verify(main, files)
    if all(ok for _, ok, _ in results):
        root = dest or FILE.parent
        (root / "communes").mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (root / name).write_bytes(body)
        (root / "communes.json").write_bytes(main)  # last: it names the others
    return results
