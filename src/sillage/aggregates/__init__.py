"""Write out/aggregates/*.json exactly as typed in contract/aggregates.ts (validated by models.py)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import duckdb
from pydantic import BaseModel, TypeAdapter

from .. import models
from ..config import AGGREGATES
from ..manifest import load_sources
from ..quality import REASONS
from ..refs import DECP_URL, source_ref
from ..snapshot import now_iso
from . import budget, charts, companies, network, plf2027, public_spending


def write_json(path: Path, model: BaseModel | list) -> int:
    """Validate (again, via a round trip) and write compact JSON; returns bytes written."""
    if isinstance(model, list):
        data = [models.dump(m) for m in model]
        TypeAdapter(list[models.CompanyIndexRow]).validate_python(data)
    else:
        data = models.dump(model)
        type(model).model_validate(data)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return len(text.encode())


NBSP = "\u00a0"


def fmt_int(n: int) -> str:
    return f"{n:,}".replace(",", NBSP)


def fmt_eur(x: float) -> str:
    v, unit = (x / 1e9, "Md€") if abs(x) >= 1e9 else (x / 1e6, "M€")
    return f"{v:,.1f}".replace(",", NBSP).replace(".", ",") + f"{NBSP}{unit}"


def fmt_day(d: str) -> str:
    y, m, j = d.split("-")
    return f"{j}/{m}/{y}"


def home(con: duckdb.DuckDBPyConnection, mans: dict, stats: dict, index: list[models.CompanyIndexRow],
         budget_model: models.Budget, plf: models.Plf2027) -> models.Home:
    win = stats["decp"]["window"]
    decp_ref = source_ref("decp", mans["decp"][1], label="DECP consolidées", url=DECP_URL)
    total, n, n_ceiling, ceiling, n_aberrant = con.execute(
        """SELECT sum(montant) FILTER (WHERE quality = 'declared'),
                  count(DISTINCT (id, buyer_siret)),
                  count(DISTINCT (id, buyer_siret)) FILTER (WHERE quality = 'ceiling'),
                  sum(contract_amount) FILTER (WHERE quality = 'ceiling'),
                  count(DISTINCT (id, buyer_siret)) FILTER (WHERE quality = 'aberrant')
           FROM decp_window"""
    ).fetchall()[0]
    period = f"Du {fmt_day(win['from'])} au {fmt_day(win['to'])}"
    bg = next(t for t in budget_model.byBudgetType if t.code == "BG")
    stats_ = [
        models.Stat(
            label="Contrats publics attribués (montant déclaré)", value=round(total, 2), unit="€", quality="declared",
            note=f"{period}. Hors plafonds (accords-cadres, systèmes d'acquisition dynamique, marchés à plusieurs titulaires et "
                 f"accords publiés en plusieurs marchés au même montant : {fmt_eur(ceiling)}, "
                 f"{fmt_int(n_ceiling)} contrats) et "
                 f"montants aberrants ({fmt_int(n_aberrant)} contrats), comptés à part.",
            source=decp_ref,
        ),
        models.Stat(label="Contrats publics notifiés", value=n, unit="contrats", quality="declared",
                    note=f"{period}, après dédoublonnage (identifiant du marché, SIRET de l'acheteur).",
                    source=decp_ref),
        models.Stat(label="Budget général 2025 (PLF)", value=bg.cp, unit="€", quality="declared",
                    note="Crédits de paiement demandés par le projet de loi de finances pour 2025.",
                    source=budget_model.source),
        models.Stat(label="Votes publics sur les amendements du PLF 2027", value=plf.counts.publicVotes,
                    unit="scrutins", quality="declared",
                    note=f"Dont {plf.counts.adopted} amendements adoptés, au {fmt_day(plf.counts.asOf)}.",
                    source=plf.sources.scrutins),
    ]
    top_buyers = [
        models.TopBuyer(siret=s, name=nm or s, total=round(t, 2), contracts=k)
        for s, nm, t, k in con.execute(
            """SELECT buyer_siret, mode(buyer_name), sum(montant), count(DISTINCT id)
               FROM decp_window WHERE quality = 'declared' AND montant IS NOT NULL
               GROUP BY 1 ORDER BY 3 DESC, 1 LIMIT 10"""
        ).fetchall()
    ]
    return models.Home(
        stats=stats_,
        topCompanies=[models.TopCompany(siren=r.siren, name=r.name, total=r.total, contracts=r.contracts,
                                        doubt=r.doubt)
                      for r in index[:10]],
        topBuyers=top_buyers,
        topBuyersBySiren=top_buyers_by_siren(con),
        window=models.Window(**{"from": win["from"], "to": win["to"]}),
        source=decp_ref,
    )


def top_buyers_by_siren(con: duckdb.DuckDBPyConnection) -> list[models.TopBuyerSiren]:
    """The buyers ranking by legal entity: the establishments of one SIREN added (the AP-HP appears under its head
    office and under its purchasing agency), each establishment kept. A SIRET without a valid SIREN stays alone."""
    out = []
    for siren, name, total, k in con.execute(
        """SELECT buyer_siren, mode(buyer_name), sum(montant), count(DISTINCT (id, buyer_siret))
           FROM decp_window WHERE quality = 'declared' AND montant IS NOT NULL AND buyer_siren IS NOT NULL
           GROUP BY 1 ORDER BY round(sum(montant), 2) DESC, 1 LIMIT 10""").fetchall():
        estabs = [models.Establishment(siret=s, name=n or s, total=round(t, 2), contracts=c) for s, n, t, c in
                  con.execute(
                      """SELECT buyer_siret, mode(buyer_name), sum(montant), count(DISTINCT id) FROM decp_window
                         WHERE quality = 'declared' AND montant IS NOT NULL AND buyer_siren = ?
                         GROUP BY 1 ORDER BY round(sum(montant), 2) DESC, 1""", [siren]).fetchall()]
        # the entity's name: the head office's (the establishment with the largest total), not an agency's
        out.append(models.TopBuyerSiren(siren=siren, name=min(estabs, key=lambda e: len(e.name)).name, total=round(total, 2), contracts=k,
                                        establishments=estabs))
    return out


def meta(con: duckdb.DuckDBPyConnection, mans: dict, stats: dict, scope_n: int, generated_at: str) -> models.Meta:
    win = stats["decp"]["window"]
    rows_used = {
        "decp": stats["decp"]["rowsUsed"],
        "de-minimis": stats["aids"]["de-minimis"]["rows"],
        "ademe": stats["aids"]["ademe"]["rows"],
        "jaune-assos": stats["aids"]["subvention-association"]["rows"],
        "agora": stats["agora"]["organisations"],
        "an-amendements": stats["an-amendements"]["rowsUsed"],
        "an-scrutins": stats["an-scrutins"]["rowsUsed"],
        "plf-destination": con.execute("SELECT count(*) FROM plf_destination").fetchall()[0][0],
        "budget-vert": con.execute("SELECT count(*) FROM budget_vert").fetchall()[0][0],
        "smb": con.execute("SELECT count(*) FROM smb").fetchall()[0][0],
        "eurostat-cofog": stats["eurostat-cofog"]["rowsUsed"],
        "eu-tam": stats["aids"].get("aide-etat", {}).get("rows", 0),
        "eu-fts": stats["aids"].get("subvention-ue", {}).get("rows", 0),
    }
    sources = []
    for sid, src in load_sources().items():
        if sid not in models.SourceId.__args__:
            continue  # reference data without a contract id (an-acteurs)
        if src.optional and sid not in mans:
            continue  # optional source without a snapshot (eu-tam, eu-fts)
        if sid == "recherche-entreprises":
            r = stats[sid]
            sources.append(models.SourceMeta(
                id=sid, name=src.name, publisher=src.publisher, url=src.url, licence=src.licence,
                cadence=src.cadence, lastUpdated=r["collectedAt"][:10], collectedAt=r["collectedAt"],
                rows=r["rows"], rowsUsed=r["rowsUsed"], sha256=r["sha256"], limits=src.limits))
            continue
        m = mans[sid][1]
        sources.append(models.SourceMeta(
            id=sid, name=src.name, publisher=src.publisher, url=src.url, licence=src.licence, cadence=src.cadence,
            lastUpdated=m.lastUpdated or m.fetchedAt[:10], collectedAt=m.fetchedAt, rows=m.rows or 0,
            rowsUsed=rows_used[sid], sha256=m.sha256, limits=src.limits))

    flags = stats["decp_flags"]
    by_q: dict[str, dict] = {}
    for f in flags:
        q = by_q.setdefault(f["quality"], {"rows": 0, "amount": 0.0, "reasons": []})
        q["rows"] += f["rows"]
        q["amount"] += f["amount"]
        q["reasons"].append(f)
    period = f"contrats notifiés du {fmt_day(win['from'])} au {fmt_day(win['to'])}"
    missing = sum(f["rows"] for f in flags if f["reason"] == "montant-absent")
    ab = by_q.get("aberrant", {"rows": 0, "amount": 0, "reasons": []})
    ceiling_detail = " ; ".join(
        f"{REASONS[f['reason']][:1].upper()}{REASONS[f['reason']][1:]} : {fmt_int(f['rows'])} lignes, "
        f"{fmt_int(f['contracts'])} marchés, {fmt_eur(f['amount'])}"
        for f in by_q.get("ceiling", {"reasons": []})["reasons"])
    ab_detail = " ; ".join(f"{REASONS[f['reason']]} : {fmt_int(f['rows'])} lignes" for f in ab["reasons"])
    decp_quality = [
        models.QualityCount(
            quality="declared", rows=by_q["declared"]["rows"], amount=round(by_q["declared"]["amount"], 2),
            note=f"Lignes (contrat × titulaire), {period}, marchés à un seul titulaire. Compris dans les totaux. "
                 f"Dont {fmt_int(missing)} lignes sans montant."),
        models.QualityCount(
            quality="ceiling", rows=by_q.get("ceiling", {"rows": 0})["rows"],
            amount=round(by_q.get("ceiling", {"amount": 0})["amount"], 2),
            note=f"Exclus des totaux ; montant compté une fois par marché. {ceiling_detail}."),
        models.QualityCount(
            quality="aberrant", rows=ab["rows"], amount=0,
            note=f"Montants non additionnés (leur somme brute, {fmt_eur(ab['amount'])}, n'a pas de sens). "
                 f"Exclus des totaux. Détail : {ab_detail}."),
    ]
    return models.Meta(
        contractVersion=models.CONTRACT_VERSION, generatedAt=generated_at, sources=sources,
        decpQuality=decp_quality,
        scope=models.Scope(companies=scope_n,
                           rule=_scope_rule(win)),
    )


def _scope_rule(win: dict) -> str:
    from ..build import SCOPE_RULE

    return SCOPE_RULE.format(start=fmt_day(win["from"]), end=fmt_day(win["to"]))


def write_all(con: duckdb.DuckDBPyConnection, mans: dict, stats: dict) -> dict:
    generated_at = now_iso()
    tmp = AGGREGATES.with_name("aggregates.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    sizes: dict[str, int] = {}
    budget_model = budget.build(con, mans)
    sizes["budget.json"] = write_json(tmp / "budget.json", budget_model)
    plf = plf2027.build(con, mans)
    sizes["plf2027.json"] = write_json(tmp / "plf2027.json", plf)
    net = network.build(con, source_ref("decp", mans["decp"][1], label="DECP consolidées", url=DECP_URL))
    sizes["network.json"] = write_json(tmp / "network.json", net)
    spending = public_spending.build(con, mans["eurostat-cofog"][1])
    sizes["public-spending.json"] = write_json(tmp / "public-spending.json", spending)
    chart_list = charts.build(con, mans, spending)
    sizes["charts/*.json"] = charts.write(tmp / "charts", chart_list)
    index = companies.index_rows(con)
    sizes["companies/index.json"] = write_json(tmp / "companies" / "index.json", index)
    company_bytes = 0
    for siren, company in companies.build_all(con, mans, generated_at):
        company_bytes += write_json(tmp / "companies" / f"{siren}.json", company)
    sizes["companies/<siren>.json"] = company_bytes
    sizes["home.json"] = write_json(tmp / "home.json", home(con, mans, stats, index, budget_model, plf))
    sizes["meta.json"] = write_json(tmp / "meta.json", meta(con, mans, stats, len(index), generated_at))
    shutil.rmtree(AGGREGATES, ignore_errors=True)
    tmp.rename(AGGREGATES)
    total = sum(sizes.values())
    print(f"aggregates: {len(index)} companies, {len(chart_list)} charts, {total / 1e6:.1f} MB", flush=True)
    return {"bytes": total, "companies": len(index), "sizes": sizes}
