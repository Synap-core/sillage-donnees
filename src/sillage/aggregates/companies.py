"""companies/index.json and companies/<siren>.json."""

from __future__ import annotations

from collections import defaultdict

import duckdb

from .. import models
from ..quality import DOUBTS
from ..refs import EMPLOYEES, LEGAL_FORMS, source_ref
from ..warehouse import AID_SOURCES, AID_YEAR, HISTORY_FROM, NATURES

ITEMS_CAP = 100
AIDS_CAP = 100
BUYERS_CAP = 15
LOBBY_CAP = 30  # per exercise year
YEAR_TOP_CAP = 5  # contracts listed per year in the history (largest declared amounts first)
YEAR_BUYERS = 6  # a buyer enters the history when it is among the company's 6 largest of one year
SINGLE_OFFER_MIN = 5  # below this many contracts with a known offer count, no share is shown
OBJECT_MAX = 200
AGORA_FICHE = "https://www.hatvp.fr/fiche-organisation/?organisation={siren}"
AGORA_REGISTER = "https://www.hatvp.fr/le-repertoire/"
ANNUAIRE = "https://annuaire-entreprises.data.gouv.fr/entreprise/{siren}"
AID_LABELS = {
    "de-minimis": "Registre des aides de minimis",
    "ademe": "Aides financières de l'ADEME",
    "subvention-association": "Jaune budgétaire « associations », PLF 2025",
    "aide-etat": "Module de transparence des aides d'État (Commission européenne)",
    "subvention-ue": "Financial Transparency System (Commission européenne)",
}
# Sums of an aid amount: declared rows with an exact value (a range has amount NULL and never enters a sum).
AID_SUM = "coalesce(sum(amount) FILTER (WHERE quality = 'declared'), 0)"
AID_RANGED = "count(*) FILTER (WHERE amount IS NULL AND amount_low IS NOT NULL)"


def _r(x) -> float:
    return round(float(x or 0), 2)


def _cut(s: str | None, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


NOTICE_URL = "https://www.boamp.fr/pages/avis/?q=idweb:{id}"
DOUBT_SHARE_MIN = 0.5   # a flagged contract carrying more than half of a company's total is shown on the company


def _doubt(code: str | None) -> models.Doubt | None:
    return models.Doubt(code=code, label=DOUBTS[code]) if code else None


def _notice(notice_id: str | None) -> models.Notice | None:
    return models.Notice(id=notice_id, url=NOTICE_URL.format(id=notice_id)) if notice_id else None


def company_doubts(con: duckdb.DuckDBPyConnection) -> dict[str, models.CompanyDoubt]:
    """Companies whose declared total rests mostly (> half) on one contract that carries a doubt flag."""
    out = {}
    for s, i, share, n, code, notice in con.execute(
        """SELECT siren, id, montant / total, n, doubt, notice_id FROM (
               SELECT siren, id, montant, doubt, notice_id,
                      sum(montant) OVER (PARTITION BY siren) AS total, count(*) OVER (PARTITION BY siren) AS n,
                      row_number() OVER (PARTITION BY siren ORDER BY montant DESC, id, buyer_siret) AS rk
               FROM decp_window WHERE quality = 'declared' AND siren IS NOT NULL AND montant > 0)
           WHERE rk = 1 AND doubt IS NOT NULL AND montant / total > ?""", [DOUBT_SHARE_MIN]).fetchall():
        what = {"montant-eleve": "montant élevé", "concession": "concession estimée sur toute sa durée",
                "atypique-consolidation": "montant jugé atypique",
                "meme-montant-plusieurs-titulaires": "même montant que pour d'autres titulaires",
                "meme-montant-sans-titulaire": "même montant publié sous plusieurs identifiants"}[code]
        label = (f"{what}, 1 seul contrat, à vérifier" if n == 1
                 else f"{what} : un contrat pèse {round(share * 100)} % du total, à vérifier")
        out[s] = models.CompanyDoubt(label=label,
                                     contractId=i, share=round(share, 3), code=code, notice=_notice(notice))
    return out


def index_rows(con: duckdb.DuckDBPyConnection) -> list[models.CompanyIndexRow]:
    doubts = company_doubts(con)
    rows = con.execute(
        """
        WITH c AS (
            SELECT siren, sum(montant) FILTER (WHERE quality = 'declared') AS total,
                   count(*) AS n, mode(titulaire_nom) AS decp_name
            FROM decp_window WHERE siren IN (SELECT siren FROM scope) GROUP BY 1),
        a AS (SELECT siren, count(*) AS n FROM aids WHERE siren IN (SELECT siren FROM scope) GROUP BY 1)
        SELECT c.siren, coalesce(i.name, c.decp_name, c.siren), i.city, coalesce(c.total, 0), c.n,
               coalesce(a.n, 0)
        FROM c JOIN identities i USING (siren) LEFT JOIN a USING (siren)
        ORDER BY 4 DESC, 1
        """
    ).fetchall()
    return [models.CompanyIndexRow(siren=s, name=n, city=city, total=_r(t), contracts=k, aids=a, doubt=doubts.get(s))
            for s, n, city, t, k, a in rows]


def _brief(i, b, bn, o, nat, d, a, q, off, doubt=None, notice=None) -> models.ContractBrief:
    return models.ContractBrief(
        id=i, buyer=models.BuyerRef(siret=b, name=bn or b), object=_cut(o, OBJECT_MAX) or "Objet non renseigné",
        nature=nat or None, notifiedAt=str(d) if d else None,
        amount=models.Amount(value=None if a is None else _r(a), quality=q), offers=off,
        doubt=_doubt(doubt), notice=_notice(notice))


def histories(con: duckdb.DuckDBPyConnection) -> dict[str, models.CompanyHistory]:
    """Every company in scope, year by year from HISTORY_FROM to the last DECP year (bulk queries, one pass).

    Contracts read `decp` (every valid notification date), so the years of the current window add up exactly to
    the window's totals; aids are counted by AID_YEAR, AGORA activities by their exercise's start year.
    """
    to = con.execute("SELECT year(max(notified)) FROM decp_window").fetchall()[0][0]
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE hist_decp AS
            SELECT *, year(notified) AS year FROM decp
            WHERE date_valid AND year(notified) BETWEEN {HISTORY_FROM} AND {to}
              AND siren IN (SELECT siren FROM scope)""")
    years: dict[str, dict[int, dict]] = defaultdict(lambda: defaultdict(
        lambda: {"contracts": None, "top": [], "aids": [], "lobbying": 0}))
    for s, y, t, c, ab, n, known, single in con.execute(
        """SELECT siren, year, coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0),
                  coalesce(sum(montant) FILTER (WHERE quality = 'ceiling'), 0),
                  coalesce(sum(montant) FILTER (WHERE quality = 'aberrant'), 0),
                  count(*), count(offers), count(*) FILTER (WHERE offers = 1)
           FROM hist_decp GROUP BY 1, 2""").fetchall():
        years[s][y]["contracts"] = (t, c, ab, n, known, single)
    for s, y, *row in con.execute(
        f"""SELECT siren, year, id, buyer_siret, buyer_name, objet, nature, notified, montant, quality, offers,
                   doubt, notice_id
            FROM hist_decp
            QUALIFY row_number() OVER (PARTITION BY siren, year ORDER BY
                CASE WHEN quality = 'declared' THEN montant END DESC NULLS LAST, notified DESC, id, buyer_siret,
                titulaire_id)
                <= {YEAR_TOP_CAP}
            ORDER BY siren, year, CASE WHEN quality = 'declared' THEN montant END DESC NULLS LAST, notified DESC,
                     id, buyer_siret, titulaire_id""").fetchall():
        years[s][y]["top"].append(_brief(*row))
    for s, y, k, nat, t, n in con.execute(
        f"""SELECT siren, {AID_YEAR} AS y, kind, nature, {AID_SUM}, count(*)
            FROM aids WHERE siren IN (SELECT siren FROM scope) AND y BETWEEN {HISTORY_FROM} AND {to}
            GROUP BY ALL ORDER BY 1, 2, 5 DESC, 3, 4""").fetchall():
        years[s][y]["aids"].append(models.YearAid(kind=k, nature=nat, total=_r(t), count=n))
    for s, y, n in con.execute(
        f"""SELECT o.siren, a.year, count(*) FROM agora_activities a
            JOIN (SELECT DISTINCT id, siren FROM agora_orgs WHERE NOT person AND siren IN (SELECT siren FROM scope)) o
              ON a.org_id = o.id
            WHERE a.year BETWEEN {HISTORY_FROM} AND {to} GROUP BY 1, 2""").fetchall():
        years[s][y]["lobbying"] = n
    buyers: dict[str, list[models.BuyerYears]] = defaultdict(list)
    current: tuple | None = None
    for s, b, name, y, t, n in con.execute(
        f"""WITH yb AS (
                SELECT siren, buyer_siret, year, coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0) AS t,
                       count(*) AS n
                FROM hist_decp GROUP BY 1, 2, 3),
            kept AS (
                SELECT DISTINCT siren, buyer_siret FROM yb
                QUALIFY row_number() OVER (PARTITION BY siren, year ORDER BY round(t, 2) DESC, n DESC, buyer_siret)
                    <= {YEAR_BUYERS}),
            names AS (SELECT siren, buyer_siret, mode(buyer_name) AS name FROM hist_decp GROUP BY 1, 2)
            SELECT siren, buyer_siret, name, year, t, n FROM (
                SELECT *, sum(t) OVER (PARTITION BY siren, buyer_siret) AS all_t
                FROM yb JOIN kept USING (siren, buyer_siret) JOIN names USING (siren, buyer_siret))
            ORDER BY siren, round(all_t, 2) DESC, buyer_siret, year""").fetchall():
        if current != (s, b):
            buyers[s].append(models.BuyerYears(siret=b, name=name or b, years=[]))
            current = (s, b)
        buyers[s][-1].years.append(models.YearTotal(year=y, total=_r(t), count=n))
    out = {}
    for s in set(years) | set(buyers):
        rows = []
        for y in sorted(years[s]):
            v = years[s][y]
            t, c, ab, n, known, single = v["contracts"] or (0, 0, 0, 0, 0, 0)
            rows.append(models.CompanyYear(
                year=y, aids=v["aids"], lobbying=v["lobbying"],
                contracts=models.YearContracts(
                    total=_r(t), excluded=models.Excluded(ceiling=_r(c), aberrant=_r(ab)), count=n,
                    offersKnown=known, singleOffer=single, top=v["top"])))
        out[s] = models.CompanyHistory(**{"from": HISTORY_FROM, "to": to}, years=rows, buyers=buyers.get(s, []))
    return out


def aid_refs(mans: dict) -> dict[str, models.SourceRef]:
    """The SourceRef of each aid kind whose source has a snapshot (the EU sources are optional)."""
    return {k: source_ref(sid, mans[sid][1], label=AID_LABELS[k]) for k, sid in AID_SOURCES.items() if sid in mans}


def company_aids(con: duckdb.DuckDBPyConnection, siren: str, refs: dict[str, models.SourceRef]) -> models.CompanyAids:
    """A company's aids. No total ever mixes two natures: `total` is "montant-attribue" only, byKind is per
    (kind, nature), byNature per nature; a range (amount NULL, amount_low/high) is counted, never summed."""
    tam_ref = refs.get("aide-etat")
    total, count = con.execute(
        f"""SELECT coalesce(sum(amount) FILTER (WHERE quality = 'declared' AND nature = 'montant-attribue'), 0),
                   count(*) FROM aids WHERE siren = ?""", [siren]).fetchall()[0]
    items = []
    for k, nat, g, o, d, y, a, q, lo, hi, also_in, also_ref in con.execute(
            f"""SELECT kind, nature, grantor, object, date, {AID_YEAR}, amount, quality, amount_low, amount_high,
                       also_in, also_ref
                FROM aids WHERE siren = ?
                ORDER BY date DESC NULLS LAST, {AID_YEAR} DESC NULLS LAST, amount DESC NULLS LAST,
                         amount_low DESC NULLS LAST, kind, nature, grantor, object, ref
                LIMIT {AIDS_CAP}""", [siren]).fetchall():
        also = None
        if also_in and "eu-tam" in also_in and tam_ref is not None:
            also = [tam_ref.model_copy(update={"label": f"{tam_ref.label}, réf. {also_ref}"})]
        items.append(models.AidRow(
            kind=k, nature=nat, grantor=g, object=_cut(o, OBJECT_MAX) or "Objet non renseigné",
            date=str(d) if d else None, year=y,
            amount=models.Amount(value=None if a is None else _r(a), quality=q),
            range=models.AidRange(low=_r(lo), high=None if hi is None else _r(hi)) if a is None and lo is not None
            else None,
            alsoIn=also, source=refs[k]))
    by_kind = [
        models.AidKindTotal(kind=k, nature=nat, total=_r(t), count=n, ranged=rg or None, source=refs[k],
                            **{"from": str(lo) if lo else None, "to": str(hi) if hi else None})
        for k, nat, t, n, rg, lo, hi in con.execute(
            f"""SELECT kind, nature, {AID_SUM}, count(*), {AID_RANGED}, min(date), max(date)
                FROM aids WHERE siren = ? GROUP BY kind, nature ORDER BY 3 DESC, 4 DESC, 1, 2""", [siren]).fetchall()
    ]
    by_nature = [
        models.AidNatureTotal(nature=nat, label=NATURES[nat], total=_r(t), count=n, ranged=rg or None)
        for nat, t, n, rg in con.execute(
            f"""SELECT nature, {AID_SUM}, count(*), {AID_RANGED} FROM aids WHERE siren = ?
                GROUP BY nature ORDER BY 2 DESC, 3 DESC, 1""", [siren]).fetchall()
    ]
    return models.CompanyAids(total=_r(total), count=count, byKind=by_kind, byNature=by_nature, items=items)


def build_all(con: duckdb.DuckDBPyConnection, mans: dict, generated_at: str):
    """Yield (siren, Company) for every company in scope."""
    decp_ref = source_ref("decp", mans["decp"][1], label="DECP consolidées")
    refs = aid_refs(mans)
    agora_m = mans["agora"][1]
    naf = dict(con.execute("SELECT code, label FROM naf_labels").fetchall())
    ident = {r[0]: r for r in con.execute(
        """SELECT siren, name, naf, natureJuridique, city, created, employees, fetchedAt
           FROM identities WHERE siren IN (SELECT siren FROM scope)""").fetchall()}
    history = histories(con)
    doubts = company_doubts(con)
    for idx in index_rows(con):
        s = idx.siren
        _, name, naf_code, nature, city, created, employees, fetched = ident[s]
        legal = models.Legal(
            form=LEGAL_FORMS.get((nature or "")[:2]), naf=naf_code, nafLabel=naf.get(naf_code), city=city,
            created=created, employees=EMPLOYEES.get(employees or ""),
        )
        identity = source_ref("recherche-entreprises", None, label="Annuaire des entreprises",
                              url=ANNUAIRE.format(siren=s), date=fetched[:10])
        tot = con.execute(
            """SELECT coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0),
                      coalesce(sum(montant) FILTER (WHERE quality = 'ceiling'), 0),
                      coalesce(sum(montant) FILTER (WHERE quality = 'aberrant'), 0),
                      count(*), count(*) FILTER (WHERE offers IS NOT NULL),
                      count(*) FILTER (WHERE offers = 1)
               FROM decp_window WHERE siren = ?""", [s]).fetchall()[0]
        by_year = [models.YearTotal(year=y, total=_r(t), count=n) for y, t, n in con.execute(
            """SELECT year(notified), coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0), count(*)
               FROM decp_window WHERE siren = ? GROUP BY 1 ORDER BY 1""", [s]).fetchall()]
        by_buyer = [models.BuyerTotal(siret=b, name=n or b, total=_r(t), count=k) for b, n, t, k in con.execute(
            f"""SELECT buyer_siret, mode(buyer_name),
                       coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0), count(*)
                FROM decp_window WHERE siren = ? GROUP BY 1
                ORDER BY round(coalesce(sum(montant) FILTER (WHERE quality = 'declared'), 0), 2) DESC, 4 DESC, 1
                LIMIT {BUYERS_CAP}""",
            [s]).fetchall()]
        items = [
            models.ContractRow(
                id=i, buyer=models.BuyerRef(siret=b, name=bn or b), object=_cut(o, OBJECT_MAX) or "Objet non renseigné",
                cpv=cpv or None, procedure=proc or None, nature=nat or None,
                notifiedAt=str(d) if d else None,
                amount=models.Amount(value=None if a is None else _r(a), quality=q), offers=off,
                doubt=_doubt(dbt), notice=_notice(nid), source=decp_ref,
            )
            for i, b, bn, o, cpv, proc, nat, d, a, q, off, dbt, nid in con.execute(
                f"""SELECT id, buyer_siret, buyer_name, objet, cpv, procedure, nature, notified, montant,
                           quality, offers, doubt, notice_id
                    FROM decp_window WHERE siren = ?
                    ORDER BY notified DESC, montant DESC NULLS LAST, id, buyer_siret, titulaire_id
                    LIMIT {ITEMS_CAP}""", [s]).fetchall()
        ]
        contracts = models.CompanyContracts(
            total=_r(tot[0]), excluded=models.Excluded(ceiling=_r(tot[1]), aberrant=_r(tot[2])), count=tot[3],
            byYear=by_year, byBuyer=by_buyer, doubt=doubts.get(s),
            singleOfferShare=round(tot[5] / tot[4], 3) if tot[4] >= SINGLE_OFFER_MIN else None,
            items=items,
        )
        aids = company_aids(con, s, refs)
        org = next(iter(con.execute(
            "SELECT id, name FROM agora_orgs WHERE siren = ? AND NOT person ORDER BY id LIMIT 1", [s]).fetchall()), None)
        if org:
            acts = [models.LobbyActivity(year=y, object=_cut(o, 300), domains=list(dom or []))
                    for y, o, dom in con.execute(
                        f"""SELECT year, object, domains FROM agora_activities WHERE org_id = ?
                            QUALIFY row_number() OVER (PARTITION BY year ORDER BY activity_id DESC) <= {LOBBY_CAP}
                            ORDER BY year DESC NULLS LAST, activity_id DESC""", [org[0]]).fetchall()]
            lobbying = models.CompanyLobbying(
                registered=True,
                organisation=models.LobbyOrgRef(id=org[0], name=org[1], url=AGORA_FICHE.format(siren=s)),
                activities=acts,
                source=source_ref("agora", agora_m, label="Répertoire AGORA (HATVP)", url=AGORA_FICHE.format(siren=s)),
            )
        else:
            # Matched by SIREN only (never by name): a group may be registered under another of its companies.
            lobbying = models.CompanyLobbying(
                registered=False, activities=[],
                source=source_ref("agora", agora_m, label="Répertoire AGORA (HATVP)", url=AGORA_REGISTER))
        yield s, models.Company(siren=s, name=idx.name, legal=legal, identity=identity, contracts=contracts,
                                aids=aids, lobbying=lobbying, history=history.get(s), updatedAt=generated_at)
