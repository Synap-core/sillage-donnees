"""`sillage build`: load every latest snapshot into the DuckDB warehouse, enrich the scope, write aggregates."""

from __future__ import annotations

import json
import time
from pathlib import Path

import duckdb
import pyarrow as pa

from . import warehouse as w
from .aggregates import public_spending
from .collectors import recherche_entreprises as rech
from .config import WAREHOUSE, connect
from .manifest import load_sources
from .snapshot import Manifest, latest, require

SCOPE_TOP = 1000
SCOPE_RULE = (
    "Les 1 000 entreprises (SIREN) ayant reçu le plus gros montant déclaré de contrats publics notifiés "
    "entre le {start} et le {end} (DECP, hors plafonds d'accords-cadres et valeurs aberrantes), "
    "plus toute organisation inscrite au répertoire AGORA de la HATVP sous son SIREN et titulaire "
    "d'au moins un contrat sur la même période. Le rapprochement se fait par SIREN uniquement, "
    "jamais par le nom. Les entrepreneurs individuels (personnes physiques) et les SIREN non diffusibles "
    "sont exclus."
)
TEXT_REF = "PRJLANR5L17B3210"
DOSSIER_REF = "DLR5L17N54629"


def manifests() -> dict[str, tuple[str, Manifest]]:
    out = {}
    for sid, src in load_sources().items():
        if src.fetch["kind"] == "api":
            continue
        if src.optional and latest(sid) is None:
            print(f"  {sid}: no snapshot, built without it (optional source)", flush=True)
            continue
        path, m = require(sid)
        if m.extra.get("complete") is False:
            print(f"  {sid}: PARTIAL snapshot ({m.extra.get('sirensDone')}/{m.extra.get('sirensAsked')}), "
                  f"no complete one yet", flush=True)
        out[sid] = (str(path), m)
    return out


def load_all(con: duckdb.DuckDBPyConnection, mans: dict, log) -> dict:
    stats: dict = {}

    def step(sid: str, fn, *args):
        t0 = time.monotonic()
        res = fn(con, *args)
        stats[sid] = res
        m = mans[sid][1]
        used = res if isinstance(res, int) else res.get("rowsUsed", res.get("organisations", res.get("acteurs")))
        log.add(sid, status="ok", stage="warehouse", fetchedAt=m.fetchedAt, rows=m.rows, rowsUsed=used,
                sha256=m.sha256, duration=time.monotonic() - t0, result=res)
        print(f"  {sid}: {json.dumps(res, ensure_ascii=False, default=str)[:200]}", flush=True)
        return res

    as_of = mans["decp"][1].fetchedAt[:10]
    step("decp", w.load_decp, mans["decp"][0], as_of)
    stats["decp_flags"] = w.decp_flag_counts(con)
    log.entries[-1]["flags"] = stats["decp_flags"]
    con.execute(
        f"""CREATE OR REPLACE TABLE naf_labels AS
            SELECT titulaire_activite_code AS code, mode(titulaire_activite_libelle) AS label
            FROM read_parquet('{mans['decp'][0]}') WHERE titulaire_activite_code IS NOT NULL GROUP BY 1"""
    )
    t0 = time.monotonic()
    stats["aids"] = w.load_aids(con, mans["de-minimis"][0], mans["ademe"][0], mans["jaune-assos"][0])
    for sid, kind in (("de-minimis", "de-minimis"), ("ademe", "ademe"), ("jaune-assos", "subvention-association")):
        m = mans[sid][1]
        log.add(sid, status="ok", stage="warehouse", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256,
                rowsUsed=stats["aids"][kind]["rows"], duration=time.monotonic() - t0,
                flags=dict(con.execute("SELECT quality, count(*) FROM aids WHERE kind = ? GROUP BY 1", [kind]).fetchall()))
    t0 = time.monotonic()
    tam = mans.get("eu-tam")
    n_tam = w.load_tam(con, Path(tam[0]) if tam else None, tam[1].extra["files"] if tam else None)
    stats["eu-fts-load"] = w.load_fts(con, mans["eu-fts"][0] if "eu-fts" in mans else None)
    eu = w.load_eu_aids(con)
    stats["aids"].update({k: v for k, v in eu.items() if k in ("aide-etat", "subvention-ue")})
    stats["eu"] = eu
    for sid, kind, extra in (("eu-tam", "aide-etat", {"rowsRaw": n_tam, "duplicatesOfAdeme": eu["dedup"],
                                                        "nationalIdMismatch": eu["tamMismatch"]}),
                             ("eu-fts", "subvention-ue", stats["eu-fts-load"])):
        if sid not in mans:
            continue
        m = mans[sid][1]
        log.add(sid, status="ok", stage="warehouse", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256,
                rowsUsed=eu.get(kind, {}).get("rows", 0), duration=time.monotonic() - t0,
                complete=m.extra.get("complete", True), result=extra)
    print(f"  eu aids: {json.dumps(eu, ensure_ascii=False, default=str)[:300]}", flush=True)
    t0 = time.monotonic()
    w.load_budget(con, mans["plf-destination"][0], mans["budget-vert"][0], mans["smb"][0])
    for sid, table in (("plf-destination", "plf_destination"), ("budget-vert", "budget_vert"), ("smb", "smb")):
        m = mans[sid][1]
        log.add(sid, status="ok", stage="warehouse", fetchedAt=m.fetchedAt, rows=m.rows, sha256=m.sha256,
                rowsUsed=con.execute(f"SELECT count(*) FROM {table}").fetchall()[0][0], duration=time.monotonic() - t0)
    step("agora", w.load_agora, mans["agora"][0])
    step("an-acteurs", w.load_an_reference, mans["an-acteurs"][0])
    stats["an-amendements"] = {"rowsUsed": step("an-amendements", w.load_amendements, mans["an-amendements"][0], TEXT_REF)}
    stats["an-scrutins"] = {"rowsUsed": step("an-scrutins", w.load_scrutins, mans["an-scrutins"][0], DOSSIER_REF)}
    step("eurostat-cofog", public_spending.load, mans["eurostat-cofog"][0])
    return stats


# ─── Scope ─────────────────────────────────────────────────────────────────────

def ranking(con: duckdb.DuckDBPyConnection, limit: int) -> list[str]:
    return [r[0] for r in con.execute(
        """SELECT siren FROM decp_window WHERE siren IS NOT NULL AND quality = 'declared'
           GROUP BY siren ORDER BY round(sum(montant), 2) DESC NULLS LAST, siren LIMIT ?""", [limit]).fetchall()]


def agora_with_contracts(con: duckdb.DuckDBPyConnection) -> list[str]:
    return [r[0] for r in con.execute(
        """SELECT DISTINCT o.siren FROM agora_orgs o
           JOIN decp_window d ON d.siren = o.siren WHERE o.siren IS NOT NULL AND NOT o.person ORDER BY 1""").fetchall()]


def scope_sirens() -> list[str]:
    """Candidates to enrich (used by `collect recherche-entreprises`): needs a built warehouse."""
    con = connect(WAREHOUSE, read_only=True)
    from .aggregates.network import network_candidates

    return list(dict.fromkeys(ranking(con, int(SCOPE_TOP * 1.15)) + agora_with_contracts(con)
                              + network_candidates(con)))


def load_identities(con: duckdb.DuckDBPyConnection, sirens: list[str]) -> int:
    rows = [c for s in dict.fromkeys(sirens) if (c := rech.cached(s))]
    cols = ["siren", "found", "fetchedAt", "name", "fullName", "naf", "natureJuridique", "person",
            "category", "created", "employees", "city", "postcode", "active"]
    table = pa.Table.from_pylist([{k: r.get(k) for k in cols} for r in rows],
                                 schema=pa.schema([(k, pa.bool_() if k in ("found", "person", "active") else pa.string())
                                                   for k in cols]))
    con.register("_t", table)
    con.execute("CREATE OR REPLACE TABLE identities AS SELECT * FROM _t")
    con.unregister("_t")
    return len(rows)


def compute_scope(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Top 1,000 non-person SIRENs + AGORA-registered SIRENs with a contract. Persons/unknown excluded."""
    ok = {r[0] for r in con.execute("SELECT siren FROM identities WHERE found AND NOT person").fetchall()}
    top = [s for s in ranking(con, int(SCOPE_TOP * 1.15)) if s in ok][:SCOPE_TOP]
    agora = [s for s in agora_with_contracts(con) if s in ok]
    scope = list(dict.fromkeys(top + agora))
    con.register("_t", pa.table({"siren": scope, "rank": list(range(len(scope))),
                                 "agora": [s in set(agora) for s in scope]}))
    con.execute("CREATE OR REPLACE TABLE scope AS SELECT * FROM _t")
    con.unregister("_t")
    return scope


def build(log, offline: bool = False) -> None:
    from .aggregates import write_all
    from .aggregates.network import network_candidates

    WAREHOUSE.unlink(missing_ok=True)
    con = connect(WAREHOUSE)
    mans = manifests()
    print("warehouse ...", flush=True)
    stats = load_all(con, mans, log)

    candidates = list(dict.fromkeys(ranking(con, int(SCOPE_TOP * 1.15)) + agora_with_contracts(con)
                                    + network_candidates(con)))
    t0 = time.monotonic()
    if offline:
        counts = {"requested": len(candidates), "fetched": 0, "errors": 0,
                  "cached": sum(1 for s in candidates if rech.cache_path(s).exists())}
    else:
        print(f"recherche-entreprises: {len(candidates)} SIREN ...", flush=True)
        counts = rech.fetch(candidates, max_rps=load_sources()["recherche-entreprises"].fetch.get("max_rps", 6))
    n = load_identities(con, candidates)
    scope = compute_scope(con)
    stats["recherche-entreprises"] = {
        "rows": n, "rowsUsed": len(scope), "sha256": rech.cache_digest(candidates),
        "collectedAt": con.execute("SELECT max(fetchedAt) FROM identities").fetchall()[0][0],
        "persons": con.execute("SELECT count(*) FROM identities WHERE person").fetchall()[0][0],
        "notFound": con.execute("SELECT count(*) FROM identities WHERE NOT found").fetchall()[0][0],
    }
    log.add("recherche-entreprises", status="ok" if not counts["errors"] else "error", stage="enrich",
            rows=n, rowsUsed=len(scope), sha256=stats["recherche-entreprises"]["sha256"],
            duration=time.monotonic() - t0, **counts)
    if n < len(candidates):
        print(f"  warning: {len(candidates) - n} candidates without identity (offline or errors)")
    print(f"scope: {len(scope)} companies", flush=True)

    t0 = time.monotonic()
    written = write_all(con, mans, stats)
    log.add("aggregates", status="ok", stage="aggregates", duration=time.monotonic() - t0, files=written)
    con.close()


def stats_from_warehouse(con: duckdb.DuckDBPyConnection) -> dict:
    """The `stats` that `build` gathers while loading, read back from a built warehouse (for `aggregates`)."""
    from .aggregates.network import network_candidates

    q = lambda sql: con.execute(sql).fetchall()  # noqa: E731
    window_to = q("SELECT max(notified) FROM decp_window")[0][0]
    candidates = list(dict.fromkeys(ranking(con, int(SCOPE_TOP * 1.15)) + agora_with_contracts(con)
                                    + network_candidates(con)))
    return {
        "decp": {"rowsUsed": q("SELECT count(*) FROM decp")[0][0],
                 "window": {"from": w.WINDOW_FROM, "to": str(window_to)}},
        "decp_flags": w.decp_flag_counts(con),
        "aids": {k: {"rows": n, "withSiren": s} for k, n, s in q("SELECT kind, count(*), count(siren) FROM aids GROUP BY 1")},
        # (eu-tam / eu-fts rowsUsed are the "aide-etat" / "subvention-ue" rows above)
        "agora": {"organisations": q("SELECT count(*) FROM agora_orgs")[0][0]},
        "an-amendements": {"rowsUsed": q("SELECT count(*) FROM an_amendements")[0][0]},
        "an-scrutins": {"rowsUsed": q("SELECT count(*) FROM an_scrutins")[0][0]},
        "eurostat-cofog": {"rowsUsed": q("SELECT count(*) FROM cofog")[0][0]},
        "recherche-entreprises": {
            "rows": q("SELECT count(*) FROM identities")[0][0], "rowsUsed": q("SELECT count(*) FROM scope")[0][0],
            "sha256": rech.cache_digest(candidates),
            "collectedAt": q("SELECT max(fetchedAt) FROM identities")[0][0],
        },
    }


def aggregates(log) -> None:
    """Rewrite out/aggregates/ from the warehouse as it is (read-only): no reload, no network."""
    from .aggregates import write_all

    con = connect(WAREHOUSE, read_only=True)
    t0 = time.monotonic()
    written = write_all(con, manifests(), stats_from_warehouse(con))
    log.add("aggregates", status="ok", stage="aggregates", duration=time.monotonic() - t0, files=written)
    con.close()
