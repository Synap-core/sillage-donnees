"""The leads (« pistes »): written rules run over the data house, each one a small file in `regles/`.

A lead describes a SITUATION in the data, never a person: no score, no accusing word, and it always carries its proof rows,
its arithmetic and the ordinary explanations. It is a thing to look at, not a finding. Leads name organisations, so they are
NEVER put in the public store: the service computes them on its server from the public tables and answers only with a key
(`service/pistes.py`); the weekly job only counts them per rule.

A rule is one TOML file (see regles/README.md for the model). Adding a rule is adding a file: nothing else to touch.
The rule's SQL reads the tables `organisations`, `argent`, `lieux`, `decisions`, `propriete`, `groupes` (one row per SIREN
that belongs to a group: accounting control only, source gleif) and `directions` (one row per SIREN run by a company: the annuaire,
a second source, never counted in a group) and returns one row per situation: `cle` (what makes it the same situation next week), `siren`
(the organisation it is about, if one), `lieu` (the commune code, if one), then any figures: they become the `calcul` and
fill the sentence. The SQL is ours, read from the repository: never a visitor's.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import duckdb


RULES_DIR = Path(__file__).parent / "regles"
# The same words as check.FORBIDDEN_WORDS (a test compares them): this module stays free of the build's own dependencies,
# because the service image carries it as it is.
FORBIDDEN_WORDS = re.compile(r"\b(conflits?|corruptions?|suspect\w*|suspicions?|fraud\w*)\b", re.I)
MAX_PROOFS = 8
MAX_PER_RULE = 5000  # a rule that returns more than that is a filter that does not filter: it fails, it is not cut
# Words that would turn a situation into an accusation, on top of check.FORBIDDEN_WORDS. Checked in every rule file and every sentence.
ACCUSING = re.compile(r"\b(abus\w*|favoritisme|collusion|entente|ententes|illegal\w*|illégal\w*|malversation\w*|d[ée]tournement\w*|"
                      r"pot[- ]de[- ]vin|n[ée]potisme|prise illégale|trafic\w*|escroqu\w*|coupable\w*|v[ée]reux|louche\w*|scandale\w*|"
                      r"anomalie suspecte|score|note de risque)\b", re.I)
NEEDS = ("organisations", "argent", "lieux", "decisions", "propriete")
Number = (int, float)


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    id: str
    titre: str
    cherche: str
    besoin: tuple[str, ...]
    explications: tuple[str, ...]
    phrase: str
    seuils: dict[str, dict]
    sql: str
    preuves: str
    path: Path | None = None

    @property
    def params(self) -> dict:
        return {k: v["valeur"] for k, v in self.seuils.items()}


def parse(text: str, path: Path | None = None) -> Rule:
    d = tomllib.loads(text)
    missing = [k for k in ("id", "titre", "cherche", "explications", "phrase", "sql", "preuves") if not d.get(k)]
    if missing:
        raise RuleError(f"{path or d.get('id')}: missing {missing}")
    seuils = d.get("seuils", {})
    for name, s in seuils.items():
        if "valeur" not in s or not str(s.get("origine", "")).strip():
            raise RuleError(f"{d['id']}: threshold {name!r} needs `valeur` and `origine` (where the number comes from)")
    need = tuple(d.get("besoin", ["argent"]))
    if bad := [n for n in need if n not in NEEDS]:
        raise RuleError(f"{d['id']}: unknown table {bad}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,60}", d["id"]):
        raise RuleError(f"{d['id']}: the id is lowercase letters, digits and dashes")
    if path is not None and path.stem != d["id"]:
        raise RuleError(f"{path.name}: the file is named after the rule id ({d['id']}.toml)")
    for k in ("sql", "preuves"):
        if re.search(r"\b(insert|update|delete|drop|create|alter|attach|copy|install|load|pragma|call|set)\b", d[k], re.I):
            raise RuleError(f"{d['id']}: `{k}` only reads")
        for p in re.findall(r"\$(\w+)", d[k]):
            if p not in seuils:
                raise RuleError(f"{d['id']}: `{k}` uses ${p}, which is not a threshold")
    for text in (d["titre"], d["cherche"], d["phrase"], *d["explications"]):
        if FORBIDDEN_WORDS.search(text) or ACCUSING.search(text):
            raise RuleError(f"{d['id']}: accusing word in {text[:60]!r}")
    return Rule(d["id"], d["titre"], d["cherche"], need, tuple(d["explications"]), d["phrase"], seuils, d["sql"], d["preuves"], path)


def load_rules(folder: Path = RULES_DIR) -> list[Rule]:
    rules = [parse(p.read_text(encoding="utf-8"), p) for p in sorted(folder.glob("*.toml"))]
    ids = [r.id for r in rules]
    if len(set(ids)) != len(ids):
        raise RuleError("two rules have the same id")
    return rules


# ─── the connection the rules read ────────────────────────────────────────────

def attach(con: duckdb.DuckDBPyConnection, folder: Path, addresses: dict[str, str]) -> set[str]:
    """Views over the Parquet tables of the house. Returns the names of the tables that exist (propriete may not)."""
    have = set()
    for t in NEEDS:
        f = folder / f"{t}.parquet"
        if f.exists():
            con.execute(f"CREATE OR REPLACE VIEW {t} AS SELECT * FROM read_parquet('{f}')")
            have.add(t)
    if "propriete" in have:
        # `groupes`: one row per SIREN, its latest controlling company (by SIREN, else by LEI), with the country. Accounting control ONLY
        # (GLEIF: directe, ultime): direction is another thing and has its own view.
        con.execute("""CREATE OR REPLACE VIEW groupes AS
            SELECT siren, coalesce(mere_siren, 'LEI:' || mere_lei) AS groupe, mere_nom AS groupe_nom, mere_pays AS groupe_pays
            FROM (SELECT *, row_number() OVER (PARTITION BY siren ORDER BY date DESC NULLS LAST, mere_siren NULLS LAST) AS r
                  FROM propriete WHERE siren IS NOT NULL AND source = 'gleif' AND relation IN ('directe', 'ultime')
                  AND (mere_siren IS NOT NULL OR mere_lei IS NOT NULL)) WHERE r = 1""")
        # `directions`: one row per SIREN and company that runs it (annuaire des entreprises), with the quality as the annuaire writes it.
        con.execute("""CREATE OR REPLACE VIEW directions AS
            SELECT siren, mere_siren AS dirigeant, mere_nom AS dirigeant_nom, relation, qualite, date
            FROM propriete WHERE siren IS NOT NULL AND source = 'annuaire' AND relation IN ('dirigee-par', 'administree-par')
            AND mere_siren IS NOT NULL""")
    else:
        con.execute("CREATE OR REPLACE VIEW groupes AS SELECT NULL::VARCHAR AS siren, NULL::VARCHAR AS groupe, NULL::VARCHAR AS groupe_nom, "
                    "NULL::VARCHAR AS groupe_pays WHERE false")
        con.execute("CREATE OR REPLACE VIEW directions AS SELECT NULL::VARCHAR AS siren, NULL::VARCHAR AS dirigeant, NULL::VARCHAR AS dirigeant_nom, "
                    "NULL::VARCHAR AS relation, NULL::VARCHAR AS qualite, NULL::VARCHAR AS date WHERE false")
    con.execute("CREATE OR REPLACE TEMP TABLE adresses (source VARCHAR, url VARCHAR)")
    if addresses:
        con.executemany("INSERT INTO adresses VALUES (?, ?)", list(addresses.items()))
    con.execute("CREATE OR REPLACE MACRO adresse_source(s) AS (SELECT url FROM adresses WHERE source = s)")
    con.execute("CREATE OR REPLACE MACRO adresse_org(s) AS 'https://annuaire-entreprises.data.gouv.fr/entreprise/' || s")
    return have


# ─── running ──────────────────────────────────────────────────────────────────

def french(value: float) -> str:
    if isinstance(value, float) and abs(value) < 100:
        return f"{value:.1f}".replace(".", ",")
    return f"{round(value):,}".replace(",", "\u202f")


def fill(rule: Rule, row: dict) -> str:
    values = dict(row)
    for k, v in row.items():
        if isinstance(v, Number) and not isinstance(v, bool):
            values[f"{k}_fr"] = french(v)
            values[f"{k}_pct"] = f"{v * 100:.0f}\u202f%"
    class Blank(dict):
        def __missing__(self, key):
            return "?"
    return rule.phrase.format_map(Blank({k: ("non connu" if v is None else v) for k, v in values.items()}))


def stable_id(rule: Rule, cle: str) -> str:
    return f"{rule.id}-{hashlib.sha256(f'{rule.id}|{cle}'.encode()).hexdigest()[:12]}"


def bind(sql: str, params: dict) -> str:
    """`$name` -> the threshold's value, written as a number: a threshold is a number from the rule file, never text from elsewhere."""
    def value(m: re.Match) -> str:
        v = params[m.group(1)]
        if isinstance(v, bool) or not isinstance(v, Number):
            raise RuleError(f"threshold {m.group(1)} must be a number")
        return repr(v)
    return re.sub(r"\$(\w+)", value, sql)


def run_rule(con: duckdb.DuckDBPyConnection, rule: Rule, today: dt.date, have: set[str]) -> tuple[list[dict], dict]:
    """The leads of one rule and its report. A rule whose table is missing is reported as « not evaluated », not as « nothing »."""
    absent = [t for t in rule.besoin if t not in have]
    if absent:
        return [], {"regle": rule.id, "statut": "non evaluee", "pourquoi": f"table absente : {', '.join(absent)}", "nombre": None}
    params = rule.params
    con.execute(f"CREATE OR REPLACE TEMP TABLE pistes AS {bind(rule.sql, params)}")
    cols = [c for c, *_ in con.execute("DESCRIBE pistes").fetchall()]
    if not {"cle", "siren", "lieu"} <= set(cols):
        raise RuleError(f"{rule.id}: the SQL returns {cols}: `cle`, `siren` and `lieu` are required")
    n = con.execute("SELECT count(*) FROM pistes").fetchall()[0][0]
    if n > MAX_PER_RULE:
        return [], {"regle": rule.id, "statut": "trop large", "pourquoi": f"{n} situations: le seuil ne filtre pas assez", "nombre": n}
    if con.execute("SELECT count(*) - count(DISTINCT cle) FROM pistes").fetchall()[0][0]:
        raise RuleError(f"{rule.id}: two rows with the same `cle`")
    names = cols
    rows = [dict(zip(names, r)) for r in con.execute("SELECT * FROM pistes ORDER BY cle").fetchall()]
    proofs: dict[str, list[dict]] = {}
    for cle, ligne, adresse in con.execute(f"SELECT cle, ligne, adresse FROM ({bind(rule.preuves, params)}) ORDER BY cle, ligne").fetchall():
        bucket = proofs.setdefault(cle, [])
        if len(bucket) < MAX_PROOFS:
            bucket.append({"ligne": json.loads(ligne), "adresse": adresse})
    leads = []
    for r in rows:
        figures = {k: v for k, v in r.items() if k not in ("cle", "siren", "lieu")}
        phrase = fill(rule, r)
        if FORBIDDEN_WORDS.search(phrase) or ACCUSING.search(phrase):
            raise RuleError(f"{rule.id}: accusing word in the sentence {phrase[:80]!r}")
        leads.append({"id": stable_id(rule, r["cle"]), "regle": rule.id, "phrase": phrase, "siren": r["siren"], "lieu": r["lieu"],
                      "calcul": figures, "preuves": proofs.get(r["cle"], []), "explications": list(rule.explications),
                      "seuils": {k: v["valeur"] for k, v in rule.seuils.items()}, "date": today.isoformat()})
    return leads, {"regle": rule.id, "statut": "evaluee", "nombre": len(leads)}


def run(folder: Path, rules: list[Rule] | None = None, addresses: dict[str, str] | None = None, today: dt.date | None = None,
        memory: str = "400MB") -> tuple[list[dict], list[dict]]:
    """Every rule over the tables in `folder`. Returns (leads, one report per rule)."""
    rules = load_rules() if rules is None else rules
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{memory}'")
    con.execute("SET threads=1")
    try:
        have = attach(con, folder, addresses or {})
        leads, reports = [], []
        for rule in rules:
            got, report = run_rule(con, rule, today or dt.date.today(), have)
            leads += got
            reports.append(report)
        return leads, reports
    finally:
        con.close()


def mark_new(leads: list[dict], seen: dict[str, str], today: dt.date) -> dict[str, str]:
    """`nouvelle` is True for a lead never listed before; `vue_depuis` is the day it was first listed. Returns the updated record."""
    out = {}
    for lead in leads:
        first = seen.get(lead["id"])
        lead["nouvelle"] = first is None
        lead["vue_depuis"] = first or today.isoformat()
        out[lead["id"]] = lead["vue_depuis"]
    return out


def addresses_of_sources() -> dict[str, str]:
    from .manifest import load_sources

    s = load_sources()
    names = {"decp": "decp", "ademe": "ademe", "de-minimis": "de-minimis", "jaune-assos": "jaune-assos", "agora": "agora",
             "ofgl": "ofgl-communes", "an-scrutins": "an-scrutins", "bordeaux-deliberations": "bordeaux-deliberations"}
    return {k: s[v].url for k, v in names.items() if v in s}
