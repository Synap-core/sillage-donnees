"""`sillage radar`: the Radar's two JSON files for the pod (out/pod/radar-deliberations.json, radar-elus.json).

Same shape as `economie`: pure functions over raw snapshots, a verify() gate, nothing written when one check fails.
Both files use one generic format that a single sync reads for every source:

    {"methodVersion", "generatedAt", "sources": {id: {sha256, lastUpdated, fetchedAt}},
     "records": [{externalId, profileSlug, title, properties, links: {field: externalId}, space, provenance}]}

Rules that keep the Radar a record of public facts only:

- an official is a public name and a mandate. Birth dates are read only to tell two homonyms apart, in memory;
  they reach no record, no id, no log line (verify() scans the output for every one it saw);
- `elus-deportes` is filled only when the deliberation's own text says « non participation au vote de <noms> ».
  Absence of the text proves nothing and fills nothing; being absent from the room (« quitté la séance ») is not it;
- no amount, no beneficiary, no rapporteur: the sources publish none (the "rapporteur" column is a commission);
- a deliberation enters the pod only when its title speaks of a lease, rent, occupation, sale, cession or a
  transfer of property; the rule that matched is written on the record (`provenance.rules`).
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable, Iterator

from . import sobre
from .config import OUT
from .manifest import load_sources
from .snapshot import now_iso, require

METHOD_VERSION = 1
DIR = OUT / "pod"
FILE_DELIB, FILE_ELUS = DIR / "radar-deliberations.json", DIR / "radar-elus.json"
SRC_DELIB = {"bordeaux": "bordeaux-deliberations", "bordeaux-metropole": "bordeaux-metropole-deliberations"}
SRC_CM, SRC_EPCI, SRC_MAIRES = "rne-conseillers-municipaux", "rne-conseillers-communautaires", "rne-maires"
RNE_URL = "https://www.data.gouv.fr/datasets/5c34c4d1634f4173183a64f1/"
INSEE_BORDEAUX, SIREN_METROPOLE = "33063", "243300316"
NIVEAUX = {"commune", "intercommunalite", "departement", "region", "national", "europeen", "gouvernement"}  # pod enum

# slug -> (name in the source's own column, display name)
COLLECTIVITES = {"bordeaux": ("Ville de Bordeaux", "Ville de Bordeaux"),
                 "bordeaux-metropole": ("Bordeaux Métropole", "Bordeaux Métropole")}
FIELDS = {"deliberation": {"date-seance", "objet", "elus-deportes", "source-url"},  # the pod's fields we fill, no others
          "mandate": {"fonction", "niveau", "debut", "source-url"}, "person": set(), "company": set()}
# The same organisations own premises (biens.py) and sign contracts (DECP): one identity for all, their SIREN.
SIREN = {"bordeaux": "213300635", "bordeaux-metropole": "243300316"}


def collectivite_id(slug: str) -> str:
    return f"insee-siren:{SIREN[slug]}"

# Title words, matched on the title lowercased and stripped of accents. First column: the name written on the record.
RULES: list[tuple[str, re.Pattern]] = [(name, re.compile(p)) for name, p in [
    ("bail", r"\bbail\b|\bbaux\b|\bemphyteo"),
    ("location", r"\blocation|\bloyer|\bloue\b"),
    ("occupation", r"\boccupation"),
    ("cession", r"\bcession|\bcede\b"),
    ("vente", r"\bvente|\bvendre\b|\bvend\b"),
    ("transfert-de-bien", r"transfert de propriete|\btransfert\b.*\b(terrain|parcelle|immeuble|bien|domaine|propriete)"),
    ("mise-a-disposition-de-bien", r"mise a disposition (de|d')\s*(.{0,40}\b)?(local|locaux|terrain|immeuble|batiment|bien|parcelle|salle|logement|foncier)"),
    ("echange-de-bien", r"\bechange (de|d')\s*(terrain|parcelle|bien|immeuble)"),
]]


def _plain(s: str) -> str:
    return unicodedata.normalize("NFKD", s.lower()).encode("ascii", "ignore").decode()


def matched_rules(title: str) -> list[str]:
    t = _plain(title)
    return [name for name, rx in RULES if rx.search(t)]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _plain(s)).strip("-")


def _words(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


# ─── Reading ───────────────────────────────────────────────────────────────────

def read_rows(path: Path, keep: Callable[[dict], bool] = lambda r: True) -> Iterator[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if keep(r):
                yield r


def header(path: Path) -> list[str]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return next(csv.reader(f, delimiter=";"))


# ─── Deliberations ─────────────────────────────────────────────────────────────

_CIVIL = re.compile(r"^(?:(?:de|des|et|d')\s+)*(?:Messieurs|Monsieur|Mesdames|Madame|Mademoiselle|M\.|Mme|Mlle)\s+", re.I)
_NONPART = re.compile(r"non[\s-]*participation\s+au\s+vote\s+(?:de\s+|des\s+|d')\s*(.*)", re.I | re.S)


def non_participation(text: str) -> list[str]:
    """Names the free text says did not take part in the vote, as written (civility removed). Groups are not names."""
    names: list[str] = []
    for line in re.split(r"\\n|\n|\r", text or ""):
        m = _NONPART.search(line)
        if not m:
            continue
        rest = re.split(r"\ben ce qui concerne\b", m.group(1), flags=re.I)[0]
        if re.match(r"\s*(?:du\s+|des\s+)?groupes?\b", rest, re.I):
            continue
        for part in re.split(r",|\bet\b", rest):
            part = _words(part).strip(" .;")
            while (stripped := _CIVIL.sub("", part + " ")) != part + " " and stripped.strip() != part:
                part = stripped.strip()
            part = re.sub(r"^(?:de|et|d')\s+", "", part, flags=re.I).strip()
            if len(part.split()) >= 2 and part not in names:
                names.append(part)
    return names


def _clip(s: str, n: int = 150) -> str:
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def deliberations(rows: Iterable[dict], collectivite: str) -> tuple[list[dict], dict]:
    """Records of one collectivité's deliberations about property, and counts of what was left out."""
    label = COLLECTIVITES[collectivite][1]
    out, seen = [], Counter()
    for r in rows:
        seen["rows"] += 1
        date, num = r["tech_delibs_dde_dt_vote"].strip(), r["tech_delibs_dde_numero"].strip()
        if not date or _plain(r["tech_delibs_dde_resultat"]).startswith("retire"):
            seen["unvoted"] += 1  # postponed or withdrawn from the agenda: no decision to record
            continue
        title = _words(r["tech_delibs_dde_titre"])
        rules = matched_rules(title)
        if not rules:
            continue
        seen["property"] += 1
        props = {"date-seance": date, "objet": title, "source-url": r["delib_url"].strip()}
        names = non_participation(r["vote_complement"])
        if names:
            props["elus-deportes"] = names
            seen["withdrawal"] += 1
        out.append({
            "externalId": f"sillage-delib:{collectivite}:{num}:{date}", "profileSlug": "deliberation",
            "title": f"{label}, délibération {num} du {date} : {_clip(title)}",
            "properties": {k: v for k, v in props.items() if v},
            "links": {"collectivite": collectivite_id(collectivite)}, "space": "main",
            "provenance": {"source": SRC_DELIB[collectivite], "rules": rules},
        })
    return sorted(out, key=lambda x: x["externalId"]), dict(seen)


def collectivite_records() -> list[dict]:
    return [{"externalId": collectivite_id(slug), "profileSlug": "company", "title": name, "properties": {},
             "links": {}, "space": "main", "provenance": {"source": "collectivité", "rules": []}}
            for slug, (_, name) in COLLECTIVITES.items()]


# ─── Elected officials ─────────────────────────────────────────────────────────

NOM, PRENOM, NAISS, DEBUT, FONCTION = "Nom de l'élu", "Prénom de l'élu", "Date de naissance", "Date de début du mandat", "Libellé de la fonction"


def _who(r: dict) -> tuple[str, str, str]:
    return _words(r[NOM]), _words(r[PRENOM]), r[NAISS].strip()  # the birth date is a key in memory only


def elus(cm: list[dict], epci: list[dict], mai: list[dict]) -> tuple[list[dict], set[str], dict]:
    """People and mandates. Returns the records, every birth date seen (for the privacy check) and counts."""
    people = sorted({_who(r) for r in [*cm, *epci]}, key=lambda k: (_slug(f"{k[1]} {k[0]}"), k[2]))
    by_slug = Counter(_slug(f"{p} {n}") for n, p, _ in people)
    rank: Counter = Counter()
    pid, title = {}, {}
    for key in people:
        n, p, _ = key
        slug = _slug(f"{p} {n}")
        rank[slug] += 1
        homonym = by_slug[slug] > 1
        pid[key] = f"sillage-elu:{slug}" + (f"-{rank[slug]}" if homonym else "")
        title[key] = f"{p} {n}" + (f" (homonyme {rank[slug]})" if homonym else "")
    out = [{"externalId": pid[k], "profileSlug": "person", "title": title[k], "properties": {}, "links": {}, "space": "main",
            "provenance": {"source": "rne", "rules": []}} for k in people]
    for rows, level, slug, default in ((cm, "commune", "bordeaux", "Conseiller municipal"),
                                       (epci, "intercommunalite", "bordeaux-metropole", "Conseiller communautaire")):
        for r in rows:
            key = _who(r)
            out.append({
                "externalId": f"sillage-mandat:{pid[key].split(':', 1)[1]}:{slug}", "profileSlug": "mandate",
                "title": f"{title[key]}, {_words(r[FONCTION]) or default}, {COLLECTIVITES[slug][1]}",
                "properties": {k: v for k, v in {"fonction": _words(r[FONCTION]) or default, "niveau": level,
                                                 "debut": r[DEBUT].strip(), "source-url": RNE_URL}.items() if v},
                "links": {"elu": pid[key], "collectivite": collectivite_id(slug)}, "space": "main",
                "provenance": {"source": SRC_CM if level == "commune" else SRC_EPCI, "rules": []},
            })
    return sorted(out + collectivite_records(), key=lambda x: x["externalId"]), {k[2] for k in people}, {
        "persons": len(people), "homonyms": sum(1 for s, n in by_slug.items() if n > 1),
        "cm": len(cm), "epci": len(epci), "maires": len(mai)}


# ─── Gate ──────────────────────────────────────────────────────────────────────

def verify(name: str, doc: dict, secrets: Iterable[str] = ()) -> list[tuple[str, bool, str]]:
    recs = doc["records"]
    ids = {r["externalId"] for r in recs}
    out = []
    for field in ("externalId", "title"):
        vals = [r[field] for r in recs]
        dup = [v for v, n in Counter(vals).items() if n > 1][:2]
        out.append((f"radar:{name}:{field}-unique", not dup, f"{len(vals)} enregistrements" + (f", doublons : {sobre.shown(dup, 2)}" if dup else "")))
    broken = [(r["externalId"], f) for r in recs for f, t in r["links"].items() if t not in ids]
    out.append((f"radar:{name}:liens", not broken, "toutes les cibles existent" if not broken else f"cibles absentes {sobre.shown(broken)}"))
    bad = [r["externalId"] for r in recs if r["profileSlug"] == "mandate" and r["properties"].get("niveau") not in NIVEAUX]
    out.append((f"radar:{name}:niveau", not bad, "niveaux dans la liste du pod" if not bad else f"niveau inconnu {sobre.shown(bad)}"))
    dates = [r["externalId"] for r in recs for k in ("date-seance", "debut", "fin")
             if k in r["properties"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["properties"][k])]
    out.append((f"radar:{name}:dates", not dates, "dates ISO" if not dates else f"date invalide {sobre.shown(dates)}"))
    wrong = [r["externalId"] for r in recs if r["profileSlug"] == "deliberation" and not r["provenance"]["rules"]]
    out.append((f"radar:{name}:regle", not wrong, "chaque délibération porte sa règle" if not wrong else f"sans règle {sobre.shown(wrong)}"))
    extra = [(r["externalId"], k) for r in recs for k in r["properties"] if k not in FIELDS[r["profileSlug"]]]
    out.append((f"radar:{name}:champs", not extra, "uniquement les champs du pod" if not extra else f"champ hors liste {sobre.shown(extra)}"))
    text = json.dumps(doc, ensure_ascii=False)
    leaked = sum(1 for s in set(secrets) if s and s in text)
    out.append((f"radar:{name}:vie-privee", leaked == 0,
                f"{leaked} date(s) de naissance retrouvée(s) dans la sortie" if leaked else "aucune date de naissance dans la sortie"))
    return out


def _schema(sid: str, path: Path) -> tuple[str, bool, str]:
    missing = [c for c in load_sources()[sid].expected_columns if c not in header(path)]
    return f"schema:{sid}", not missing, f"colonnes manquantes : {missing}" if missing else "colonnes attendues présentes"


def _envelope(mans: dict, records: list[dict]) -> dict:
    return {"methodVersion": METHOD_VERSION, "generatedAt": now_iso(),
            "sources": {sid: {"sha256": m.sha256, "lastUpdated": m.lastUpdated, "fetchedAt": m.fetchedAt} for sid, m in mans.items()},
            "records": records}


def _count(sid: str, n: int) -> tuple[str, bool, str]:
    lo, hi = load_sources()[sid].reconciliation["count_between"]
    return f"radar:effectif:{sid}", lo <= n <= hi, f"{n} élus (attendu entre {lo} et {hi})"


def compute(paths: dict[str, Path], mans: dict) -> tuple[list[tuple[str, bool, str]], tuple[dict, dict] | None, dict]:
    """Every check and both documents from snapshot files (`paths`: source id -> file). Writes nothing."""
    results = [_schema(sid, p) for sid, p in paths.items()]
    if not all(ok for _, ok, _ in results):
        return results, None, {}
    drecs, counts = [], {}
    for slug, sid in SRC_DELIB.items():
        rows = list(read_rows(paths[sid]))
        wrong = [r["coll_nom"] for r in rows if r["coll_nom"] != COLLECTIVITES[slug][0]][:2]
        results.append((f"radar:collectivite:{sid}", not wrong, f"{len(rows)} lignes" + (f", autre collectivité {wrong}" if wrong else "")))
        recs, counts[slug] = deliberations(rows, slug)
        drecs += recs
    doc_d = _envelope({s: mans[s] for s in SRC_DELIB.values() if s in mans},
                      sorted(drecs + collectivite_records(), key=lambda x: x["externalId"]))
    cm = list(read_rows(paths[SRC_CM], lambda r: r["Code de la commune"] == INSEE_BORDEAUX))
    epci = list(read_rows(paths[SRC_EPCI], lambda r: r["N° SIREN"] == SIREN_METROPOLE))
    mai = list(read_rows(paths[SRC_MAIRES], lambda r: r["Code de la commune"] == INSEE_BORDEAUX))
    mayors = [_who(r) for r in cm if _words(r[FONCTION]).lower() == "maire"]
    results.append(("radar:maire:recoupement", sorted(_who(r) for r in mai) == sorted(mayors),
                    f"{len(mai)} maire(s) dans le fichier des maires, {len(mayors)} dans celui des conseillers"))
    erecs, births, counts["elus"] = elus(cm, epci, mai)
    doc_e = _envelope({s: mans[s] for s in (SRC_CM, SRC_EPCI, SRC_MAIRES) if s in mans}, erecs)
    results += verify("deliberations", doc_d) + verify("elus", doc_e, births)
    return results, (doc_d, doc_e), counts


def write(docs: tuple[dict, dict], dest: Path = DIR) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for f, d in zip(("radar-deliberations.json", "radar-elus.json"), docs):
        (dest / f).write_text(json.dumps(d, ensure_ascii=False, indent=1))


def run(dest: Path = DIR) -> tuple[list[tuple[str, bool, str]], dict]:
    """Derive both files from the latest snapshots; write them only if every check passes."""
    paths, mans = {}, {}
    for sid in (*SRC_DELIB.values(), SRC_CM, SRC_EPCI, SRC_MAIRES):
        paths[sid], mans[sid] = require(sid)
    results, docs, counts = compute(paths, mans)
    if docs is not None:
        results += [_count(SRC_CM, counts["elus"]["cm"]), _count(SRC_EPCI, counts["elus"]["epci"])]
        if all(ok for _, ok, _ in results):
            write(docs, dest)
    return results, counts
