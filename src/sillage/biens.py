"""`sillage biens`: premises of Bordeaux owned by public bodies → out/pod/radar-biens.json.

Source: `biens-personnes-morales` (DGFiP files of the locaux of legal persons, unified reprocessing by a third
party on data.gouv.fr; situation at 1 January 2026). Its snapshot is the Bordeaux extract (INSEE 33063) of the
remote file, see collectors/majic_pm.py. Nothing is written to the pod: this module only derives the JSON that
one shared sync reads for every Radar source (generic format: methodVersion, generatedAt, sources, records).

Rule, applied in this order to each of the 123,315 premises (locaux) of Bordeaux in the 2026 file:

1. owner without a valid SIREN (empty, not 9 digits, fictitious number starting with `U`, or failing the Luhn
   key): dropped, never published (1,379 premises: 5 empty, 1,374 `U`, none for the key);
2. owner that looks like an individual (legal form 1xxx entrepreneur individuel or 21xx indivision, or a name
   starting with MONSIEUR, MADAME, EPOUX, CONSORTS, SUCCESSION, INDIVISION, HERITIERS or a single `M`): dropped
   (108 premises; all are private companies whose name begins with initials such as « M J C », so the guard is
   deliberately wider than needed, and none is a public body);
3. owner that is not a public body: left in the local extract (116,791 premises). Public body = legal form 7xxx
   (State, collectivités, public administrative bodies: commune, Métropole, département, région, CCAS, SDIS,
   chambres, hospitals…) or 41xx (public industrial and commercial bodies), except the HLM offices (group 5,
   about 48,000 premises: the dwellings of one social landlord would drown the Radar);
4. right other than `P` (propriétaire): left out (389 premises: emphytéote, gestionnaire, usufruitier…).

What remains is 4,648 premises, grouped by owner, cadastral parcel and street address into 1,087 records (the
number of premises is in the title: a building of 40 offices is one record, not forty). The other premises and all
parcelles stay in the local extract. Premises per owner, top five: Commune de Bordeaux 1,979, Bordeaux Métropole
870, EPA Bordeaux Euratlantique 347, SDIS 327, CCAS 326. The 514 premises of « l'État par la Direction de
l'immobilier de l'État » carry a fictitious `U` number: they are dropped by rule 1, not published.

Pod kind `property`, fields adresse, reference-cadastrale, type, proprietaire (link to the owner's existing
`insee-siren:<siren>` company), source-url. The file does not say what a premises is: `type` is always `autre`.
The owner's name is never written, only its SIREN. A run whose checks fail writes nothing.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .config import OUT, connect
from .manifest import load_sources
from .snapshot import now_iso, require

METHOD_VERSION = 1
SOURCE = "biens-personnes-morales"
FILE = OUT / "pod" / "radar-biens.json"
MAX_RECORDS = 5000  # "the low thousands": a rule change that blows past this is a mistake, not a feature

COLUMNS = ["millesime", "code_insee", "section", "numero_parcelle", "prefixe", "numero_siren", "code_droit",
           "groupe_personne_code", "denomination", "forme_juridique", "numero_voirie", "indice_de_repetition",
           "code_voie_majic", "nature_voie", "nom_voie"]
TYPES = {"local-commercial", "bureau", "logement", "terrain", "equipement-public", "autre"}  # the pod's enum
EPIC = {"4110", "4120", "4130", "4140", "4150", "4160"}
HLM_GROUP = "5"
OWNER = "P"
_INDIVIDUAL_NAME = re.compile(
    r"^(M|MR|MME|MLLE|MONSIEUR|MADAME|MADEMOISELLE|EPX|CONSORTS?|HERITIERS?|SUCCESSION|INDIVISION)\b"
    r"|\b(EPOUX|EPSE|VEUVE|VVE|CONSORTS|HERITIERS|SUCCESSION|INDIVISION)\b")
_INDICE = {"B": "bis", "T": "ter", "Q": "quater", "C": "quinquies"}


def luhn(siren: str) -> bool:
    digits = [int(c) for c in siren]
    return sum(d * 2 - 9 if d * 2 > 9 else d * 2 for d in digits[-2::-2]) + sum(digits[-1::-2]) in range(0, 1000, 10)


def valid_siren(value: str | None) -> bool:
    s = (value or "").strip()
    return bool(re.fullmatch(r"\d{9}", s)) and luhn(s)


def looks_individual(row: dict) -> bool:
    form = (row["forme_juridique"] or "").strip()
    return form.startswith("1") or form.startswith("21") or bool(_INDIVIDUAL_NAME.search((row["denomination"] or "").upper()))


def is_public(row: dict) -> bool:
    form = (row["forme_juridique"] or "").strip()
    return (form.startswith("7") or form in EPIC) and (row["groupe_personne_code"] or "").strip() != HLM_GROUP


def _s(x) -> str:
    return "" if x is None else str(x).strip()


def parcel(row: dict) -> str:
    """Cadastral identifier of the parcel: INSEE (5), prefix (3), section (2), number (4)."""
    return f"{_s(row['code_insee'])}{_s(row['prefixe']).zfill(3)}{_s(row['section']).zfill(2)}{int(row['numero_parcelle']):04d}"


def address(row: dict) -> str:
    number = _s(row["numero_voirie"]).lstrip("0")
    mark = _s(row["indice_de_repetition"])
    street = " ".join(x for x in (_s(row["nature_voie"]), _s(row["nom_voie"])) if x)
    return " ".join(x for x in (number + (f" {_INDICE.get(mark, mark.lower())}" if number and mark else ""), street) if x)


def select(rows: list[dict]) -> tuple[list[dict], dict]:
    """The premises that go to the Radar, and what happened to the others."""
    stats = Counter(rows=len(rows))
    kept = []
    for r in rows:
        if not valid_siren(r["numero_siren"]):
            stats["droppedNoSiren"] += 1
        elif looks_individual(r):
            stats["droppedIndividual"] += 1
        elif not is_public(r):
            stats["outOfScopeNotPublic"] += 1
        elif _s(r["code_droit"]) != OWNER:
            stats["outOfScopeRight"] += 1
        else:
            kept.append(r)
    stats["premisesKept"] = len(kept)
    return kept, dict(stats)


def derive(rows: list[dict], source_url: str) -> tuple[list[dict], dict]:
    kept, stats = select(rows)
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in kept:
        groups[(_s(r["numero_siren"]), parcel(r), _s(r["code_voie_majic"]) or "0",
                _s(r["numero_voirie"]).lstrip("0") + _s(r["indice_de_repetition"]))].append(r)
    records = []
    for (siren, ref, voie, num), group in sorted(groups.items()):
        addr, n = address(group[0]), len(group)
        records.append({
            "externalId": f"sillage-bien:33063:{ref}:{siren}:{voie}-{num or 'sn'}",
            "profileSlug": "property",
            "title": f"{addr or 'Adresse non renseignée'}, Bordeaux ({n} {'locaux' if n > 1 else 'local'})",
            "properties": {"adresse": f"{addr}, Bordeaux" if addr else "Bordeaux", "reference-cadastrale": ref,
                           "type": "autre", "source-url": source_url},
            "links": {"proprietaire": f"insee-siren:{siren}"},
            "space": "main",
        })
    # An agent's same-name create is filed for review: two records never share a title.
    seen = Counter(r["title"] for r in records)
    for r in records:
        if seen[r["title"]] > 1:
            r["title"] += f", parcelle {r['properties']['reference-cadastrale']}"
    again = Counter(r["title"] for r in records)
    for r in records:
        if again[r["title"]] > 1:
            r["title"] += f", {r['externalId'].rsplit(':', 2)[1]}"
    stats["records"] = len(records)
    return records, stats


def owners(rows: list[dict]) -> list[dict]:
    """The owners the premises link to: named only, so the sync creates the missing ones and touches no existing one."""
    names: dict[str, str] = {}
    for r in select(rows)[0]:
        names.setdefault(_s(r["numero_siren"]), " ".join(_s(r["denomination"]).split()))
    return [{"externalId": f"insee-siren:{siren}", "profileSlug": "company", "title": name, "properties": {}, "links": {},
             "space": "main"} for siren, name in sorted(names.items())]


def owner_summary(rows: list[dict], top: int = 5) -> list[tuple[str, str, int]]:
    kept, _ = select(rows)
    names, count = {}, Counter()
    for r in kept:
        count[_s(r["numero_siren"])] += 1
        names[_s(r["numero_siren"])] = _s(r["denomination"])
    return [(s, names[s], n) for s, n in count.most_common(top)]


# ─── Gate and output ───────────────────────────────────────────────────────────

def verify(doc: dict) -> list[tuple[str, bool, str]]:
    recs = doc["records"]
    ids = [r["externalId"] for r in recs]
    owners = [r["links"].get("proprietaire", "") for r in recs]
    props = ("adresse", "reference-cadastrale", "type", "source-url")
    return [
        ("biens:records", 0 < len(recs) <= MAX_RECORDS, f"{len(recs)} enregistrements (1 à {MAX_RECORDS})"),
        ("biens:externalId-unique", len(ids) == len(set(ids)), f"{len(ids)} identifiants"),
        ("biens:proprietaire", all(re.fullmatch(r"insee-siren:\d{9}", o) and valid_siren(o[-9:]) for o in owners),
         "chaque propriétaire est un SIREN valide, jamais un nom"),
        ("biens:champs", all(set(r["properties"]) == set(props) and set(r["links"]) == {"proprietaire"} for r in recs),
         f"champs {', '.join(props)} + lien proprietaire"),
        ("biens:type", all(r["properties"]["type"] in TYPES for r in recs), "type dans la liste du pod"),
        ("biens:personne-physique", not any(_INDIVIDUAL_NAME.search(json.dumps(r["links"]).upper()) for r in recs),
         "aucun propriétaire nommé dans la sortie"),
    ]


def check_columns(columns: list[str]) -> tuple[str, bool, str]:
    wanted = load_sources()[SOURCE].expected_columns
    missing = [c for c in sorted(set(wanted) | set(COLUMNS)) if c not in columns]
    return f"schema:{SOURCE}", not missing, f"colonnes manquantes : {missing}" if missing else "colonnes attendues présentes"


def read_rows(path: Path) -> tuple[list[str], list[dict]]:
    con = connect()
    columns = [r[0] for r in con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]).fetchall()]
    if not set(COLUMNS) <= set(columns):
        return columns, []
    cur = con.execute(f"SELECT {', '.join(COLUMNS)} FROM read_parquet(?) WHERE code_insee = '33063'", [str(path)])
    return columns, [dict(zip(COLUMNS, r)) for r in cur.fetchall()]


def run(dest: Path = FILE) -> list[tuple[str, bool, str]]:
    """Derive from the latest snapshot and write `dest`, only if every check passes."""
    path, man = require(SOURCE)
    columns, rows = read_rows(path)
    results = [check_columns(columns)]
    if not results[0][1]:
        return results
    records, stats = derive(rows, load_sources()[SOURCE].url)
    doc = {"methodVersion": METHOD_VERSION, "generatedAt": now_iso(),
           "sources": {SOURCE: {"sha256": man.sha256, "lastUpdated": man.lastUpdated, "fetchedAt": man.fetchedAt}},
           "records": records}
    results += verify(doc)
    results.append(("biens:comptes", True, ", ".join(f"{k} {v}" for k, v in stats.items())))
    results += [("biens:propriétaire-principal", True, f"{n} locaux : {name} ({siren})") for siren, name, n in owner_summary(rows)]
    if all(ok for _, ok, _ in results):
        doc["records"] = owners(rows) + records
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    return results
