"""plf2027.json: projet de loi de finances pour 2027 (bill n° 3210) at the Assemblée nationale."""

from __future__ import annotations

import re

import duckdb

from .. import models
from ..refs import source_ref

BILL = models.Bill(
    number=3210, title="Projet de loi de finances pour 2027",
    url="https://www.assemblee-nationale.fr/dyn/17/dossiers/DLR5L17N54629",
)
# From the AN legislative file (dossier DLR5L17N54629). `sillage check` verifies that the first
# plenary vote is on 2026-10-13 and that no plenary vote predates it.
TIMELINE = [
    ("2026-10-01", "Dépôt du projet à l'Assemblée nationale"),
    ("2026-10-09", "Rejet en commission des finances"),
    ("2026-10-13", "Séance publique, première partie (recettes)"),
    ("2026-11-17", "Fin du délai de première lecture, puis Sénat"),
]
SEANCE = "PO838901"
AMENDMENT_URL = "https://www.assemblee-nationale.fr/dyn/17/amendements/{uid}"
SCRUTIN_URL = "https://www.assemblee-nationale.fr/dyn/17/scrutins/{n}"
THEME_CAP = 40
TITLE_MAX = 160

# One theme per amendment: the first bucket whose keywords appear in the exposé or dispositif.
THEMES = [
    ("recherche-innovation", "Crédit d'impôt recherche et innovation",
     r"cr[ée]dit d.imp[ôo]ts? (?:en faveur de la |de la |pour la )?(?:recherche|innovation)|\bCIR\b|\bCII\b|244 quater B"),
    ("entreprises", "Entreprises",
     r"imp[ôo]t sur les soci[ée]t[ée]s|\bIS\b|multinationale|surtaxe|contribution exceptionnelle sur les b[ée]n[ée]fices|"
     r"\bCVAE\b|imp[ôo]ts de production|rachats? d.actions|dividendes?"),
    ("patrimoine", "Patrimoine et hauts revenus",
     r"patrimoine|fortune|\bIFI\b|\bISF\b|holding|hauts revenus|taxe zucman|successions?|donations?"),
    ("menages", "Ménages",
     r"imp[ôo]t sur le revenu|bar[èe]me|quotient familial|pouvoir d.achat|m[ée]nages|retrait[ée]s?|pensions?"),
    ("logement", "Logement", r"logement|locati|\bAPL\b|pr[êe]t [àa] taux z[ée]ro|\bPTZ\b|immobili"),
    ("energie", "Énergie et climat",
     r"[ée]nergi|carbone|climat|[ée]lectricit|\bTICPE\b|accise|carburant|photovolta|r[ée]novation [ée]nerg|v[ée]hicule"),
    ("collectivites", "Collectivités", r"collectivit[ée]s|\bDGF\b|dotation|communes?|d[ée]partements?|r[ée]gions?"),
    ("solidarite", "Solidarité, dons et associations", r"associations?|\bdons?\b|m[ée]c[ée]nat|solidarit"),
]
_THEMES = [(i, label, re.compile(p, re.I)) for i, label, p in THEMES]

_LEAD = re.compile(
    r"^(?:le présent|cet|ce|par cet|le) (?:sous-)?amendement(?: [^,.]{0,80}?)?,? "
    r"(?:vise|a pour (?:objet|objectif|but)|propose|tend|permet|entend|cherche)(?: à| de| d’| d')?\s*",
    re.I,
)


def summary(expose: str, dispositif: str) -> str:
    text = expose or dispositif or ""
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    s = _LEAD.sub("", first).strip()
    s = s[:1].upper() + s[1:] if s else "Amendement sans exposé sommaire"
    return s if len(s) <= TITLE_MAX else s[: TITLE_MAX - 1].rstrip(" ,;:") + "…"


def article_label(raw: str) -> str:
    raw = " ".join((raw or "").split())
    m = re.match(r"^(APRÈS|AVANT) ART\. (.+)$", raw, re.I)
    if m:
        return f"{m.group(1).capitalize()} l'art. {m.group(2).lower()}"
    m = re.match(r"^ART\. (.+)$", raw, re.I)
    if m:
        return f"Art. {m.group(1).lower()}"
    return raw[:1].upper() + raw[1:].lower() if raw else "Article non précisé"


def theme_of(text: str) -> str | None:
    for i, _, rx in _THEMES:
        if rx.search(text):
            return i
    return None


def vote_counts(con: duckdb.DuckDBPyConnection, as_of: str | None = None) -> dict:
    where = "is_amendment" + (f" AND date <= '{as_of}'" if as_of else "")
    n, adopted, last = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE sort = 'adopté'), max(date) FROM an_scrutins WHERE {where}"
    ).fetchall()[0]
    return {"publicVotes": n, "adopted": adopted, "asOf": last}


def build(con: duckdb.DuckDBPyConnection, mans: dict) -> models.Plf2027:
    am_m, sc_m, ag_m = mans["an-amendements"][1], mans["an-scrutins"][1], mans["agora"][1]
    rows = con.execute(
        f"""
        SELECT a.uid, a.number, a.article, a.author_type, p.prenom, p.nom, g.abbrev, a.sort, a.irrecevable,
               a.date_sort, a.date_depot, a.expose, a.dispositif, s.numero, s.date, s.pour, s.contre, s.abstention
        FROM an_amendements a
        LEFT JOIN an_acteurs p ON p.uid = a.author_ref
        LEFT JOIN an_organes g ON g.uid = a.group_ref
        LEFT JOIN an_scrutins s ON s.is_amendment AND a.organe_examen = '{SEANCE}'
                               AND s.amendment_order = CAST(a."order" AS VARCHAR)
        """
    ).fetchall()
    buckets: dict[str, list[tuple]] = {i: [] for i, _, _ in THEMES}
    for (uid, number, article, atype, prenom, nom, group, sort, irrecevable, dsort, ddepot, expose, dispositif,
         scrutin, sdate, pour, contre, abst) in rows:
        if irrecevable:
            continue  # never discussed: no sort in the contract's vocabulary
        theme = theme_of(f"{expose} {dispositif}")
        if theme is None:
            continue
        if atype == "Gouvernement":
            author, grp = "Gouvernement", "Gouvernement"
        else:
            author, grp = f"{prenom} {nom}".strip(), group or "Non renseigné"
        if scrutin is not None:
            src = source_ref("an-scrutins", sc_m, label=f"Scrutin public n° {scrutin}", url=SCRUTIN_URL.format(n=scrutin))
        else:
            src = source_ref("an-amendements", am_m, label=f"Amendement n° {number}", url=AMENDMENT_URL.format(uid=uid))
        a = models.Amendment(
            number=number, article=article_label(article), title=summary(expose, dispositif), author=author,
            group=grp, sort=sort or "en-attente",
            votes=models.Votes(pour=pour, contre=contre, abstention=abst) if scrutin is not None else None,
            scrutin=scrutin, date=sdate or dsort or ddepot, url=AMENDMENT_URL.format(uid=uid), source=src,
        )
        rank = (0 if a.sort == "adopte" and scrutin else 1 if scrutin else 2 if a.sort == "adopte" else 3)
        buckets[theme].append((rank, -(scrutin or 0), number, a))
    themes = [
        models.Theme(id=i, label=label, amendments=[x[3] for x in sorted(buckets[i], key=lambda x: x[:3])[:THEME_CAP]])
        for i, label, _ in THEMES
    ]
    n_amendments = con.execute("SELECT count(*) FROM an_amendements").fetchall()[0][0]
    votes = vote_counts(con)
    year = 2025
    acts, orgs = con.execute(
        f"""SELECT count(*), count(DISTINCT org_id) FROM agora_activities WHERE year = {year} AND cir_cii"""
    ).fetchall()[0]
    top = [models.LobbyOrg(id=i, name=n, activities=k) for i, n, k in con.execute(
        f"""SELECT a.org_id, o.name, count(*) FROM agora_activities a JOIN agora_orgs o ON o.id = a.org_id
            WHERE a.year = {year} AND a.cir_cii AND NOT o.person GROUP BY 1, 2 ORDER BY 3 DESC, 2 LIMIT 15""").fetchall()]
    current = max(d for d, _ in TIMELINE if d <= (votes["asOf"] or "9999"))
    return models.Plf2027(
        bill=BILL,
        timeline=[models.TimelineItem(date=d, label=l, current=True if d == current else None) for d, l in TIMELINE],
        counts=models.Counts(amendments=n_amendments, publicVotes=votes["publicVotes"], adopted=votes["adopted"],
                             asOf=votes["asOf"]),
        themes=themes,
        lobbying=models.Lobbying(
            year=year, activities=acts, organisations=orgs, topic="crédit d'impôt recherche ou innovation",
            topOrganisations=top,
            source=source_ref("agora", ag_m, label=f"Répertoire AGORA (HATVP), activités déclarées pour {year}"),
        ),
        sources=models.Plf2027Sources(
            amendements=source_ref("an-amendements", am_m, label="Amendements au PLF 2027 (texte n° 3210)"),
            scrutins=source_ref("an-scrutins", sc_m, label="Scrutins publics sur le PLF 2027"),
        ),
    )
