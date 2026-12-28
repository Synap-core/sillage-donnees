"""`sillage propriete`: qui contrôle les entreprises suivies ? → out/maison/propriete.parquet + out/pages/propriete.json
(contract/propriete.ts).

Source : les copies complètes (« golden copy ») de GLEIF, le registre mondial des identifiants d'entités juridiques
(LEI), licence CC0 : le fichier des entités (niveau 1), celui des liens de consolidation (niveau 2, « rr ») et celui des
raisons d'absence de lien (niveau 2, « repex »). Trois fichiers zip, environ 580 Mo, lus en flux, sans IA.

CE QUE DIT GLEIF, ET CE QU'IL NE DIT PAS. Un lien « A est consolidée par B » veut dire que B intègre les comptes de A :
c'est du contrôle comptable, pas une part de capital. Un fonds géré par B (`IS_FUND-MANAGED_BY`) n'est pas un lien de
propriété et n'est jamais lu ici. Une raison d'absence (`NON_PUBLIC`, `NATURAL_PERSONS`...) ne veut pas dire « pas de
mère » : elle dit pourquoi GLEIF n'en donne pas. Un nom de personne n'est jamais publié : les raisons restent des codes,
et le nom d'une mère entrepreneur individuel est effacé.

La page n'est écrite que si tous les contrôles passent (`verify`) ; une copie qui change de forme, ou dont le nombre de
lignes ne correspond pas à celui que GLEIF annonce, arrête la mise à jour.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import models_propriete as m
from .check import FORBIDDEN_WORDS
from .config import OUT, RAW, USER_AGENT
from .siren import clean_siren  # noqa: F401  (re-exported)
from . import dirigeants as dg
from .snapshot import download, now_iso

FILE = OUT / "pages" / "propriete.json"
PARQUET = OUT / "maison" / "propriete.parquet"
SNAP = RAW / "propriete"
MAX_BYTES = 1_500_000
LATEST = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest"
API = "https://api.gleif.org/api/v1"
STORE = "https://jke9uhyupfqpiggz.public.blob.vercel-storage.com"  # le magasin public ; SILLAGE_DATA_URL le remplace
# Les deux registres français dont GLEIF recopie l'identifiant, qui est le SIREN : le répertoire Sirene de l'Insee (RA000189) et le
# registre du commerce et des sociétés (RA000192, écrit souvent avec des espaces : « 542 107 651 »). Les fonds ont un autre registre
# (RA000190, un code de fonds) : leur numéro n'est pas un SIREN, même s'il a neuf chiffres.
FR_AUTHORITIES = {"RA000189", "RA000192"}
MIN_TRACKED = 1000  # un index de moins de 1 000 entreprises est une lecture cassée (il en a 1 528)
CHAIN_MAX = 8
Result = tuple[str, bool, str]

DIRECT, ULTIMATE = "directe", "ultime"
EDGE_KIND = {"IS_DIRECTLY_CONSOLIDATED_BY": DIRECT, "IS_ULTIMATELY_CONSOLIDATED_BY": ULTIMATE}
EXC_KIND = {"DIRECT_ACCOUNTING_CONSOLIDATION_PARENT": DIRECT, "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT": ULTIMATE}
NOT_DECLARED = "NON_DECLARE"

# Les raisons de GLEIF, dites simplement. Une raison n'est jamais lue comme « pas de mère ».
REASONS = {
    "NON_PUBLIC": "L'information existe mais GLEIF ne la rend pas publique.",
    "NO_LEI": "La société qui la consolide n'a pas d'identifiant GLEIF : son nom n'est pas dans cette base.",
    "NATURAL_PERSONS": "Elle est consolidée par une ou plusieurs personnes physiques : GLEIF ne donne pas leur nom.",
    "NO_KNOWN_PERSON": "GLEIF déclare qu'aucune personne ni société ne consolide ses comptes.",
    "NON_CONSOLIDATING": "Ses comptes ne sont consolidés dans ceux d'aucune autre entité.",
    "CONSENT_NOT_OBTAINED": "Non publié : l'accord de la société mère n'a pas été obtenu.",
    "DISCLOSURE_DETRIMENTAL": "Non publié : la déclarer causerait un tort à l'entité, dit-elle.",
    "BINDING_LEGAL_COMMITMENTS": "Non publié : un engagement légal l'interdit.",
    "LEGAL_OBSTACLES": "Non publié : un obstacle légal l'interdit.",
    "DETRIMENT_NOT_EXCLUDED": "Non publié : un tort à l'entité n'est pas exclu.",
    NOT_DECLARED: "GLEIF n'a ni lien ni raison pour cette entité : la déclaration manque.",
}

ENTITY_COLUMNS = ["LEI", "Entity.LegalName", "Entity.LegalAddress.Country", "Entity.RegistrationAuthority.RegistrationAuthorityID",
                  "Entity.RegistrationAuthority.RegistrationAuthorityEntityID", "Entity.EntityCategory", "Entity.EntityStatus",
                  "Registration.RegistrationStatus"]
EDGE_COLUMNS = ["Relationship.StartNode.NodeID", "Relationship.StartNode.NodeIDType", "Relationship.EndNode.NodeID",
                "Relationship.EndNode.NodeIDType", "Relationship.RelationshipType", "Relationship.RelationshipStatus",
                *[f"Relationship.Period.{n}.{k}" for n in range(1, 6) for k in ("startDate", "endDate", "periodType")]]
EXC_COLUMNS = ["LEI", "Exception.Category", "Exception.Reason.1"]


class ShapeError(RuntimeError):
    """A golden copy whose columns are not the ones this reader was written for: the run stops."""


# ─── Reading the golden copies ─────────────────────────────────────────────────

@dataclass(frozen=True)
class Entity:
    lei: str
    name: str | None
    country: str | None
    category: str | None
    siren: str | None  # valid SIREN of an entity registered with the Insee, else None
    status: str | None
    registration: str | None


@dataclass(frozen=True)
class Edge:
    child: str
    parent: str
    kind: str  # directe | ultime
    since: str | None  # start of the relationship, ISO day
    accounts_to: str | None  # end of the last accounting period it was declared for


def _day(value: str | None) -> str | None:
    return value[:10] if value and re.match(r"\d{4}-\d{2}-\d{2}", value) else None


def _batches(fileobj, columns: list[str]):
    """Rows of a CSV as dicts of strings, read in batches (a 500 MB file never sits in memory)."""
    import pyarrow as pa
    import pyarrow.csv as pc

    try:
        reader = pc.open_csv(fileobj, read_options=pc.ReadOptions(block_size=1 << 24),
                             convert_options=pc.ConvertOptions(include_columns=columns, column_types={c: pa.string() for c in columns},
                                                               strings_can_be_null=True))
    except (pa.ArrowInvalid, pa.ArrowKeyError) as exc:
        raise ShapeError(f"colonnes attendues absentes de la copie de GLEIF : {str(exc)[:200]}") from None
    for batch in reader:
        cols = {name: batch.column(name).to_pylist() for name in columns}
        for i in range(batch.num_rows):
            yield {name: cols[name][i] for name in columns}


def read_edges(fileobj) -> tuple[list[Edge], int]:
    """The active consolidation links (direct and ultimate) of the `rr` file, and the number of rows read."""
    edges, rows = [], 0
    for r in _batches(fileobj, EDGE_COLUMNS):
        rows += 1
        kind = EDGE_KIND.get(r["Relationship.RelationshipType"] or "")
        if not kind or r["Relationship.RelationshipStatus"] != "ACTIVE":
            continue
        if r["Relationship.StartNode.NodeIDType"] != "LEI" or r["Relationship.EndNode.NodeIDType"] != "LEI":
            continue
        since = accounts = None
        for n in range(1, 6):
            typ = r[f"Relationship.Period.{n}.periodType"]
            if typ == "RELATIONSHIP_PERIOD":
                since = _day(r[f"Relationship.Period.{n}.startDate"])
            elif typ == "ACCOUNTING_PERIOD":
                end = _day(r[f"Relationship.Period.{n}.endDate"])
                accounts = max(filter(None, [accounts, end]), default=None)
        edges.append(Edge(r["Relationship.StartNode.NodeID"], r["Relationship.EndNode.NodeID"], kind, since, accounts))
    return edges, rows


def read_exceptions(fileobj) -> tuple[dict[tuple[str, str], str], int]:
    """(lei, directe|ultime) → raison, from the `repex` file. The references (they may name a person) are never read."""
    out, rows = {}, 0
    for r in _batches(fileobj, EXC_COLUMNS):
        rows += 1
        kind = EXC_KIND.get(r["Exception.Category"] or "")
        if kind and r["Exception.Reason.1"]:
            out[(r["LEI"], kind)] = r["Exception.Reason.1"]
    return out, rows


def read_entities(fileobj, parents: set[str]) -> tuple[dict[str, Entity], int]:
    """Every entity with a legal address in France, and every entity named as a parent; the file has 3.5 million rows."""
    out, rows = {}, 0
    for r in _batches(fileobj, ENTITY_COLUMNS):
        rows += 1
        country, lei = r["Entity.LegalAddress.Country"], r["LEI"]
        if country != "FR" and lei not in parents:
            continue
        siren = None
        if country == "FR" and r["Entity.RegistrationAuthority.RegistrationAuthorityID"] in FR_AUTHORITIES:
            siren = clean_siren(r["Entity.RegistrationAuthority.RegistrationAuthorityEntityID"])
        out[lei] = Entity(lei, r["Entity.LegalName"], country, r["Entity.EntityCategory"], siren,
                          r["Entity.EntityStatus"], r["Registration.RegistrationStatus"])
    return out, rows


# ─── The links ─────────────────────────────────────────────────────────────────

def _public_name(e: Entity | None) -> str | None:
    """Never the name of a person: an individual entrepreneur is registered under his or her own name."""
    return None if e is None or e.category == "SOLE_PROPRIETOR" else e.name


def edges_by_child(edges: list[Edge]) -> dict[tuple[str, str], list[Edge]]:
    out: dict[tuple[str, str], list[Edge]] = defaultdict(list)
    for e in edges:
        out[(e.child, e.kind)].append(e)
    return out


def link_rows(entities: dict[str, Entity], by_child: dict[tuple[str, str], list[Edge]], exceptions: dict[tuple[str, str], str],
              source_date: str) -> list[dict]:
    """One row per (French entity with a valid SIREN, level): a parent, or the reason there is none."""
    rows = []
    for lei, ent in sorted(entities.items()):
        if not ent.siren:
            continue
        for kind in (DIRECT, ULTIMATE):
            base = {"siren": ent.siren, "lei": lei, "nom": _public_name(ent), "categorie": ent.category, "statut_lei": ent.registration,
                    "relation": kind, "date_source": source_date, "qualite": None, "source": "gleif"}
            found = by_child.get((lei, kind), [])
            if found:
                for e in sorted(found, key=lambda x: x.parent):
                    p = entities.get(e.parent)
                    rows.append(base | {"mere_lei": e.parent, "mere_nom": _public_name(p), "mere_pays": p.country if p else None,
                                        "mere_siren": p.siren if p and p.country == "FR" else None,
                                        "mere_categorie": p.category if p else None, "raison_absence": None,
                                        "date_relation": e.since, "date_comptes": e.accounts_to})
            else:
                rows.append(base | {"mere_lei": None, "mere_nom": None, "mere_pays": None, "mere_siren": None, "mere_categorie": None,
                                    "raison_absence": exceptions.get((lei, kind), NOT_DECLARED), "date_relation": None, "date_comptes": None})
    return rows


COLUMNS = ["siren", "lei", "nom", "categorie", "statut_lei", "relation", "mere_lei", "mere_nom", "mere_pays", "mere_siren",
           "mere_categorie", "raison_absence", "date_relation", "date_comptes", "date_source", "qualite", "source"]
# `relation` is `directe` or `ultime` (GLEIF: the parent consolidates the accounts), `dirigee-par` or `administree-par` (the annuaire:
# a company is its president, manager or associate, or sits on its board). The last two never say who owns the capital.


def write_parquet(rows: list[dict], path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table({c: pa.array([r[c] for r in rows], type=pa.string()) for c in COLUMNS})
    tmp = path.with_suffix(".parquet.part")
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(path)


# ─── The tracked companies ─────────────────────────────────────────────────────

def read_tracked(client: httpx.Client, base: str | None = None) -> list[dict]:
    """{siren, name, total} of the companies the site follows (`companies/index.json` of the public store)."""
    base = (base or STORE).rstrip("/")
    live = client.get(f"{base}/current.json", headers={"cache-control": "no-cache"})
    live.raise_for_status()
    path = live.json()["files"]["companies/index.json"]
    rows = client.get(f"{base}/{path}").json()
    out = []
    for r in rows:
        siren = clean_siren(r.get("siren"))
        if siren:
            out.append({"siren": siren, "name": str(r["name"]), "total": float(r["total"])})
    if len(out) < MIN_TRACKED or len(out) < 0.99 * len(rows):
        raise RuntimeError(f"index des entreprises suivies illisible : {len(out)} SIREN valides sur {len(rows)}")
    return out


def _pick(candidates: list[Entity], linked: set[str]) -> Entity:
    """One LEI for a SIREN: an active, up-to-date one, one that has a link, the smallest code."""
    return sorted(candidates, key=lambda e: (e.registration != "ISSUED", e.status != "ACTIVE", e.lei not in linked, e.lei))[0]


def _node(lei: str, entities: dict[str, Entity], edge: Edge | None = None) -> dict:
    e = entities.get(lei)
    return {"lei": lei, "name": _public_name(e), "country": e.country if e else None,
            "siren": e.siren if e and e.country == "FR" else None, "category": e.category if e else None,
            "since": edge.since if edge else None, "accountsTo": edge.accounts_to if edge else None}


def reason(code: str | None) -> dict | None:
    return None if code is None else {"code": code, "label": REASONS.get(code, "Raison publiée par GLEIF, sans explication connue de Sillage.")}


def company_view(c: dict, entities: dict[str, Entity], by_child: dict[tuple[str, str], list[Edge]],
                 exceptions: dict[tuple[str, str], str], by_siren: dict[str, list[Entity]], linked: set[str] | None = None) -> dict:
    """The chain of one tracked company: direct parent, the parents above it, the ultimate parent, or why GLEIF gives none."""
    if linked is None:
        linked = {child for child, _ in by_child}
    cands = by_siren.get(c["siren"], [])
    out = {"siren": c["siren"], "name": c["name"], "total": c["total"], "lei": None, "category": None, "status": "sans-lei",
           "direct": None, "ultimate": None, "chain": [], "reasonDirect": None, "reasonUltimate": None}
    if not cands:
        return out
    ent = _pick(cands, linked)
    out["lei"], out["category"] = ent.lei, ent.category
    direct = sorted(by_child.get((ent.lei, DIRECT), []), key=lambda e: e.parent)
    ult = sorted(by_child.get((ent.lei, ULTIMATE), []), key=lambda e: e.parent)
    if direct:
        out["direct"] = _node(direct[0].parent, entities, direct[0])
    if ult:
        out["ultimate"] = _node(ult[0].parent, entities, ult[0])
    if not direct:
        out["reasonDirect"] = reason(exceptions.get((ent.lei, DIRECT), NOT_DECLARED))
    if not ult:
        out["reasonUltimate"] = reason(exceptions.get((ent.lei, ULTIMATE), NOT_DECLARED))
    # the chain climbs the direct links; it stops at the first company with none, or at a loop
    seen, cur = {ent.lei}, direct[0] if direct else None
    while cur and len(out["chain"]) < CHAIN_MAX and cur.parent not in seen:
        out["chain"].append(_node(cur.parent, entities, cur))
        seen.add(cur.parent)
        nxt = sorted(by_child.get((cur.parent, DIRECT), []), key=lambda e: e.parent)
        cur = nxt[0] if nxt else None
    out["status"] = "relie" if (direct or ult) else "sans-lien"
    return out


def index_by_siren(entities: dict[str, Entity]) -> dict[str, list[Entity]]:
    out: dict[str, list[Entity]] = defaultdict(list)
    for e in entities.values():
        if e.siren:
            out[e.siren].append(e)
    return out


def _top(v: dict) -> dict | None:
    return v["ultimate"] or (v["chain"][-1] if v["chain"] else v["direct"])


def coverage(views: list[dict], perimeter: dict) -> dict:
    total = sum(v["total"] for v in views)
    amount = lambda sel: round(sum(v["total"] for v in views if sel(v)), 2)  # noqa: E731
    relie = lambda v: v["status"] == "relie"  # noqa: E731
    by_reason: dict[str, dict] = {}
    for v in views:
        if v["status"] != "sans-lien":
            continue
        code = (v["reasonUltimate"] or v["reasonDirect"])["code"]  # the ultimate parent's reason first: it is the one that says who controls
        row = by_reason.setdefault(code, {"code": code, "label": REASONS.get(code, code), "companies": 0, "amount": 0.0})
        row["companies"] += 1
        row["amount"] = round(row["amount"] + v["total"], 2)
    countries: dict[str, dict] = {}
    for v in views:
        top = _top(v)
        if v["status"] == "relie" and top and top["country"]:
            row = countries.setdefault(top["country"], {"country": top["country"], "companies": 0, "amount": 0.0})
            row["companies"] += 1
            row["amount"] = round(row["amount"] + v["total"], 2)
    return {
        "tracked": len(views), "withLei": sum(v["lei"] is not None for v in views), "linked": sum(map(relie, views)),
        "linkedDirect": sum(v["direct"] is not None for v in views), "linkedUltimate": sum(v["ultimate"] is not None for v in views),
        "withoutLei": sum(v["status"] == "sans-lei" for v in views),
        "withoutLink": sum(v["status"] == "sans-lien" for v in views),
        "foreignTop": sum(bool(relie(v) and (_top(v) or {}).get("country") not in (None, "FR")) for v in views),
        "frenchTop": sum(bool(relie(v) and (_top(v) or {}).get("country") == "FR") for v in views),
        "amount": {"total": round(total, 2), "linked": amount(relie), "withoutLink": amount(lambda v: v["status"] == "sans-lien"),
                   "withoutLei": amount(lambda v: v["status"] == "sans-lei"),
                   "foreignTop": amount(lambda v: relie(v) and (_top(v) or {}).get("country") not in (None, "FR")),
                   "frenchTop": amount(lambda v: relie(v) and (_top(v) or {}).get("country") == "FR")},
        "byReason": sorted(by_reason.values(), key=lambda r: (-r["companies"], r["code"])),
        "byCountry": sorted(countries.values(), key=lambda r: (-r["companies"], r["country"])),
        "perimeter": perimeter,
    }


# ─── The companies that direct: a second source, kept apart ────────────────────

LEADER_RELATION = {"dirige": "dirigee-par", "siege": "administree-par"}


def _leader(link: dict) -> dict:
    return {"siren": link["siren"], "name": link["name"], "quality": link["quality"], "role": link["role"]}


def direction_view(siren: str, cache: dict) -> dict:
    """What the annuaire says: companies that are president, manager or associate (`dirige`) or sit on the board (`siege`), and the chain."""
    entry = cache.get(siren)
    chain = dg.chain_of(siren, cache)
    status = "non-trouvee" if entry is None or not entry.get("found") else ("dirigee" if chain else "sans-societe")
    return {"status": status, "leaders": [_leader(x) for x in dg.leaders(siren, cache)], "chain": [{**_leader(x), "level": x["level"]} for x in chain],
            "top": ({**_leader(chain[-1]), "level": chain[-1]["level"]} if chain else None)}


def combined_chain(siren: str, cache: dict, entities: dict[str, Entity], by_child, by_siren, linked: set[str]) -> list[dict]:
    """The chain read from both sources, each step saying which one gives it: the GLEIF consolidation parent when there is one,
    else the company that directs. A foreign parent ends the chain (it has no SIREN to climb with). At most six steps."""
    out, seen, cur = [], {siren}, siren
    for level in range(1, dg.MAX_LEVELS + 1):
        cands = by_siren.get(cur, [])
        edge = None
        if cands:
            lei = _pick(cands, linked).lei
            direct = sorted(by_child.get((lei, DIRECT), []), key=lambda e: e.parent)
            edge = direct[0] if direct else None
        if edge:
            p = entities.get(edge.parent)
            nxt = p.siren if p and p.country == "FR" else None
            if nxt in seen:  # it points back to a company already in the chain: cut before repeating it
                break
            out.append({"source": "gleif", "relation": "consolidee-par", "level": level, "siren": nxt,
                        "lei": edge.parent, "name": _public_name(p), "country": p.country if p else None, "quality": None})
        else:
            link = next((x for x in dg.leaders(cur, cache) if x["role"] == "dirige"), None)
            if not link or link["siren"] in seen:
                break
            out.append({"source": "annuaire", "relation": "dirigee-par", "level": level, "siren": link["siren"], "lei": None, "name": link["name"],
                        "country": "FR", "quality": link["quality"]})
            nxt = link["siren"]
        if not nxt:
            break
        seen.add(nxt)
        cur = nxt
    return out


def agreement(view: dict, direction: dict) -> str:
    """Do the two sources name the same mother? `meme-mere`: the GLEIF direct parent is the company that directs. `meme-groupe`: one
    appears in the other's chain. `differentes`: both name a mother, not the same. Else which source is alone, or `aucune`."""
    has_g, has_d = view["status"] == "relie", direction["status"] == "dirigee"
    if not has_g and not has_d:
        return "aucune"
    if has_g != has_d:
        return "gleif-seule" if has_g else "direction-seule"
    first = direction["chain"][0]["siren"]
    if view["direct"] and view["direct"]["siren"] == first:
        return "meme-mere"
    g = {n["siren"] for n in [*view["chain"], view["ultimate"], view["direct"]] if n and n["siren"]}
    if g & {x["siren"] for x in direction["chain"]}:
        return "meme-groupe"
    return "differentes"


def direction_rows(cache: dict, names: dict[str, str], leis: dict[str, str]) -> list[dict]:
    """One row per link of the annuaire, for every company asked (those followed and the ones climbed to)."""
    rows = []
    for siren, entry in sorted(cache.items()):
        for link in (entry or {}).get("links", []):
            rows.append({"siren": siren, "lei": leis.get(siren), "nom": names.get(siren), "categorie": None, "statut_lei": None,
                         "relation": LEADER_RELATION[link["role"]], "mere_lei": None, "mere_nom": link["name"], "mere_pays": "FR",
                         "mere_siren": link["siren"], "mere_categorie": None, "raison_absence": None, "date_relation": None,
                         "date_comptes": None, "date_source": entry["at"], "qualite": link["quality"], "source": "annuaire"})
    return rows


def sources_coverage(views: list[dict]) -> dict:
    g = lambda v: v["status"] == "relie"  # noqa: E731
    d = lambda v: v["direction"]["status"] == "dirigee"  # noqa: E731
    amt = lambda sel: round(sum(v["total"] for v in views if sel(v)), 2)  # noqa: E731
    ag = Counter(v["agreement"] for v in views)
    return {"gleif": sum(map(g, views)), "direction": sum(map(d, views)), "both": sum(g(v) and d(v) for v in views),
            "either": sum(g(v) or d(v) for v in views), "none": sum(not g(v) and not d(v) for v in views),
            "amount": {"gleif": amt(g), "direction": amt(d), "both": amt(lambda v: g(v) and d(v)), "either": amt(lambda v: g(v) or d(v)),
                       "none": amt(lambda v: not g(v) and not d(v))},
            "sameMother": ag["meme-mere"], "sameGroup": ag["meme-groupe"], "different": ag["differentes"], "onlyGleif": ag["gleif-seule"],
            "onlyDirection": ag["direction-seule"], "neither": ag["aucune"]}


LIMITS = [
    "GLEIF dit qui consolide les comptes d'une société, c'est-à-dire qui la contrôle. Il ne dit pas qui détient quelle part du capital.",
    "Une raison d'absence (par exemple « information non publique ») ne veut pas dire que la société n'a pas de mère : elle dit pourquoi GLEIF n'en donne pas.",
    "Seules les sociétés qui ont demandé un identifiant GLEIF y figurent, surtout les grands groupes, les banques et les sociétés cotées. Beaucoup de petites sociétés suivies n'y sont pas : cela ne dit rien de leur propriétaire.",
    "Les fonds ont aussi un identifiant : les liens « géré par » ne sont pas des liens de propriété et ne sont pas lus.",
    "Quand la mère est une personne, GLEIF n'en donne pas le nom et Sillage n'en publie aucun.",
    "La date d'un lien est celle de son début déclaré ; l'information peut être plus ancienne que la copie de GLEIF.",
    "La seconde source, l'annuaire des entreprises, dit quelle société DIRIGE une autre (présidente, gérante, associée) ou y siège (administratrice). Une société qui dirige est très souvent la mère, mais ce n'est pas une preuve de capital : ces liens restent à part de ceux de GLEIF.",
    "Les dirigeants qui sont des personnes ne sont ni lus ni gardés ni publiés. Seules les sociétés qui ont un SIREN valide figurent dans la direction.",
    "Quand l'annuaire et GLEIF nomment deux sociétés différentes, Sillage les montre toutes les deux sans choisir.",
]


def derive(entities: dict[str, Entity], edges: list[Edge], exceptions: dict[tuple[str, str], str], tracked: list[dict],
           listing: dict, generated_at: str | None = None, fetched_at: str | None = None,
           leadership: dict | None = None) -> tuple[bytes, list[dict]]:
    """The page and the rows of the table, from what was read. `listing` = {date, url, records}; `leadership` = {cache, date}: the
    companies that direct (src/sillage/dirigeants.py), a second source that stays apart from GLEIF's links."""
    leadership = leadership or {"cache": {}, "date": listing["date"]}
    cache = leadership["cache"]
    stamp = generated_at or now_iso()
    by_child = edges_by_child(edges)
    rows = link_rows(entities, by_child, exceptions, listing["date"])
    by_siren = index_by_siren(entities)
    linked = {child for child, _ in by_child}
    views = [company_view(c, entities, by_child, exceptions, by_siren, linked) for c in sorted(tracked, key=lambda c: (-c["total"], c["siren"]))]
    for v in views:
        v["direction"] = direction_view(v["siren"], cache)
        v["combined"] = combined_chain(v["siren"], cache, entities, by_child, by_siren, linked)
        v["agreement"] = agreement(v, v["direction"])
    names = {c["siren"]: c["name"] for c in tracked} | {x["siren"]: x["name"] for e in cache.values() for x in (e or {}).get("links", [])}
    leis = {sr: _pick(by_siren[sr], linked).lei for sr in cache if sr in by_siren}
    rows = rows + direction_rows(cache, names, leis)
    perimeter = {"frEntities": sum(1 for e in entities.values() if e.siren), "frLinks": sum(1 for r in rows if r["mere_lei"]),
                 "frDirectLinks": sum(1 for r in rows if r["mere_lei"] and r["relation"] == DIRECT),
                 "frWithReason": sum(1 for r in rows if r["raison_absence"])}
    doc = {"version": m.PROPRIETE_VERSION, "generatedAt": stamp,
           "source": {"id": "propriete-gleif", "label": "GLEIF, copies complètes des identifiants d'entités juridiques (niveaux 1 et 2)",
                      "publisher": "Fondation GLEIF", "url": "https://www.gleif.org/en/lei-data/gleif-golden-copy",
                      "licence": "CC0 (domaine public)", "date": listing["date"], "fetchedAt": (fetched_at or stamp)[:10]},
           "directionSource": {"id": "propriete-annuaire", "label": "Annuaire des entreprises : sociétés qui dirigent une société (président, gérant, associé, administrateur)",
                               "publisher": "Annuaire des entreprises (DINUM), d'après le registre du commerce et des sociétés", "url": "https://recherche-entreprises.api.gouv.fr",
                               "licence": "Licence Ouverte 2.0", "date": leadership["date"], "fetchedAt": leadership["date"]},
           "coverage": coverage(views, perimeter) | {"sources": sources_coverage(views)}, "reasons": [{"code": k, "label": v} for k, v in REASONS.items()],
           "companies": views, "limits": LIMITS}
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode(), rows


# ─── Checks ────────────────────────────────────────────────────────────────────

def verify(body: bytes, today: dt.date | None = None) -> list[Result]:
    today = today or dt.date.today()
    out: list[Result] = [("propriete:taille", len(body) <= MAX_BYTES, f"{len(body)} octets")]
    try:
        page = m.ProprieteFile.model_validate(json.loads(body))
    except ValueError as exc:
        return [*out, ("propriete:contrat", False, str(exc)[:300])]
    out.append(("propriete:contrat", page.version == m.PROPRIETE_VERSION, f"contract/propriete.ts v{m.PROPRIETE_VERSION}"))
    cs = page.companies
    bad = [c.siren for c in cs if clean_siren(c.siren) != c.siren]
    out.append(("propriete:siren", not bad and len({c.siren for c in cs}) == len(cs), "SIREN valides et uniques" if not bad else f"SIREN faux : {bad[:3]}"))
    order = [(-c.total, c.siren) for c in cs]
    out.append(("propriete:ordre", order == sorted(order), "entreprises triées par montant puis SIREN"))
    shape = [c.siren for c in cs if (c.status == "relie") != bool(c.direct or c.ultimate)
             or (c.status == "sans-lei") != (c.lei is None)
             or (c.status == "sans-lien" and not (c.reasonDirect or c.reasonUltimate))]
    out.append(("propriete:cohérence", not shape, "état, liens et raisons s'accordent" if not shape else f"incohérent : {shape[:3]}"))
    c = page.coverage
    exact = (c.tracked == len(cs) and c.withLei == sum(x.lei is not None for x in cs) and c.linked == sum(x.status == "relie" for x in cs)
             and c.withoutLei + c.withoutLink + c.linked == c.tracked)
    out.append(("propriete:couverture", exact and c.tracked >= MIN_TRACKED, f"{c.tracked} entreprises, {c.withLei} avec identifiant, {c.linked} reliées"))
    amounts = c.amount
    out.append(("propriete:montants", abs(amounts.total - sum(x.total for x in cs)) < 1 and abs(amounts.linked + amounts.withoutLink + amounts.withoutLei - amounts.total) < 1,
                "les montants reliés, sans lien et sans identifiant font le total"))
    # a French register where a tenth of the links vanish, or nobody is linked, is a half-read file
    out.append(("propriete:périmètre", c.perimeter.frLinks > 0 and c.perimeter.frEntities > 0 and c.linked > 0,
                f"{c.perimeter.frEntities} entités françaises, {c.perimeter.frLinks} liens"))
    persons = [x.siren for x in cs for n in [x.direct, x.ultimate, *x.chain] if n and n.category == "SOLE_PROPRIETOR" and n.name]
    out.append(("propriete:personnes", not persons, "aucun nom d'entrepreneur individuel" if not persons else f"nom à effacer : {persons[:3]}"))
    # the second source: companies only, valid SIREN, a chain that climbs without a loop, each step labelled with its source
    bad_dir, bad_comb = [], []
    for x in cs:
        d = x.direction
        sirens = [n.siren for n in d.chain]
        ok = (d.status in ("dirigee", "sans-societe", "non-trouvee") and (d.status == "dirigee") == bool(d.chain) and len(d.chain) <= dg.MAX_LEVELS
              and [n.level for n in d.chain] == list(range(1, len(d.chain) + 1)) and len(set([x.siren, *sirens])) == len(sirens) + 1
              and all(clean_siren(n.siren) == n.siren and n.role == "dirige" and n.quality and n.name for n in d.chain)
              and all(clean_siren(n.siren) == n.siren and n.role in dg.ROLES and n.quality and n.name for n in d.leaders)
              and (d.top == d.chain[-1] if d.chain else d.top is None))
        steps = x.combined
        ok_c = (len(steps) <= dg.MAX_LEVELS and [t.level for t in steps] == list(range(1, len(steps) + 1))
                and all((t.source, t.relation) in (("gleif", "consolidee-par"), ("annuaire", "dirigee-par")) for t in steps)
                and all(t.source == "gleif" or (clean_siren(t.siren) == t.siren and t.quality and t.name) for t in steps)
                and all(t.source == "annuaire" or t.quality is None for t in steps))
        bad_dir += [] if ok else [x.siren]
        bad_comb += [] if ok_c else [x.siren]
        if x.agreement not in ("meme-mere", "meme-groupe", "differentes", "gleif-seule", "direction-seule", "aucune"):
            bad_dir.append(x.siren)
    out.append(("propriete:direction", not bad_dir, "directions : sociétés à SIREN valide, chaînes sans boucle" if not bad_dir else f"direction incohérente : {bad_dir[:3]}"))
    out.append(("propriete:chaîne-mixte", not bad_comb, "chaque maillon dit sa source" if not bad_comb else f"chaîne mixte incohérente : {bad_comb[:3]}"))
    sc = c.sources
    g_n, d_n = sum(x.status == "relie" for x in cs), sum(x.direction.status == "dirigee" for x in cs)
    both = sum(x.status == "relie" and x.direction.status == "dirigee" for x in cs)
    exact_s = (sc.gleif == g_n and sc.direction == d_n and sc.both == both and sc.either == g_n + d_n - both and sc.none == len(cs) - sc.either
               and abs(sc.amount.gleif - amounts.linked) < 1 and sc.amount.both <= min(sc.amount.gleif, sc.amount.direction) + 1
               and abs(sc.amount.either - (sc.amount.gleif + sc.amount.direction - sc.amount.both)) < 1
               and abs(sc.amount.none + sc.amount.either - amounts.total) < 1
               and sc.sameMother + sc.sameGroup + sc.different == sc.both and sc.onlyGleif == g_n - both and sc.onlyDirection == d_n - both
               and sc.neither == sc.none and sc.direction > 0)  # no company directs any of them: the annuaire was not read
    out.append(("propriete:sources", exact_s, f"GLEIF {sc.gleif}, direction {sc.direction}, les deux {sc.both}, aucune {sc.none}" if exact_s else "comptes des deux sources faux"))
    ds = page.directionSource
    out.append(("propriete:source-direction", bool(ds.licence and ds.url.startswith("https://")) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ds.date) is not None
                and (today - dt.date.fromisoformat(ds.date)).days <= 3, f"annuaire lu le {ds.date}"))
    texts = [*page.limits, *(r.label for r in page.reasons), *(r.label for r in c.byReason)]
    badw = [t for t in texts if FORBIDDEN_WORDS.search(t)]
    out.append(("propriete:vocabulaire", not badw, "vocabulaire factuel" if not badw else f"mot interdit : {badw[:2]}"))
    s = page.source
    out.append(("propriete:source", bool(s.licence and s.url.startswith("https://")) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.date or "") is not None
                and (today - dt.date.fromisoformat(s.date)).days <= 14, f"copie GLEIF du {s.date}"))
    return out


# ─── Download and run ──────────────────────────────────────────────────────────

def listing(client: httpx.Client) -> dict:
    d = client.get(LATEST).json()["data"]
    out = {"date": d["publish_date"][:10]}
    for key in ("lei2", "rr", "repex"):
        f = d[key]["full_file"]["csv"]
        out[key] = {"url": f["url"], "records": int(f["record_count"]), "version": f.get("cdf_version")}
    return out


def _open_csv(zip_path: Path):
    z = zipfile.ZipFile(zip_path)
    names = [n for n in z.namelist() if n.endswith(".csv")]
    if len(names) != 1:
        raise ShapeError(f"{zip_path.name} : un seul fichier csv attendu, trouvé {names}")
    return z.open(names[0])


def read_all(folder: Path, info: dict):
    """Read the three files; a file whose row count is not the one GLEIF announces stops the run."""
    with _open_csv(folder / "rr.zip") as fh:
        edges, n_rr = read_edges(fh)
    with _open_csv(folder / "repex.zip") as fh:
        exceptions, n_rep = read_exceptions(fh)
    with _open_csv(folder / "lei2.zip") as fh:
        entities, n_lei = read_entities(fh, {e.parent for e in edges})
    for key, n in (("rr", n_rr), ("repex", n_rep), ("lei2", n_lei)):
        if n != info[key]["records"]:
            raise RuntimeError(f"GLEIF {key} : {n} lignes lues, {info[key]['records']} annoncées : copie incomplète")
    return entities, edges, exceptions


def fetch(info: dict, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for key in ("rr", "repex", "lei2"):
        print(f"  {key} ...", flush=True)
        download(info[key]["url"], folder / f"{key}.zip")


def run(dest: Path | None = None, parquet: Path | None = None, offline: bool = False, today: dt.date | None = None) -> list[Result]:
    """Download (or read the newest snapshot), derive, check; write the page and the table only if every check passes."""
    import os

    today = today or dt.date.today()
    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=30.0), headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
            if offline:
                folder = sorted(p for p in SNAP.iterdir() if (p / "listing.json").exists())[-1]
                info = json.loads((folder / "listing.json").read_text())
            else:
                info = listing(client)
                folder = SNAP / info["date"]
                fetch(info, folder)
                (folder / "listing.json").write_text(json.dumps(info, indent=1))
            tracked = read_tracked(client, os.environ.get("SILLAGE_DATA_URL") or None)
        cache = dg.load_cache()
        if not offline:
            stats = dg.climb([c["siren"] for c in tracked], cache, today)
            if stats["errors"] > 0.05 * max(stats["asked"], 1):
                raise RuntimeError(f"annuaire des entreprises : {stats['errors']} réponses perdues sur {stats['asked']}")
            print(f"  annuaire : {stats['asked']} demandées, {stats['cached']} en cache, {stats['errors']} perdues ; qualités non classées : {stats['unknownQualities'][:6]}")
            dg.save_cache(cache)
        recent = {k: v for k, v in cache.items() if v and (today - dt.date.fromisoformat(v["at"])).days <= 60}
        entities, edges, exceptions = read_all(folder, info)
        body, rows = derive(entities, edges, exceptions, tracked, info, fetched_at=now_iso(), leadership={"cache": recent, "date": today.isoformat()})
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, httpx.HTTPError, zipfile.BadZipFile) as exc:  # ShapeError is a RuntimeError
        return [("propriete:lecture", False, f"{type(exc).__name__} : {str(exc)[:300]}")]
    results = verify(body, today)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        write_parquet(rows, parquet or PARQUET)
    return results
