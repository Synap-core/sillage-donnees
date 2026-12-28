"""`sillage check`: schema drift, reconciliation against known official figures, aggregate validation.

Every check returns a Result; tests/test_reconciliation.py runs the same functions, so the gate and
the test suite cannot disagree.
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

import duckdb
from pydantic import TypeAdapter

from . import models
from .config import AGGREGATES, WAREHOUSE, connect
from .manifest import load_sources
from .snapshot import latest
from .warehouse import WINDOW_FROM

# 46 MB before contract v3; the year-by-year history (2019 on) adds ~20 MB: 5 contracts and every buyer among
# the 6 largest per year, AGORA activities of every exercise (measured 2026-11-03).
MAX_AGGREGATES_BYTES = 70_000_000
# Wording rule: a pattern is a « signal à examiner », never an accusation (charts included, check_charts.py).
FORBIDDEN_WORDS = re.compile(r"\b(conflits?|corruptions?|suspect\w*|suspicions?|fraud\w*)\b", re.I)
MD = 1e9
TOLERANCE_MD = 0.05
MAX_UNREADABLE = 0.0005  # share of eu-fts rows with a character already lost in the published file


@dataclass
class Result:
    name: str
    ok: bool
    detail: str


# ─── Schema drift ──────────────────────────────────────────────────────────────

def snapshot_columns(path: Path, fmt: str) -> list[str]:
    con = connect()
    if fmt == "parquet":
        return [r[0] for r in con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]).fetchall()]
    if fmt == "csv-gz-per-year":  # eu-fts: a glob of gzipped CSV, every year's columns
        return [r[0] for r in con.execute(
            """DESCRIBE SELECT * FROM read_csv(?, header=true, all_varchar=true, union_by_name=true,
                                              quote='"', escape='"')""", [str(path)]).fetchall()]
    delim = ";" if path.suffix == ".csv" and path.read_bytes()[:4096].count(b";") > path.read_bytes()[:4096].count(b",") else ","
    return [r[0] for r in con.execute(
        "DESCRIBE SELECT * FROM read_csv(?, header=true, all_varchar=true, delim=?)", [str(path), delim]).fetchall()]


def check_schema() -> list[Result]:
    out = []
    for sid, src in load_sources().items():
        if src.fetch["kind"] == "api":
            continue
        found = latest(sid)
        if found is None and src.optional:
            continue  # never collected here: the build does without it
        if found is None:
            out.append(Result(f"schema:{sid}", False, "no snapshot"))
            continue
        path, m = found
        fmt = src.fetch["format"]
        if fmt == "csv-per-siren":  # eu-tam: the header of one export that has rows (or of any export)
            files = m.extra.get("files", {})
            pick = next((s for s, (_, n) in sorted(files.items()) if n), next(iter(sorted(files)), None))
            if pick is None:
                out.append(Result(f"schema:{sid}", False, "snapshot without any export"))
                continue
            path, fmt = path / f"{pick}.csv", "csv"
        if src.expected_columns:
            cols = set(snapshot_columns(path, fmt))
            missing = [c for c in src.expected_columns if c not in cols]
            out.append(Result(f"schema:{sid}", not missing,
                              f"missing columns {missing}" if missing else f"{len(cols)} columns, all {len(src.expected_columns)} expected present"))
        elif fmt == "zip":
            with zipfile.ZipFile(path) as z:
                first = next(n for n in z.namelist() if n.endswith(".json"))
                keys = set(json.loads(z.read(first)))
                if sid == "an-acteurs":  # acteur/ and organe/ files: sample one of each
                    for kind in ("acteur", "organe"):
                        n = next((n for n in z.namelist() if f"/{kind}/" in n and n.endswith(".json")), None)
                        keys |= set(json.loads(z.read(n))) if n else set()
            missing = [k for k in src.expected_keys if k not in keys]
            out.append(Result(f"schema:{sid}", not missing, f"missing keys {missing}" if missing else f"keys {sorted(keys)}"))
        elif sid == "agora":
            with open(path, "rb") as fh:
                doc = json.load(fh)
            org_keys = set().union(*(set(p) for p in doc["publications"][:50]))
            missing = [k for k in src.expected_keys if k not in doc] + [
                k for k in src.raw.get("expected_org_keys", []) if k not in org_keys]
            out.append(Result(f"schema:{sid}", not missing, f"missing {missing}" if missing else "keys present"))
    return out


# ─── Reconciliation ────────────────────────────────────────────────────────────

def check_budget(con: duckdb.DuckDBPyConnection) -> list[Result]:
    rec = load_sources()["plf-destination"].reconciliation
    out = []
    got = dict(con.execute(
        "SELECT typebudget, sum(credit_de_paiement) FROM plf_destination GROUP BY 1").fetchall())
    for code, expected in rec["by_budget_type"].items():
        v = (got.get(code) or 0) / MD
        out.append(Result(f"budget:cp:{code}", abs(v - expected) <= TOLERANCE_MD, f"{v:.2f} Md€ (attendu {expected})"))
    missions = dict(con.execute(
        "SELECT libelle_mission, sum(credit_de_paiement) FROM plf_destination WHERE typebudget='BG' GROUP BY 1").fetchall())
    for name, expected in rec["bg_missions"].items():
        v = (missions.get(name) or 0) / MD
        out.append(Result(f"budget:mission:{name}", abs(v - expected) <= TOLERANCE_MD, f"{v:.2f} Md€ (attendu {expected})"))
    # budget.json must carry the same numbers
    p = AGGREGATES / "budget.json"
    if p.exists():
        b = json.loads(p.read_text())
        bg = next(t["cp"] for t in b["byBudgetType"] if t["code"] == "BG")
        out.append(Result("budget:json-matches-warehouse", abs(bg - got["BG"]) < 1 and abs(b["totalCpBG"] - got["BG"]) < 1,
                          f"budget.json BG {bg / MD:.2f} Md€"))
    return out


def check_an(con: duckdb.DuckDBPyConnection) -> list[Result]:
    s = load_sources()
    rec, rec_am = s["an-scrutins"].reconciliation, s["an-amendements"].reconciliation
    out = []
    n_am = con.execute("SELECT count(*) FROM an_amendements").fetchall()[0][0]
    out.append(Result("an:amendements", n_am >= rec_am["min_amendments"], f"{n_am} amendements (attendu >= {rec_am['min_amendments']})"))
    n, adopted = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE sort = 'adopté') FROM an_scrutins WHERE is_amendment AND date <= ?",
        [rec["as_of"]]).fetchall()[0]
    out.append(Result("an:votes-publics", (n, adopted) == (rec["public_votes"], rec["adopted"]),
                      f"au {rec['as_of']} : {n} scrutins publics sur amendements, {adopted} adoptés "
                      f"(attendu {rec['public_votes']} / {rec['adopted']})"))
    first = con.execute("SELECT min(date) FROM an_scrutins").fetchall()[0][0]
    out.append(Result("an:premier-vote-seance", first == rec["first_plenary_vote"], f"premier scrutin {first}"))
    unmatched = con.execute(
        """SELECT count(*) FROM an_scrutins s WHERE is_amendment AND NOT EXISTS (
               SELECT 1 FROM an_amendements a WHERE a.organe_examen = 'PO838901'
               AND CAST(a."order" AS VARCHAR) = s.amendment_order)""").fetchall()[0][0]
    out.append(Result("an:scrutins-rattaches", unmatched == 0, f"{unmatched} scrutins sans amendement"))
    no_group = con.execute(
        """SELECT count(*) FROM an_amendements a LEFT JOIN an_organes g ON g.uid = a.group_ref
           WHERE a.author_type <> 'Gouvernement' AND g.abbrev IS NULL""").fetchall()[0][0]
    out.append(Result("an:groupes-du-referentiel", no_group == 0, f"{no_group} amendements sans groupe du référentiel"))
    plf = json.loads((AGGREGATES / "plf2027.json").read_text()) if (AGGREGATES / "plf2027.json").exists() else None
    shown = {a["number"]: a for t in (plf or {}).get("themes", []) for a in t["amendments"]}
    for number, scrutin, sort, pour, contre, abst in rec["votes"]:
        row = con.execute(
            """SELECT a.sort, s.numero, s.pour, s.contre, s.abstention FROM an_amendements a
               JOIN an_scrutins s ON s.is_amendment AND a.organe_examen = 'PO838901'
                                  AND s.amendment_order = CAST(a."order" AS VARCHAR)
               WHERE a.number = ?""", [number]).fetchall()
        got = tuple(row[0]) if row else None
        ok = got == (sort, scrutin, pour, contre, abst)
        detail = f"{number}: {got} (attendu {(sort, scrutin, pour, contre, abst)})"
        if ok and number in shown:
            a = shown[number]
            ok = (a.get("scrutin"), a.get("sort"), a.get("votes")) == (
                scrutin, sort, {"pour": pour, "contre": contre, "abstention": abst})
            detail += " ; plf2027.json identique" if ok else f" ; plf2027.json diffère : {a}"
        out.append(Result(f"an:vote:{number}", ok, detail))
    return out


def check_agora(con: duckdb.DuckDBPyConnection) -> list[Result]:
    rec = load_sources()["agora"].reconciliation
    acts, orgs = con.execute(
        "SELECT count(*), count(DISTINCT org_id) FROM agora_activities WHERE year = ? AND cir_cii",
        [rec["year"]]).fetchall()[0]
    # Organisations declare an exercise months late: the count only grows. Fewer, or a jump, is a broken filter.
    def grew(n: int, ref: int) -> bool:
        return ref <= n <= ref * 1.25

    out = [Result("agora:cir-cii", grew(acts, rec["cir_cii_activities"]) and grew(orgs, rec["cir_cii_organisations"]),
                  f"{rec['year']} : {acts} activités, {orgs} organisations (relevé {rec['as_of']} : "
                  f"{rec['cir_cii_activities']} / {rec['cir_cii_organisations']}, ne peut qu'augmenter, 25 % au plus)")]
    p = AGGREGATES / "plf2027.json"
    if p.exists():
        lob = json.loads(p.read_text())["lobbying"]
        out.append(Result("agora:json-matches", (lob["activities"], lob["organisations"]) == (acts, orgs),
                          f"plf2027.json lobbying {lob['activities']} / {lob['organisations']}"))
        shown = [o["id"] for o in lob["topOrganisations"]]
        persons = con.execute("SELECT count(*) FROM agora_orgs WHERE person AND id IN (SELECT unnest(?))",
                              [shown]).fetchall()[0][0]
        out.append(Result("agora:aucune-personne", persons == 0,
                          f"{persons} travailleurs/avocats indépendants parmi les {len(shown)} organisations affichées"))
    return out


def check_decp(con: duckdb.DuckDBPyConnection) -> list[Result]:
    out = []
    q = lambda sql: con.execute(sql).fetchall()[0][0]  # noqa: E731
    big = q("SELECT count(*) FROM decp WHERE montant >= 1e9 AND quality <> 'aberrant'")
    out.append(Result("decp:>=1md-aberrant", big == 0, f"{big} lignes >= 1 Md€ non marquées aberrantes "
                      f"(sur {q('SELECT count(*) FROM decp WHERE montant >= 1e9')})"))
    nines = q("""SELECT count(*) FROM decp WHERE regexp_full_match(printf('%.2f', montant), '9{5,}\\.(00|99)')
                 AND quality <> 'aberrant'""")
    out.append(Result("decp:motif-9-aberrant", nines == 0, f"{nines} montants « 999… » non marqués"))
    neg = q("SELECT count(*) FROM decp WHERE montant <= 0 AND quality <> 'aberrant'")
    out.append(Result("decp:<=0-aberrant", neg == 0, f"{neg} montants <= 0 non marqués"))
    ac = q("""SELECT count(*) FROM decp WHERE quality = 'declared'
              AND regexp_matches(lower(coalesce(nature,'') || ' ' || coalesce(techniques,'')), 'accord[- ]?cadre')
              AND NOT regexp_matches(lower(coalesce(nature,'')), 'subs[ée]quent')""")
    out.append(Result("decp:accord-cadre-hors-totaux", ac == 0, f"{ac} accords-cadres comptés comme déclarés"))
    multi = q("SELECT count(*) FROM decp WHERE n_titulaires > 1 AND quality = 'declared'")
    out.append(Result("decp:plusieurs-titulaires-hors-totaux", multi == 0,
                      f"{multi} lignes de marchés à plusieurs titulaires comptées comme déclarées "
                      f"(sur {q('SELECT count(*) FROM decp_window WHERE n_titulaires > 1')} dans la fenêtre)"))
    shared = q("""SELECT count(*) FROM (SELECT 1 FROM decp WHERE montant IS NOT NULL
                  AND objet IS NOT NULL GROUP BY left(buyer_siret, 9), objet, montant, year(notified)
                  HAVING count(DISTINCT holder) >= 4 AND NOT bool_or(coalesce(procedure, '') = 'Procédure adaptée')
                  AND bool_or(quality = 'declared') AND NOT bool_or(id_rows > 1))""")
    out.append(Result("decp:montant-partage-hors-totaux", shared == 0,
                      f"{shared} accords publiés en plusieurs marchés au même montant (4 titulaires et plus) comptés comme déclarés"))
    twice = q("""SELECT count(*) FROM (SELECT 1 FROM decp WHERE holder IS NOT NULL AND objet IS NOT NULL
                 AND montant IS NOT NULL AND notified IS NOT NULL
                 GROUP BY left(buyer_siret, 9), holder, objet, montant, notified
                 HAVING count(*) > 1 AND count(DISTINCT source_dataset) > 1)""")
    out.append(Result("decp:meme-marche-deux-fois", twice == 0,
                      f"{twice} marchés publiés par deux sources sous deux identifiants (même acheteur, titulaire, objet, montant, jour)"))
    orphan = q("""SELECT count(*) FROM decp d WHERE holder IS NULL AND objet IS NOT NULL AND montant IS NOT NULL
                  AND notified IS NOT NULL AND EXISTS (SELECT 1 FROM decp e WHERE e.holder IS NOT NULL
                  AND left(e.buyer_siret, 9) = left(d.buyer_siret, 9) AND e.objet = d.objet AND e.montant = d.montant
                  AND e.notified = d.notified)""")
    out.append(Result("decp:copie-sans-titulaire", orphan == 0,
                      f"{orphan} copies sans titulaire d'un marché qui a un titulaire (même acheteur, objet, montant, jour)"))
    dup = q("""SELECT count(*) FROM (SELECT id, buyer_siret, coalesce(titulaire_id, '') FROM decp
               GROUP BY ALL HAVING count(*) > 1)""")
    out.append(Result("decp:doublons", dup == 0, f"{dup} doublons (id, acheteur, titulaire)"))
    mods = q("""SELECT count(*) FROM (SELECT id, buyer_siret FROM decp GROUP BY ALL
               HAVING count(DISTINCT modification_id) > 1)""")
    out.append(Result("decp:derniere-modification", mods == 0, f"{mods} marchés avec plusieurs modifications gardées"))
    bad_dates = q("SELECT count(*) FROM decp_window WHERE NOT date_valid")
    out.append(Result("decp:dates", bad_dates == 0, f"{bad_dates} dates impossibles dans la fenêtre ; "
                      f"{q('SELECT count(*) FROM decp WHERE NOT date_valid')} lignes hors fenêtre pour date absente ou impossible"))
    p = AGGREGATES / "home.json"
    if p.exists():
        home = json.loads(p.read_text())
        total = q("SELECT sum(montant) FILTER (WHERE quality = 'declared') FROM decp_window")
        shown = home["stats"][0]["value"]
        out.append(Result("decp:total-accueil", abs(shown - total) < 1,
                          f"home.json {shown / MD:.2f} Md€ = entrepôt {total / MD:.2f} Md€ (déclarés seulement)"))
        flagged = q("SELECT sum(contract_amount) FROM decp_window WHERE quality IN ('ceiling', 'aberrant')")
        out.append(Result("decp:exclus", flagged > 0,
                          f"exclus des totaux : {flagged / MD:.2f} Md€ (plafonds + aberrants)"))
    return out


def check_identities(con: duckdb.DuckDBPyConnection) -> list[Result]:
    """Every candidate of the scope has an answer of the company API (found or not). One that was never answered
    is left out of the scope in silence."""
    from .aggregates.network import network_candidates
    from .build import SCOPE_TOP, agora_with_contracts, ranking

    candidates = list(dict.fromkeys(ranking(con, int(SCOPE_TOP * 1.15)) + agora_with_contracts(con)
                                    + network_candidates(con)))
    missing = con.execute("SELECT count(*) FROM (SELECT unnest(?) s) WHERE s NOT IN (SELECT siren FROM identities)",
                          [candidates]).fetchall()[0][0]
    return [Result("recherche-entreprises:complet", missing == 0,
                   f"{missing} SIREN sans réponse de l'annuaire sur {len(candidates)}")]


# ─── EU aids (eu-tam, eu-fts) ──────────────────────────────────────────────────

def check_eu_aids(con: duckdb.DuckDBPyConnection) -> list[Result]:
    """TAM rows are the SIREN asked; the FTS filter kept France only and nothing else; natures never mix."""
    from .warehouse import NATURES

    out = []
    q = lambda sql: con.execute(sql).fetchall()[0]  # noqa: E731
    tam = latest("eu-tam")
    if tam is not None:
        m = tam[1]
        out.append(Result("eu-tam:complet", m.extra.get("complete") is True and m.rows > 0,
                          f"{m.extra.get('sirensDone')}/{m.extra.get('sirensAsked')} SIREN interrogés, {m.rows} lignes"
                          " (instantané partiel ou vide : reprendre `sillage collect eu-tam`)"))
        n_raw, n_used, mismatch, dups = q(
            """SELECT (SELECT count(*) FROM eu_tam), (SELECT count(*) FROM aids WHERE kind = 'aide-etat'),
                      (SELECT count(*) FROM eu_tam WHERE row_siren IS DISTINCT FROM query_siren),
                      (SELECT count(*) FROM aids_duplicates)""")
        out.append(Result("eu-tam:lignes", n_raw == m.rows,
                          f"{n_raw} lignes chargées = manifeste {m.rows} ; {n_used} dans les aides, {dups} doublons "
                          f"de l'ADEME ; {m.extra['sirensDone']}/{m.extra['sirensAsked']} SIREN interrogés"
                          + ("" if m.extra.get("complete") else " (instantané PARTIEL, collecte en cours ou à reprendre)")))
        out.append(Result("eu-tam:national-id", mismatch == 0,
                          f"{mismatch} lignes dont le « National ID » n'est pas le SIREN interrogé"))
        asked = q("""SELECT count(*) FROM aids WHERE kind = 'aide-etat'
                     AND siren NOT IN (SELECT DISTINCT query_siren FROM eu_tam)""")[0]
        out.append(Result("eu-tam:siren-interroges", asked == 0, f"{asked} aides TAM hors des SIREN interrogés"))
        left = q("""SELECT count(*) FROM aids t JOIN aids a ON a.kind = 'ademe' AND a.siren = t.siren
                    AND abs(a.amount - t.amount) <= 1 AND (a.date = t.date OR upper(t.object) LIKE '%ADEME%')
                    AND a.also_ref IS NULL
                    WHERE t.kind = 'aide-etat'""")[0]
        marked = q("SELECT count(*) FROM aids WHERE kind = 'ademe' AND also_ref IS NOT NULL")[0]
        out.append(Result("eu-tam:doublons-ademe", left == 0 and marked == dups,
                          f"{dups} aides TAM retirées comme doublons de l'ADEME, {marked} lignes ADEME marquées ; "
                          f"{left} paires restantes"))
    fts = latest("eu-fts")
    if fts is not None:
        path, m = fts
        raw = connect().execute(
            "SELECT count(*) FROM read_csv(?, header=true, all_varchar=true, union_by_name=true, quote='\"', escape='\"')",
            [str(path)]).fetchall()[0][0]
        loaded, not_fr = q("""SELECT count(*), count(*) FILTER (WHERE "Beneficiary country" IS DISTINCT FROM 'France')
                              FROM eu_fts""")
        out.append(Result("eu-fts:lignes", raw == m.rows and loaded <= raw,
                          f"{raw} lignes dans les fichiers filtrés = manifeste {m.rows} ; {loaded} chargées "
                          f"({raw - loaded} lignes identiques comptées une fois)"))
        out.append(Result("eu-fts:france", not_fr == 0, f"{not_fr} lignes hors France"))
        # The Commission's own files hold a few U+FFFD (48 lines of the 2025 file, read as bytes on 2026-12-23). A file
        # we decode wrongly breaks every accent: thousands of rows, not a handful.
        mojibake = q("""SELECT count(*) FROM eu_fts WHERE contains(coalesce("Name of beneficiary", '')
                        || coalesce("Subject of grant or contract", '') || coalesce("Programme name", ''), '\ufffd')""")[0]
        out.append(Result("eu-fts:encodage", mojibake <= loaded * MAX_UNREADABLE,
                          f"{mojibake} lignes sur {loaded} avec un caractère illisible (U+FFFD), au plus {MAX_UNREADABLE:.2%}"))
        bad_years = []
        for y, info in sorted(m.extra["years"].items()):
            share = info["rowsKept"] / max(info["rowsUpstream"], 1)
            if not (0.02 <= share <= 0.25) or info["shortRows"] or info["frVatOtherCountry"] > info["rowsKept"] * 0.01:
                bad_years.append(f"{y}: {info['rowsKept']}/{info['rowsUpstream']}")
        out.append(Result("eu-fts:filtre-france", not bad_years and len(m.extra["years"]) == 12,
                          f"{len(m.extra['years'])} années, part France entre 2 et 25 % des lignes amont, "
                          f"aucune ligne tronquée ; écarts : {bad_years}"))
        vat = q("""SELECT avg((siren_from = 'tva')::INT) FROM eu_fts
                   WHERE regexp_matches(upper(coalesce("VAT number of beneficiary", '')), '^FR')""")[0] or 0
        out.append(Result("eu-fts:siren-tva", vat >= 0.95, f"{vat:.1%} des TVA françaises donnent un SIREN"))
        mixed = q("""SELECT count(*) FROM aids WHERE kind = 'subvention-ue' AND ref IN (
                         SELECT "Reference (Budget)" FROM eu_fts WHERE fts_type <> 'subvention')""")[0]
        out.append(Result("eu-fts:marches-a-part", mixed == 0,
                          f"{mixed} aides UE issues d'un marché ou d'une autre ligne ; "
                          f"{q('SELECT count(*) FROM eu_contracts')[0]} marchés de la Commission gardés à part"))
    natures = {r[0] for r in con.execute("SELECT DISTINCT nature FROM aids").fetchall()}
    wrong = q("""SELECT count(*) FROM aids WHERE
                   (kind = 'de-minimis' AND nature <> 'esb-minimis')
                   OR (kind IN ('ademe', 'subvention-association', 'subvention-ue') AND nature <> 'montant-attribue')
                   OR (amount_low IS NOT NULL AND amount IS NOT NULL)
                   OR (amount_low IS NOT NULL AND nature <> 'avantage-fiscal')""")[0]
    out.append(Result("aids:natures", natures <= set(NATURES) and wrong == 0,
                      f"natures {sorted(natures)} ; {wrong} lignes de nature incohérente ou fourchette avec montant"))
    return out


# ─── Aggregates ────────────────────────────────────────────────────────────────

FILES = {
    "meta.json": models.Meta, "home.json": models.Home, "budget.json": models.Budget,
    "plf2027.json": models.Plf2027, "network.json": models.Network,
}


def _sillage_texts() -> list[str]:
    """Text Sillage writes itself (not source content such as contract objects or names)."""
    meta = json.loads((AGGREGATES / "meta.json").read_text())
    home = json.loads((AGGREGATES / "home.json").read_text())
    plf = json.loads((AGGREGATES / "plf2027.json").read_text())
    net = json.loads((AGGREGATES / "network.json").read_text())
    texts = [meta["scope"]["rule"]] + [q.get("note", "") for q in meta["decpQuality"]]
    texts += [x for s in meta["sources"] for x in [s["name"], *s["limits"]]]
    texts += [x for st in home["stats"] for x in (st["label"], st.get("note", ""))]
    texts += [t["label"] for t in plf["themes"]] + [t["label"] for t in plf["timeline"]] + [plf["lobbying"]["topic"]]
    texts += [s["label"] for s in net["slices"]]
    return texts


def _vocabulary() -> tuple[bool, str]:
    hits = [t for t in _sillage_texts() if FORBIDDEN_WORDS.search(t)]
    return (not hits, f"mots interdits : {hits[:3]}" if hits else "aucun mot interdit dans les textes de Sillage")


def _history_ok(c: models.Company) -> bool:
    """The years of the current window add up to the window's figures; per-year lists respect their caps."""
    h, lob = c.history, c.lobbying
    if lob is None or (not lob.registered and lob.activities):
        return False
    if h is None:
        return True
    window = [y for y in h.years if y.year >= int(WINDOW_FROM[:4])]
    per_year: dict[int, int] = {}
    for a in lob.activities:
        per_year[a.year] = per_year.get(a.year, 0) + 1
    return (abs(sum(y.contracts.total for y in window) - c.contracts.total) <= 1
            and sum(y.contracts.count for y in window) == c.contracts.count
            and [b.year for b in c.contracts.byYear] == [y.year for y in window if y.contracts.count]
            and sum(a.count for y in h.years for a in y.aids) <= c.aids.count
            and all(n <= 30 for n in per_year.values())
            and all(min(y.lobbying, 30) == per_year.get(y.year, 0) for y in h.years)
            and [y.year for y in h.years] == sorted({y.year for y in h.years})
            and all(h.from_ <= y.year <= h.to for y in h.years))


def _aids_ok(c: models.Company) -> bool:
    """No total mixes two natures: `total` is the "montant-attribue" kinds, each byNature total is its kinds' sum;
    a range is never a value."""
    a = c.aids
    by_nature: dict[str, list] = {}
    for k in a.byKind:
        by_nature.setdefault(k.nature, []).append(k)
    return (abs(sum(k.total for k in by_nature.get("montant-attribue", [])) - a.total) <= 1
            and sum(k.count for k in a.byKind) == a.count == sum(n.count for n in a.byNature)
            and {n.nature for n in a.byNature} == set(by_nature)
            and all(abs(n.total - sum(k.total for k in by_nature[n.nature])) <= 1
                    and (n.ranged or 0) == sum(k.ranged or 0 for k in by_nature[n.nature]) for n in a.byNature)
            and all(i.amount.value is None for i in a.items if i.range is not None)
            and len({(k.kind, k.nature) for k in a.byKind}) == len(a.byKind))


def check_aggregates(con: duckdb.DuckDBPyConnection | None = None) -> list[Result]:
    out = []
    if not AGGREGATES.exists():
        return [Result("aggregates", False, "out/aggregates missing: run `sillage build`")]
    for name, model in FILES.items():
        p = AGGREGATES / name
        try:
            model.model_validate_json(p.read_text())
            out.append(Result(f"json:{name}", True, "valide"))
        except Exception as exc:  # noqa: BLE001
            out.append(Result(f"json:{name}", False, str(exc)[:300]))
    index = TypeAdapter(list[models.CompanyIndexRow]).validate_json((AGGREGATES / "companies" / "index.json").read_text())
    files = {p.stem for p in (AGGREGATES / "companies").glob("*.json") if p.stem != "index"}
    sirens = [r.siren for r in index]
    bad = []
    for s in sirens:
        try:
            c = models.Company.model_validate_json((AGGREGATES / "companies" / f"{s}.json").read_text())
            if c.contracts.total < 0 or any(i.amount.quality == "declared" and (i.amount.value or 0) >= MD
                                            for i in c.contracts.items) \
                    or not _aids_ok(c) \
                    or not _history_ok(c):
                bad.append(s)
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{s}: {str(exc)[:120]}")
    out.append(Result("json:companies", not bad and set(sirens) == files,
                      f"{len(sirens)} entreprises, {len(files)} fichiers, {len(bad)} invalides {bad[:3]}"))
    out.append(Result("json:index-trie", sirens == [r.siren for r in sorted(index, key=lambda r: -r.total)],
                      "index trié par total décroissant"))
    meta = json.loads((AGGREGATES / "meta.json").read_text())
    out.append(Result("json:scope", meta["scope"]["companies"] == len(sirens),
                      f"meta.scope.companies {meta['scope']['companies']}"))
    size = sum(p.stat().st_size for p in AGGREGATES.rglob("*.json"))
    out.append(Result("json:taille", size <= MAX_AGGREGATES_BYTES, f"{size / 1e6:.1f} Mo (max {MAX_AGGREGATES_BYTES / 1e6:.0f})"))
    out.append(Result("json:vocabulaire", *_vocabulary()))
    if con is not None:
        persons = con.execute(
            "SELECT count(*) FROM identities WHERE person AND siren IN (SELECT unnest(?))", [sirens]).fetchall()[0][0]
        net = json.loads((AGGREGATES / "network.json").read_text())
        node_sirens = [n["id"][2:] for s in net["slices"] for n in s["nodes"] if n["kind"] == "company"]
        persons += con.execute(
            "SELECT count(*) FROM identities WHERE person AND siren IN (SELECT unnest(?))", [node_sirens]).fetchall()[0][0]
        unchecked = con.execute(
            "SELECT count(*) FROM (SELECT unnest(?) s) WHERE s NOT IN (SELECT siren FROM identities WHERE found)",
            [sirens + node_sirens]).fetchall()[0][0]
        out.append(Result("json:aucune-personne", persons == 0 and unchecked == 0,
                          f"{persons} personnes physiques, {unchecked} SIREN non vérifiés"))
    return out


def run_checks() -> int:
    from .check_public_spending import check_public_spending

    results = check_schema() + check_public_spending()
    if WAREHOUSE.exists():
        from .build import manifests
        from .check_charts import check_charts

        con = connect(WAREHOUSE, read_only=True)
        for fn in (check_budget, check_an, check_agora, check_decp, check_identities, check_eu_aids,
                   check_aggregates):
            try:
                results += fn(con)
            except Exception as exc:  # noqa: BLE001
                results.append(Result(fn.__name__, False, repr(exc)[:300]))
        try:
            results += check_charts(con, manifests())
        except Exception as exc:  # noqa: BLE001
            results.append(Result("check_charts", False, repr(exc)[:300]))
    else:
        results.append(Result("warehouse", False, "data/warehouse.duckdb missing: run `sillage build`"))
    for r in results:
        print(f"{'OK  ' if r.ok else 'FAIL'} {r.name:38} {r.detail}")
    failed = [r for r in results if not r.ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0
