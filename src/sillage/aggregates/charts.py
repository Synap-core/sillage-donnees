"""charts/: the chart catalogue (contract/charts.ts): `charts/index.json` plus one `charts/<id>.json` per chart.

Every chart is computed from the warehouse (and the public-spending receipt already built), asks one question, states
one neutral reading computed from its rows, and says what it does not show. Patterns are « signaux à examiner »:
never a finding about one contract, buyer or company. `sillage check` validates the files and the wording
(check_charts.py).

Rules shared by every chart (see contract/charts.ts):
- contracts are counted once per (identifiant, SIRET de l'acheteur) and dated by their FIRST notification;
- totals sum declared amounts only: ceilings (accords-cadres, several titulaires) and aberrant values never;
- competition fields are filled well only from 2024, so competition charts start in 2024;
- amounts of different aid natures are never added together;
- every ORDER BY ends on a unique key, money is rounded before it is sorted: two builds write the same bytes.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path

import duckdb

from .. import models_charts as mc
from .. import models_public_spending as ps
from ..manifest import load_sources
from ..refs import CPV_DIVISIONS, DECP_URL, DEPARTEMENTS, source_ref
from ..warehouse import AID_SOURCES, AID_YEAR, HISTORY_FROM, NATURES, WINDOW_FROM

NBSP = " "

THEMES: list[tuple[str, str]] = [
    ("concurrence", "Concurrence"),
    ("seuils", "Seuils"),
    ("avenants", "Avenants"),
    ("acheteurs", "Acheteurs"),
    ("transparence", "Transparence"),
    ("accords-cadres", "Accords-cadres"),
    ("commande-publique", "Commande publique"),
    ("territoires", "Territoires"),
    ("depense-publique", "Dépense publique"),
    ("dette", "Dette"),
    ("aides", "Aides publiques"),
]

# A contract passed without any publicity or call for competition (« marché (négocié) passé sans publicité ni mise en
# concurrence préalable », every spelling DECP uses).
NO_PUBLICITY = "regexp_matches(lower(coalesce(procedure, '')), 'sans publicit')"
# EU Single Market Scoreboard, public procurement: « single bidder » and « no calls for bids » indicators.
EU_SINGLE_BID = [
    {"from": None, "to": 10.0, "label": "Tableau de bord européen : vert (10 % ou moins)", "tone": "good"},
    {"from": 10.0, "to": 20.0, "label": "orange (de 10 à 20 %)", "tone": "middle"},
    {"from": 20.0, "to": None, "label": "rouge (plus de 20 %)", "tone": "bad"},
]
EU_NO_CALLS = [
    {"from": None, "to": 5.0, "label": "Tableau de bord européen : vert (5 % ou moins)", "tone": "good"},
    {"from": 5.0, "to": 10.0, "label": "orange (de 5 à 10 %)", "tone": "middle"},
    {"from": 10.0, "to": None, "label": "rouge (10 % ou plus)", "tone": "bad"},
]
SECTOR_MIN = 1000              # contracts behind a sector's rate, below it a rate is too noisy to show
CONCENTRATION_MIN_CONTRACTS = 20
CONCENTRATION_LIST = 50
TOP = 15

# Said on every chart built from DECP (the dataset's own edges).
DECP_40K = ("La publication des données est obligatoire à partir de 40 000 € HT : les marchés plus petits sont "
            "en partie absents, et les montants sont hors taxes, au moment de la notification.")
NOT_A_FINDING = ("Ce que ce graphique ne dit pas : rien sur un contrat, un acheteur ou une entreprise en particulier. "
                 "Un écart est un signal à examiner, pas la preuve d'une irrégularité.")
CEILING_CAVEAT = ("Ce que ce graphique ne dit pas : combien a été dépensé. Un plafond n'est pas de l'argent dépensé : "
                  "c'est le maximum qu'un acheteur s'autorise à commander sur la durée d'un accord-cadre, et la somme "
                  "réellement commandée n'est pas publiée. Correction en cours : une partie des contrats classés « plafond » sont des commandes passées sous un accord-cadre "
                  "(voir la note de couverture).")


# ─── Formatting ────────────────────────────────────────────────────────────────

def fr_num(x: float, digits: int = 1) -> str:
    return f"{x:,.{digits}f}".replace(",", NBSP).replace(".", ",")


def fr_pct(x: float | None) -> str:
    return "—" if x is None else f"{fr_num(x)}{NBSP}%"


def fr_int(n: int) -> str:
    return f"{n:,}".replace(",", NBSP)


def fr_eur(x: float) -> str:
    v, unit = (x / 1e9, "Md€") if abs(x) >= 1e9 else (x / 1e6, "M€") if abs(x) >= 1e6 else (x / 1e3, "k€")
    return f"{fr_num(v)}{NBSP}{unit}"


def fr_day(d: str) -> str:
    y, m, j = d.split("-")
    return f"{int(j)}{'er' if j == '01' else ''} {MONTHS[int(m) - 1]} {y}"


MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
          "novembre", "décembre"]


def eur(column: str, where: str | None = None) -> str:
    """SQL: a money sum in whole euros. Summed as DECIMAL, exact whatever order the rows come in (a float sum is
    not: two builds could round a total differently), then rounded."""
    flt = f" FILTER (WHERE {where})" if where else ""
    return f"CAST(round(coalesce(sum(CAST({column} AS DECIMAL(38, 2))){flt}, 0)) AS BIGINT)"


def pct(part: float, whole: float) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def band_phrase(rate: float, bands: list[dict]) -> str:
    for b in bands:
        if (b["from"] is None or rate > b["from"] or (b["from"] == 0 and rate == 0)) and (b["to"] is None or rate <= b["to"]):
            return {"good": "dans la zone verte", "middle": "dans la zone orange", "bad": "dans la zone rouge"}[b["tone"]]
    return ""


# ─── Context ───────────────────────────────────────────────────────────────────

@dataclass
class Ctx:
    con: duckdb.DuckDBPyConnection
    decp: mc.ChartSourceRef
    window_to: str
    window: mc.ChartPeriod
    history: mc.ChartPeriod
    names: dict[str, str]          # SIREN -> name, identity-checked companies only (never a natural person)
    buyers: dict[str, str]         # buyer SIRET -> most frequent published name
    identities: mc.ChartSourceRef | None

    def q(self, sql: str, params: list | None = None) -> list[tuple]:
        return self.con.execute(sql, params or []).fetchall()


def chart_ref(ref) -> mc.ChartSourceRef:
    return mc.ChartSourceRef.model_validate(ref.model_dump(mode="json", exclude_none=True))


def period(frm: str, to: str, what: str = "Contrats notifiés") -> mc.ChartPeriod:
    return mc.ChartPeriod.model_validate({"from": frm, "to": to, "label": f"{what} du {fr_day(frm)} au {fr_day(to)}"})


def prepare(con: duckdb.DuckDBPyConnection) -> None:
    """`chart_contracts`: one row per contract (id, buyer SIRET), every valid date from HISTORY_FROM to the window's end."""
    window_to = con.execute("SELECT max(notified) FROM decp_window").fetchall()[0][0]
    con.execute(
        f"""CREATE OR REPLACE TEMP TABLE chart_contracts AS
            SELECT id, buyer_siret,
                   min(notified) AS notified, year(min(notified)) AS year,
                   min(first_published) AS first_published,
                   max(offers) AS offers,
                   min(procedure) AS procedure,
                   min(CASE WHEN regexp_full_match(left(cpv, 2), '\\d\\d') THEN left(cpv, 2) END) AS division,
                   bool_or(coalesce(reason, '') = 'accord-cadre') AS framework,
                   bool_or(quality = 'ceiling') AS ceiling,
                   bool_and(quality = 'declared') AS declared,
                   max(n_titulaires) AS n_titulaires,
                   sum(CAST(montant AS DECIMAL(38, 2))) FILTER (WHERE quality = 'declared') AS amount,
                   sum(CAST(contract_amount AS DECIMAL(38, 2))) FILTER (WHERE quality = 'ceiling') AS ceiling_amount,
                   min(initial_amount) AS initial_amount,
                   max(modification_id) AS modification_id,
                   min(buyer_dept) AS buyer_dept,
                   min(framework_ref) AS framework_ref
            FROM decp
            WHERE date_valid AND notified BETWEEN DATE '{HISTORY_FROM}-01-01' AND DATE '{window_to}'
            GROUP BY id, buyer_siret"""
    )


def context(con: duckdb.DuckDBPyConnection, mans: dict) -> Ctx:
    prepare(con)
    window_to = str(con.execute("SELECT max(notified) FROM decp_window").fetchall()[0][0])
    names = dict(con.execute("SELECT siren, name FROM identities WHERE found AND NOT person AND name IS NOT NULL").fetchall())
    buyers = dict(con.execute(
        """SELECT buyer_siret, buyer_name FROM (
               SELECT buyer_siret, buyer_name, count(*) AS n FROM decp_window WHERE buyer_name IS NOT NULL GROUP BY 1, 2)
           QUALIFY row_number() OVER (PARTITION BY buyer_siret ORDER BY n DESC, buyer_name) = 1""").fetchall())
    fetched = con.execute("SELECT max(fetchedAt) FROM identities").fetchall()[0][0]
    return Ctx(
        con=con,
        decp=chart_ref(source_ref("decp", mans["decp"][1], label="DECP consolidées", url=DECP_URL)),
        window_to=window_to,
        window=period(WINDOW_FROM, window_to),
        history=period(f"{HISTORY_FROM}-01-01", window_to),
        names=names, buyers=buyers,
        identities=chart_ref(source_ref("recherche-entreprises", None, date=fetched[:10])) if fetched else None,
    )


def col(key: str, label: str, fmt: str) -> mc.ChartColumn:
    return mc.ChartColumn(key=key, label=label, format=fmt)


# The builders below describe a chart in table terms (columns, rows, which columns are drawn); `make` turns that into
# the pod cell spec of contract/charts.ts: the renderer's cellKey, its props, the inline data in that cellKey's shape,
# and the full rows as `table`.
CELL_KEYS = {"bar": "chart-bar", "stacked-bar": "sillage-histogram", "histogram": "sillage-histogram",
             "line": "chart-line", "donut": "chart-pie", "treemap": "sillage-treemap",
             "map-bubbles": "sillage-map-departements", "table": "sillage-table"}


def make(*, type: str, columns: list[mc.ChartColumn], data: list[dict], encoding: dict, bands: list[dict] | None = None,
         markers: list[dict] | None = None, apart: list[str] | None = None, **kw) -> mc.Chart:
    kw.setdefault("entities", [])
    kw.setdefault("related", [])
    by = {c.key: c for c in columns}
    label, values = encoding["label"], encoding["values"]
    cell = CELL_KEYS[type]
    unit = by[values[0]].format if values else next((c.format for c in columns if c.format in ("eur", "percent")), "count")
    props: dict = {"valueLabel": by[values[0]].label, "valueFormat": unit} if values else {}
    if cell in ("chart-bar", "chart-pie"):
        cell_data = [{"label": str(r[label]), "value": r[values[0]]} for r in data]
        if bands:
            props["bands"] = bands
        if cell == "chart-pie":
            props["donut"] = True
            if apart:
                props["apart"] = apart
    elif cell == "chart-line":
        cell_data = [{"x": str(r[label]), "y": r[values[0]]} for r in data]
        props["xLabel"] = by[label].label
    elif cell == "sillage-histogram":
        cell_data = [{"label": str(r[label]), "values": {k: r[k] for k in values}} for r in data]
        props["series"] = [{"key": k, "label": by[k].label} for k in values]
        if markers:
            props["markers"] = [{"bin": m["category"], "label": m["label"]} for m in markers]
    elif cell == "sillage-treemap":
        cell_data = [{"label": str(r[label]), "group": str(r[encoding["group"]]), "value": r[values[0]]} for r in data]
        props["groupLabel"] = by[encoding["group"]].label
    elif cell == "sillage-map-departements":
        cell_data = [{"code": str(r[encoding["geo"]]), "label": str(r[label]), "value": r[values[0]]} for r in data]
    else:
        cell_data = data
        props["columns"] = columns
    return mc.Chart(
        cellKey=cell, props=mc.ChartProps.model_validate(props), data=cell_data,
        capturedAt=max(s.date for s in kw["sources"]), unit=unit,
        table=mc.ChartTable(columns=columns, rows=data), **kw,
    )


def unique_labels(data: list[dict], by: str) -> list[dict]:
    """Two organisations can publish the same name: the category then carries its identifier too."""
    seen: dict[str, int] = {}
    for d in data:
        seen[d["label"]] = seen.get(d["label"], 0) + 1
    for d in data:
        if seen[d["label"]] > 1:
            d["label"] = f"{d['label']} ({d[by]})"
    return data


def year_label(year: int, ctx: Ctx) -> str:
    return f"{year} (jusqu'au {fr_day(ctx.window_to)})" if str(year) == ctx.window_to[:4] else str(year)


def offers_fill(ctx: Ctx) -> float:
    n, known = ctx.q(f"SELECT count(*), count(*) FILTER (WHERE offers >= 1) FROM chart_contracts WHERE year >= {WINDOW_FROM[:4]}")[0]
    return pct(known, n) or 0.0


# ─── Competition ───────────────────────────────────────────────────────────────

SINGLE_BID_POP = f"year >= {WINDOW_FROM[:4]} AND NOT framework AND NOT {NO_PUBLICITY} AND offers >= 1"


def single_bid(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT year, count(*) FILTER (WHERE offers = 1), count(*) FROM chart_contracts
                     WHERE {SINGLE_BID_POP} GROUP BY year ORDER BY year""")
    single, n = sum(r[1] for r in rows), sum(r[2] for r in rows)
    rate = pct(single, n)
    data = [{"label": year_label(y, ctx), "rate": pct(s, k), "single": s, "n": k} for y, s, k in rows]
    data.append({"label": "Ensemble de la période", "rate": rate, "single": single, "n": n})
    return make(
        id="offre-unique", type="bar", signal=True, tags=["concurrence"],
        title="Combien de marchés publics n'ont reçu qu'une seule offre ?",
        reading=(f"Depuis le {fr_day(WINDOW_FROM)}, {fr_pct(rate)} des marchés dont le nombre d'offres est connu "
                 f"({fr_int(single)} sur {fr_int(n)}) n'ont reçu qu'une seule offre, {band_phrase(rate, EU_SINGLE_BID)} "
                 f"du tableau de bord européen."),
        columns=[col("label", "Année", "text"), col("rate", "Part avec une seule offre", "percent"),
                 col("single", "Marchés à offre unique", "count"), col("n", "Marchés comptés", "count")],
        data=data, encoding={"label": "label", "values": ["rate"]}, bands=EU_SINGLE_BID,
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Une seule offre peut s'expliquer : marché très spécialisé, secteur où peu d'entreprises existent, "
                "petit montant qui attire peu de candidats.",
                "Définition du tableau de bord du marché unique de la Commission européenne : accords-cadres et "
                "marchés sans publicité exclus. Ce tableau mesure les marchés au-dessus des seuils européens ; ses "
                "repères sont appliqués ici à tous les marchés publiés, à titre de comparaison.",
                DECP_40K],
        coverage=(f"Marchés notifiés depuis le {fr_day(WINDOW_FROM)} : le nombre d'offres est renseigné (une offre "
                  f"ou plus) pour {fr_pct(offers_fill(ctx))} d'entre eux ; les autres sont exclus du taux. Avant 2024, "
                  f"ce champ est trop peu rempli pour être comparé."),
        n=n, nLabel="marchés", period=ctx.window,
        related=["offre-unique-secteurs", "offres-recues", "offres-non-renseignees"],
    )


def single_bid_sectors(ctx: Ctx) -> mc.Chart:
    rows = [r for r in ctx.q(f"""
        SELECT division, count(*) FILTER (WHERE offers = 1) AS s, count(*) AS n FROM chart_contracts
        WHERE {SINGLE_BID_POP} AND division IS NOT NULL GROUP BY division HAVING count(*) >= {SECTOR_MIN}""")
        if r[0] in CPV_DIVISIONS]
    rows.sort(key=lambda r: (-(pct(r[1], r[2]) or 0), r[0]))
    data = [{"label": CPV_DIVISIONS[d], "code": d, "rate": pct(s, n), "single": s, "n": n} for d, s, n in rows]
    hi, lo = data[0], data[-1]
    return make(
        id="offre-unique-secteurs", type="bar", signal=True, tags=["concurrence", "commande-publique"],
        title="Dans quels domaines d'achat l'offre unique est-elle la plus fréquente ?",
        reading=(f"Parmi les {len(data)} domaines d'achat comptant au moins {fr_int(SECTOR_MIN)} marchés, la part "
                 f"de marchés à offre unique va de {fr_pct(lo['rate'])} ({lo['label']}) à {fr_pct(hi['rate'])} "
                 f"({hi['label']})."),
        columns=[col("label", "Domaine d'achat (CPV)", "text"), col("code", "Division CPV", "code"),
                 col("rate", "Part avec une seule offre", "percent"), col("single", "Marchés à offre unique", "count"),
                 col("n", "Marchés comptés", "count")],
        data=data, encoding={"label": "label", "values": ["rate"]}, bands=EU_SINGLE_BID,
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Le domaine est la division du code CPV principal déclaré par l'acheteur : un marché mal codé "
                "compte dans un autre domaine.",
                f"Domaines de moins de {fr_int(SECTOR_MIN)} marchés comptés non affichés (taux trop instables).",
                DECP_40K],
        coverage=(f"Même population que le taux national (hors accords-cadres et marchés sans publicité, nombre "
                  f"d'offres connu), marchés notifiés depuis le {fr_day(WINDOW_FROM)}."),
        n=sum(r[2] for r in rows), nLabel="marchés", period=ctx.window, related=["offre-unique", "sans-publicite-secteurs"],
    )


OFFER_BUCKETS = [("one", "1 offre", "offers = 1"), ("two", "2 offres", "offers = 2"),
                 ("three", "3 à 4 offres", "offers BETWEEN 3 AND 4"), ("five", "5 offres ou plus", "offers >= 5"),
                 ("missing", "Non renseigné", "offers IS NULL OR offers < 1")]


def offers_received(ctx: Ctx) -> mc.Chart:
    sel = ", ".join(f"count(*) FILTER (WHERE {cond})" for _, _, cond in OFFER_BUCKETS)
    rows = ctx.q(f"""SELECT year, {sel}, count(*) FROM chart_contracts
                     WHERE year >= {WINDOW_FROM[:4]} AND NOT framework AND NOT {NO_PUBLICITY}
                     GROUP BY year ORDER BY year""")
    data = []
    for r in rows:
        row = {"label": year_label(r[0], ctx)}
        row.update({k: pct(v, r[-1]) for (k, _, _), v in zip(OFFER_BUCKETS, r[1:-1])})
        row["n"] = r[-1]
        data.append(row)
    last = data[-1]
    n = sum(r[-1] for r in rows)
    return make(
        id="offres-recues", type="stacked-bar", signal=True, tags=["concurrence"],
        title="Combien d'offres les marchés publics reçoivent-ils ?",
        reading=(f"En {last['label']}, {fr_pct(last['one'])} des marchés ont reçu une seule offre, "
                 f"{fr_pct(last['two'])} deux offres et {fr_pct(last['five'])} cinq offres ou plus ; "
                 f"le nombre d'offres n'est pas renseigné pour {fr_pct(last['missing'])}."),
        columns=[col("label", "Année", "text")] + [col(k, lb, "percent") for k, lb, _ in OFFER_BUCKETS]
        + [col("n", "Marchés comptés", "count")],
        data=data, encoding={"label": "label", "values": [k for k, _, _ in OFFER_BUCKETS]},
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Part de chaque tranche dans les marchés de l'année (hors accords-cadres et marchés sans publicité) ; "
                "chaque barre fait 100 %.",
                DECP_40K],
        coverage=f"Marchés notifiés depuis le {fr_day(WINDOW_FROM)}, hors accords-cadres et marchés sans publicité.",
        n=n, nLabel="marchés", period=ctx.window, related=["offre-unique", "offres-non-renseignees"],
    )


def offers_missing(ctx: Ctx) -> mc.Chart:
    rows = ctx.q("""SELECT year, count(*) FILTER (WHERE offers IS NULL), count(*) FILTER (WHERE offers = 0), count(*)
                    FROM chart_contracts GROUP BY year ORDER BY year""")
    data = [{"label": year_label(y, ctx), "missing": pct(m, k), "zero": pct(z, k), "n": k} for y, m, z, k in rows]
    first, w0 = data[0], next(d for d in data if d["label"].startswith(WINDOW_FROM[:4]))
    last = data[-1]
    return make(
        id="offres-non-renseignees", type="line", signal=True, tags=["transparence", "concurrence"],
        title="Le nombre d'offres reçues est-il publié ?",
        reading=(f"Le nombre d'offres manque pour {fr_pct(first['missing'])} des marchés notifiés en "
                 f"{first['label']}, {fr_pct(w0['missing'])} en {w0['label']} et {fr_pct(last['missing'])} en "
                 f"{last['label']}."),
        columns=[col("label", "Année", "text"), col("missing", "Nombre d'offres non renseigné", "percent"),
                 col("zero", "Nombre d'offres égal à zéro", "percent"), col("n", "Marchés", "count")],
        data=data, encoding={"label": "label", "values": ["missing"]},
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : un champ vide est une donnée non publiée, pas une procédure "
                "irrégulière.",
                "Un marché attribué a reçu au moins une offre : « zéro » est une valeur de saisie, comptée à part.",
                "C'est pourquoi les graphiques sur la concurrence commencent en 2024.",
                DECP_40K],
        coverage=f"Tous les marchés notifiés depuis le 1er janvier {HISTORY_FROM}, un par marché et par acheteur.",
        n=sum(r[3] for r in rows), nLabel="marchés", period=ctx.history, related=["offres-recues", "offre-unique"],
    )


def no_publicity(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT year, count(*) FILTER (WHERE {NO_PUBLICITY}), count(*),
                            {eur('amount', NO_PUBLICITY)},
                            {eur('amount')}
                     FROM chart_contracts WHERE year >= {WINDOW_FROM[:4]} AND procedure IS NOT NULL
                     GROUP BY year ORDER BY year""")
    k, n, a, t = (sum(r[i] for r in rows) for i in (1, 2, 3, 4))
    data = [{"label": year_label(y, ctx), "share": pct(x, m), "shareAmount": pct(xa, ta), "count": x, "n": m}
            for y, x, m, xa, ta in rows]
    data.append({"label": "Ensemble de la période", "share": pct(k, n), "shareAmount": pct(a, t), "count": k, "n": n})
    missing = ctx.q(f"SELECT count(*) FROM chart_contracts WHERE year >= {WINDOW_FROM[:4]} AND procedure IS NULL")[0][0]
    return make(
        id="sans-publicite", type="bar", signal=True, tags=["concurrence"],
        title="Combien de marchés sont passés sans publicité ni mise en concurrence ?",
        reading=(f"Depuis le {fr_day(WINDOW_FROM)}, {fr_pct(pct(k, n))} des marchés ({fr_int(k)} sur {fr_int(n)}) "
                 f"ont été passés sans publicité ni mise en concurrence préalable ; ils représentent "
                 f"{fr_pct(pct(a, t))} du montant déclaré."),
        columns=[col("label", "Année", "text"), col("share", "Part des marchés", "percent"),
                 col("shareAmount", "Part du montant déclaré", "percent"),
                 col("count", "Marchés sans publicité", "count"), col("n", "Marchés comptés", "count")],
        data=data, encoding={"label": "label", "values": ["share"]}, bands=EU_NO_CALLS,
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Beaucoup de ces marchés sont permis par le code de la commande publique (urgence, exclusivité "
                "technique ou artistique, absence de concurrence possible, petits montants) ; le motif n'est pas "
                "publié dans les données.",
                "Repères du tableau de bord européen (indicateur « pas d'appel à la concurrence »), appliqués ici à "
                "tous les marchés publiés, à titre de comparaison.",
                "La part du montant ne compte que les montants déclarés (plafonds et valeurs aberrantes exclus).",
                DECP_40K],
        coverage=(f"Marchés notifiés depuis le {fr_day(WINDOW_FROM)} dont la procédure est renseignée ; "
                  f"{fr_int(missing)} marchés sans procédure exclus."),
        n=n, nLabel="marchés", period=ctx.window, related=["sans-publicite-secteurs", "offre-unique"],
    )


def no_publicity_sectors(ctx: Ctx) -> mc.Chart:
    rows = [r for r in ctx.q(f"""
        SELECT division, count(*) FILTER (WHERE {NO_PUBLICITY}), count(*) FROM chart_contracts
        WHERE year >= {WINDOW_FROM[:4]} AND procedure IS NOT NULL AND division IS NOT NULL
        GROUP BY division HAVING count(*) >= {SECTOR_MIN}""") if r[0] in CPV_DIVISIONS]
    rows.sort(key=lambda r: (-(pct(r[1], r[2]) or 0), r[0]))
    data = [{"label": CPV_DIVISIONS[d], "code": d, "share": pct(x, n), "count": x, "n": n} for d, x, n in rows]
    hi = data[:3]
    return make(
        id="sans-publicite-secteurs", type="bar", signal=True, tags=["concurrence", "commande-publique"],
        title="Dans quels domaines d'achat passe-t-on le plus de marchés sans publicité ?",
        reading=("Les domaines où la part de marchés sans publicité ni mise en concurrence est la plus élevée sont : "
                 + ", ".join(f"{d['label']} ({fr_pct(d['share'])})" for d in hi) + "."),
        columns=[col("label", "Domaine d'achat (CPV)", "text"), col("code", "Division CPV", "code"),
                 col("share", "Part des marchés sans publicité", "percent"),
                 col("count", "Marchés sans publicité", "count"), col("n", "Marchés comptés", "count")],
        data=data, encoding={"label": "label", "values": ["share"]}, bands=EU_NO_CALLS,
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Certains domaines s'y prêtent par nature (droits exclusifs, services juridiques, œuvres) : comparer "
                "un domaine à lui-même dans le temps a plus de sens que comparer deux domaines.",
                f"Domaines de moins de {fr_int(SECTOR_MIN)} marchés non affichés.", DECP_40K],
        coverage=f"Marchés notifiés depuis le {fr_day(WINDOW_FROM)} dont la procédure est renseignée.",
        n=sum(r[2] for r in rows), nLabel="marchés", period=ctx.window, related=["sans-publicite", "offre-unique-secteurs"],
    )


# ─── Thresholds, amendments, buyers, publication ───────────────────────────────

BUNCH_FROM, BUNCH_TO, BUNCH_NEIGHBOURS = 80, 100, 3  # k€ bins shown; neighbours each side for the excess


def bunching(ctx: Ctx) -> mc.Chart:
    lo, hi = BUNCH_FROM - BUNCH_NEIGHBOURS, BUNCH_TO + BUNCH_NEIGHBOURS
    amount = "coalesce(initial_amount, amount)"
    rows = ctx.q(f"""SELECT CAST(floor({amount} / 1000) AS INTEGER) AS k,
                            count(*) FILTER (WHERE {amount} % 1000 = 0), count(*)
                     FROM chart_contracts
                     WHERE year >= {WINDOW_FROM[:4]} AND declared AND n_titulaires = 1
                       AND {amount} >= {lo * 1000} AND {amount} < {hi * 1000}
                     GROUP BY k ORDER BY k""")
    by_k = {k: (r, t) for k, r, t in rows}

    def excess(k: int) -> float | None:
        nb = [by_k.get(j, (0, 0))[1] for j in range(k - BUNCH_NEIGHBOURS, k + BUNCH_NEIGHBOURS + 1) if j != k]
        mean = sum(nb) / len(nb)
        return round(100 * (by_k.get(k, (0, 0))[1] / mean - 1), 1) if mean else None

    data = []
    for k in range(BUNCH_FROM, BUNCH_TO):
        r, t = by_k.get(k, (0, 0))
        data.append({"label": f"{k} à {k + 1} k€", "from": k * 1000, "round": r, "other": t - r, "total": t,
                     "excess": excess(k)})
    e89, e99 = excess(89), excess(99)
    n = sum(d["total"] for d in data)
    return make(
        id="montants-sous-seuils", type="histogram", signal=True, tags=["seuils", "concurrence"],
        title="Des montants de marchés concentrés juste sous 90 000 € et 100 000 € ?",
        reading=(f"Les marchés dont le montant initial se situe entre 89 000 et 90 000 € sont {fr_pct(e89)} plus "
                 f"nombreux que dans les tranches voisines, et ceux entre 99 000 et 100 000 € {fr_pct(e99)} plus "
                 f"nombreux."),
        columns=[col("label", "Tranche de montant initial", "text"), col("from", "À partir de (€)", "eur"),
                 col("round", "Montant rond (multiple de 1 000 €)", "count"), col("other", "Autre montant", "count"),
                 col("total", "Marchés", "count"), col("excess", "Écart aux 6 tranches voisines", "percent")],
        data=data, encoding={"label": "label", "values": ["other", "round"]},
        markers=[{"category": "90 à 91 k€", "label": "90 000 € HT"}],
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : qu'un marché donné a été découpé ou ajusté. C'est un motif "
                "statistique sur des milliers de marchés, un signal à examiner.",
                "Ce graphique ne dit pas quelle règle de procédure s'applique à 90 000 € ou 100 000 € HT : il compte "
                "des montants. Un acheteur qui estime son besoin juste en dessous d'un montant rond agit souvent dans "
                "les règles.",
                "Les montants ronds (90 000 €, 99 000 €…) sont comptés à part : un devis arrondi n'est pas un "
                "ajustement.",
                "Écart = nombre de marchés de la tranche comparé à la moyenne des 3 tranches de 1 000 € de chaque côté.",
                DECP_40K],
        coverage=(f"Marchés à un seul titulaire au montant déclaré, notifiés depuis le {fr_day(WINDOW_FROM)}, "
                  f"montant initial (avant avenant) entre {BUNCH_FROM} 000 et {BUNCH_TO} 000 € HT."),
        n=n, nLabel="marchés", period=ctx.window, related=["sans-publicite", "hausse-apres-signature"],
    )


GROWTH_BUCKETS = [("Baisse", "r < 1"), ("Inchangé", "r = 1"), ("Hausse jusqu'à 10 %", "r > 1 AND r <= 1.1"),
                  ("10 à 25 %", "r > 1.1 AND r <= 1.25"), ("25 à 50 %", "r > 1.25 AND r <= 1.5"),
                  ("50 à 100 %", "r > 1.5 AND r <= 2"), ("Plus de 100 %", "r > 2")]


def growth(ctx: Ctx) -> mc.Chart:
    sel = ", ".join(f"count(*) FILTER (WHERE {c})" for _, c in GROWTH_BUCKETS)
    pop = (f"year >= {WINDOW_FROM[:4]} AND declared AND n_titulaires = 1 AND modification_id > 0 "
           f"AND initial_amount > 0 AND amount > 0")
    counts = ctx.q(f"SELECT {sel}, count(*) FROM (SELECT amount / initial_amount AS r FROM chart_contracts WHERE {pop})")[0]
    n = counts[-1]
    up = ctx.q(f"SELECT median(amount / initial_amount - 1) FROM chart_contracts WHERE {pop} AND amount > initial_amount")[0][0]
    data = [{"label": lb, "count": c, "share": pct(c, n)} for (lb, _), c in zip(GROWTH_BUCKETS, counts[:-1])]
    over50 = sum(d["count"] for d in data[-2:])
    return make(
        id="hausse-apres-signature", type="histogram", signal=True, tags=["avenants"],
        title="De combien le montant des marchés modifiés après signature augmente-t-il ?",
        reading=(f"Sur {fr_int(n)} marchés modifiés après signature, {fr_pct(pct(over50, n))} ont vu leur montant "
                 f"augmenter de plus de 50 % ; quand le montant augmente, la hausse médiane est de "
                 f"{fr_pct(round(100 * up, 1) if up is not None else None)}."),
        columns=[col("label", "Évolution du montant", "text"), col("count", "Marchés", "count"),
                 col("share", "Part des marchés modifiés", "percent")],
        data=data, encoding={"label": "label", "values": ["count"]},
        markers=[{"category": "50 à 100 %", "label": "+50 %"}],
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Une hausse peut venir d'une révision de prix prévue au contrat (indices officiels), de travaux "
                "supplémentaires ou d'une prolongation : les données ne disent pas laquelle.",
                "Montant initial = montant publié à la notification ; montant actuel = celui de la dernière "
                "modification publiée. Les chaînes de modifications ne sont pas encore nettoyées : une erreur de "
                "saisie dans une modification fausse l'écart.",
                DECP_40K],
        coverage=(f"Marchés à un seul titulaire notifiés depuis le {fr_day(WINDOW_FROM)}, avec au moins une "
                  f"modification publiée et un montant initial et actuel déclarés."),
        n=n, nLabel="marchés modifiés", period=ctx.window, related=["montants-sous-seuils"],
    )


CONC_SQL = f"""
    WITH w AS (SELECT * FROM decp_window WHERE quality = 'declared' AND montant > 0),
    buyer AS (SELECT buyer_siret, count(DISTINCT id) AS n, {eur('montant')} AS total FROM w GROUP BY 1
              HAVING count(DISTINCT id) >= {CONCENTRATION_MIN_CONTRACTS}),
    pair AS (SELECT buyer_siret, siren, {eur('montant')} AS t FROM w WHERE siren IS NOT NULL GROUP BY 1, 2),
    top AS (SELECT buyer_siret, siren, t FROM pair
            QUALIFY row_number() OVER (PARTITION BY buyer_siret ORDER BY t DESC, siren) = 1)
    SELECT b.buyer_siret, b.n, b.total, t.siren, t.t, t.t / b.total AS share
    FROM buyer b JOIN top t USING (buyer_siret) WHERE b.total > 0
"""


def concentration(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(CONC_SQL)
    shares = [r[5] for r in rows]
    med = 100 * statistics.median(shares)
    over = sum(1 for s in shares if s >= 0.5)
    data = []
    for i in range(10):
        lo, hi = i / 10, (i + 1) / 10
        c = sum(1 for s in shares if lo <= s < hi or (i == 9 and s == 1))
        data.append({"label": f"{i * 10} à {(i + 1) * 10} %", "count": c, "share": pct(c, len(shares))})
    return make(
        id="concentration-acheteurs", type="histogram", signal=True, tags=["acheteurs", "concurrence"],
        title="Quelle part de ses achats un acheteur public confie-t-il à son premier fournisseur ?",
        reading=(f"Pour la moitié des {fr_int(len(shares))} acheteurs ayant notifié au moins "
                 f"{CONCENTRATION_MIN_CONTRACTS} marchés, le premier fournisseur reçoit au moins {fr_pct(round(med, 1))} "
                 f"du montant déclaré ; il en reçoit au moins la moitié chez {fr_int(over)} acheteurs."),
        columns=[col("label", "Part du premier fournisseur", "text"), col("count", "Acheteurs", "count"),
                 col("share", "Part des acheteurs", "percent")],
        data=data, encoding={"label": "label", "values": ["count"]},
        markers=[{"category": "50 à 60 %", "label": "La moitié des achats"}],
        sources=[ctx.decp],
        limits=[NOT_A_FINDING,
                "Une forte part peut venir d'un seul gros marché (une construction, un contrat d'énergie) ou d'un "
                "fournisseur unique sur son marché.",
                "Part calculée sur les montants déclarés (plafonds et valeurs aberrantes exclus) ; le fournisseur est "
                "identifié par son SIREN.",
                DECP_40K],
        coverage=(f"Acheteurs (SIRET) ayant notifié au moins {CONCENTRATION_MIN_CONTRACTS} marchés au montant déclaré "
                  f"depuis le {fr_day(WINDOW_FROM)}."),
        n=len(shares), nLabel="acheteurs", period=ctx.window, related=["concentration-liste"],
    )


def concentration_list(ctx: Ctx) -> mc.Chart:
    rows = [r for r in ctx.q(CONC_SQL + " ORDER BY b.total DESC, b.buyer_siret") if r[5] >= 0.5][:CONCENTRATION_LIST]
    data, entities = [], []
    for b, n, total, siren, t, share in rows:
        supplier = ctx.names.get(siren)
        data.append({"label": ctx.buyers.get(b, b), "siret": b, "contracts": n, "total": int(total),
                     "share": round(100 * share, 1), "supplier": supplier or "Entreprise non vérifiée"})
        entities.append(mc.ChartEntity(kind="buyer", id=b, name=ctx.buyers.get(b, b)))
        if supplier:
            entities.append(mc.ChartEntity(kind="company", id=siren, name=supplier))
    entities = list({(e.kind, e.id): e for e in entities}.values())
    total_over = sum(1 for r in ctx.q(CONC_SQL) if r[5] >= 0.5)
    return make(
        id="concentration-liste", type="table", signal=True, tags=["acheteurs"],
        title="Quels grands acheteurs confient plus de la moitié de leurs achats à un même fournisseur ?",
        reading=(f"{fr_int(total_over)} acheteurs ayant notifié au moins {CONCENTRATION_MIN_CONTRACTS} marchés confient "
                 f"au moins la moitié de leur montant déclaré à un même fournisseur ; voici les "
                 f"{len(data)} plus gros par montant."),
        columns=[col("label", "Acheteur", "text"), col("siret", "SIRET", "code"), col("contracts", "Marchés", "count"),
                 col("total", "Montant déclaré", "eur"), col("share", "Part du premier fournisseur", "percent"),
                 col("supplier", "Premier fournisseur", "text")],
        data=data, encoding={"label": "label", "values": []},
        sources=[ctx.decp] + ([ctx.identities] if ctx.identities else []),
        limits=[NOT_A_FINDING,
                "Un acheteur peut dépendre d'un fournisseur pour de bonnes raisons (réseau d'énergie, concession, "
                "unique constructeur d'un équipement).",
                "Le fournisseur n'est nommé que si son identité a été vérifiée dans l'Annuaire des entreprises "
                "(jamais une personne physique) ; sinon « Entreprise non vérifiée ».",
                DECP_40K],
        coverage=(f"Les {len(data)} plus gros acheteurs (montant déclaré) parmi ceux qui confient au moins 50 % à un "
                  f"même fournisseur, marchés notifiés depuis le {fr_day(WINDOW_FROM)}."),
        n=total_over, nLabel="acheteurs", entities=entities, period=ctx.window, related=["concentration-acheteurs"],
    )


DELAY_BUCKETS = [("0 à 7 jours", 0, 7), ("8 à 15 jours", 8, 15), ("16 à 30 jours", 16, 30), ("31 à 60 jours", 31, 60),
                 ("61 à 90 jours", 61, 90), ("91 à 180 jours", 91, 180), ("181 à 365 jours", 181, 365),
                 ("Plus d'un an", 366, None)]
DELAY = "date_diff('day', notified, first_published)"


def publication_delay(ctx: Ctx) -> mc.Chart:
    sel = ", ".join(f"count(*) FILTER (WHERE d >= {a}{f' AND d <= {b}' if b is not None else ''})" for _, a, b in DELAY_BUCKETS)
    r = ctx.q(f"""SELECT {sel}, count(*), median(d), count(*) FILTER (WHERE d > 60)
                  FROM (SELECT {DELAY} AS d FROM chart_contracts
                        WHERE year >= {WINDOW_FROM[:4]} AND first_published >= notified)""")[0]
    k = len(DELAY_BUCKETS)
    n, med, over60 = r[k], r[k + 1], r[k + 2]
    data = [{"label": lb, "count": c, "share": pct(c, n)} for (lb, _, _), c in zip(DELAY_BUCKETS, r[:k])]
    before, missing = ctx.q(f"""SELECT count(*) FILTER (WHERE first_published < notified),
                                       count(*) FILTER (WHERE first_published IS NULL)
                                FROM chart_contracts WHERE year >= {WINDOW_FROM[:4]}""")[0]
    return make(
        id="delai-publication", type="histogram", signal=True, tags=["transparence"],
        title="Combien de temps après sa signature un marché est-il publié ?",
        reading=(f"La moitié des marchés notifiés depuis le {fr_day(WINDOW_FROM)} sont publiés en open data moins de "
                 f"{fr_int(int(med))} jours après leur notification ; {fr_pct(pct(over60, n))} le sont plus de 60 jours "
                 f"après."),
        columns=[col("label", "Délai de publication", "text"), col("count", "Marchés", "count"),
                 col("share", "Part des marchés", "percent")],
        data=data, encoding={"label": "label", "values": ["count"]},
        markers=[{"category": "61 à 90 jours", "label": "60 jours"}],
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : qu'un marché publié tard a été caché. Le délai mesure la mise en "
                "ligne des données, pas la publicité de la procédure, qui a lieu avant l'attribution.",
                "Délai = date de première publication des données du marché moins date de sa première notification.",
                f"{fr_int(before)} marchés publiés avant leur date de notification (erreur de saisie probable) et "
                f"{fr_int(missing)} sans date de publication sont exclus.",
                "Les marchés récents publiés en retard n'apparaissent pas encore : le délai des derniers mois est "
                "sous-estimé.",
                DECP_40K],
        coverage=f"Marchés notifiés depuis le {fr_day(WINDOW_FROM)} avec une date de publication cohérente.",
        n=n, nLabel="marchés", period=ctx.window, related=["delai-publication-annees"],
    )


def publication_delay_years(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT year, median(d), count(*) FILTER (WHERE d > 60), count(*)
                     FROM (SELECT year, {DELAY} AS d FROM chart_contracts WHERE first_published >= notified)
                     GROUP BY year ORDER BY year""")
    data = [{"label": year_label(y, ctx), "over60": pct(o, k), "median": int(m), "n": k} for y, m, o, k in rows]
    full = [d for d in data if "jusqu" not in d["label"]]
    first, last = full[0], full[-1]
    return make(
        id="delai-publication-annees", type="line", signal=True, tags=["transparence"],
        title="Les marchés publics sont-ils publiés plus vite qu'avant ?",
        reading=(f"La part des marchés publiés plus de 60 jours après leur notification passe de "
                 f"{fr_pct(first['over60'])} en {first['label']} à {fr_pct(last['over60'])} en {last['label']}."),
        columns=[col("label", "Année de notification", "text"), col("over60", "Publiés après plus de 60 jours", "percent"),
                 col("median", "Délai médian", "days"), col("n", "Marchés", "count")],
        data=data, encoding={"label": "label", "values": ["over60"]},
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : qu'un marché publié tard a été caché ; le délai mesure la mise en "
                "ligne des données.",
                "L'année en cours est incomplète et sous-estimée : les marchés qui seront publiés en retard n'y sont "
                "pas encore.",
                DECP_40K],
        coverage=(f"Marchés notifiés depuis le 1er janvier {HISTORY_FROM} avec une date de publication postérieure "
                  f"ou égale à la notification."),
        n=sum(r[3] for r in rows), nLabel="marchés", period=ctx.history, related=["delai-publication"],
    )


# ─── Framework ceilings ────────────────────────────────────────────────────────

def ceiling_note(ctx: Ctx) -> tuple[str, int, float]:
    n, amount = ctx.q(f"""SELECT count(*), {eur('ceiling_amount')} FROM chart_contracts
                          WHERE year >= {WINDOW_FROM[:4]} AND framework AND framework_ref IS NOT NULL
                            AND framework_ref <> id""")[0]
    tot_n, tot = ctx.q(f"""SELECT count(*), {eur('ceiling_amount')} FROM chart_contracts
                           WHERE year >= {WINDOW_FROM[:4]} AND ceiling""")[0]
    return (f"{fr_int(tot_n)} contrats notifiés depuis le {fr_day(WINDOW_FROM)} portent un plafond "
            f"({fr_eur(tot)} au total, jamais additionnés aux montants déclarés). Parmi eux, {fr_int(n)} renvoient à "
            f"un autre accord-cadre ({fr_eur(amount)}) : ce sont probablement des commandes, à reclasser après "
            f"vérification d'un échantillon."), tot_n, tot


def ceilings_buyers(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT buyer_siret, {eur('ceiling_amount')} AS t, count(*) FROM chart_contracts
                     WHERE year >= {WINDOW_FROM[:4]} AND ceiling AND ceiling_amount > 0
                     GROUP BY 1 ORDER BY t DESC, buyer_siret LIMIT {TOP}""")
    note, tot_n, tot = ceiling_note(ctx)
    data = unique_labels([{"label": ctx.buyers.get(b, b), "siret": b, "ceiling": int(t), "contracts": k}
                          for b, t, k in rows], "siret")
    top = data[0]
    return make(
        id="plafonds-acheteurs", type="bar", signal=False, tags=["accords-cadres", "acheteurs"],
        title="Quels acheteurs publics s'autorisent les plus gros plafonds d'achat ?",
        reading=(f"{top['label']} fixe les plafonds les plus élevés : {fr_eur(top['ceiling'])} de capacité d'achat "
                 f"autorisée sur {fr_int(top['contracts'])} contrats depuis le {fr_day(WINDOW_FROM)}."),
        columns=[col("label", "Acheteur", "text"), col("siret", "SIRET", "code"),
                 col("ceiling", "Capacité d'achat autorisée (plafonds)", "eur"), col("contracts", "Contrats", "count")],
        data=data, encoding={"label": "label", "values": ["ceiling"]},
        sources=[ctx.decp],
        limits=[CEILING_CAVEAT,
                "Une centrale d'achat (UGAP, RESAH…) fixe des plafonds pour le compte de nombreux acheteurs : son "
                "plafond couvre leurs commandes à tous.",
                DECP_40K],
        coverage=note, n=tot_n, nLabel="contrats à plafond",
        entities=[mc.ChartEntity(kind="buyer", id=d["siret"], name=d["label"]) for d in data],
        period=ctx.window, related=["plafonds-titulaires", "plafonds-plus-gros"],
    )


def ceilings_holders(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT siren, {eur('contract_amount')} AS t, count(DISTINCT (id, buyer_siret))
                     FROM decp_window WHERE quality = 'ceiling' AND contract_amount > 0 AND siren IS NOT NULL
                       AND siren IN (SELECT unnest(?))
                     GROUP BY 1 ORDER BY t DESC, siren LIMIT {TOP}""", [sorted(ctx.names)])
    note, tot_n, _ = ceiling_note(ctx)
    data = unique_labels([{"label": ctx.names[s], "siren": s, "ceiling": int(t), "contracts": k}
                          for s, t, k in rows], "siren")
    top = data[0]
    return make(
        id="plafonds-titulaires", type="bar", signal=False, tags=["accords-cadres"],
        title="Quelles entreprises détiennent les plus gros plafonds d'accords-cadres ?",
        reading=(f"{top['label']} est titulaire des plafonds les plus élevés : {fr_eur(top['ceiling'])} de capacité "
                 f"d'achat autorisée sur {fr_int(top['contracts'])} contrats depuis le {fr_day(WINDOW_FROM)}."),
        columns=[col("label", "Entreprise", "text"), col("siren", "SIREN", "code"),
                 col("ceiling", "Plafonds détenus", "eur"), col("contracts", "Contrats", "count")],
        data=data, encoding={"label": "label", "values": ["ceiling"]},
        sources=[ctx.decp] + ([ctx.identities] if ctx.identities else []),
        limits=[CEILING_CAVEAT,
                "Un marché à plusieurs titulaires publie un plafond partagé : quand les titulaires déclarent le même "
                "montant, il est divisé entre eux ; sinon chacun garde le sien.",
                "Seules les entreprises dont l'identité a été vérifiée dans l'Annuaire des entreprises sont "
                "nommées (jamais une personne physique).",
                DECP_40K],
        coverage=note, n=tot_n, nLabel="contrats à plafond",
        entities=[mc.ChartEntity(kind="company", id=d["siren"], name=d["label"]) for d in data],
        period=ctx.window, related=["plafonds-acheteurs", "plafonds-plus-gros"],
    )


def ceilings_largest(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""WITH top AS (SELECT id, buyer_siret, round(ceiling_amount) AS t, notified, n_titulaires
                                  FROM chart_contracts WHERE year >= {WINDOW_FROM[:4]} AND ceiling AND ceiling_amount > 0
                                  ORDER BY t DESC, buyer_siret, id LIMIT 20),
                     obj AS (SELECT id, buyer_siret, min(objet) AS objet FROM decp_window
                             WHERE (id, buyer_siret) IN (SELECT (id, buyer_siret) FROM top) GROUP BY 1, 2)
                     SELECT top.id, top.buyer_siret, t, notified, n_titulaires, objet
                     FROM top LEFT JOIN obj USING (id, buyer_siret) ORDER BY t DESC, top.buyer_siret, top.id""")
    note, tot_n, _ = ceiling_note(ctx)
    data = [{"label": (objet or "Objet non publié").strip()[:160], "buyer": ctx.buyers.get(b, b), "siret": b,
             "ceiling": int(t), "titulaires": k, "notified": str(d), "id": i}
            for i, b, t, d, k, objet in rows]
    top = data[0]
    return make(
        id="plafonds-plus-gros", type="table", signal=False, tags=["accords-cadres"],
        title="Quels sont les plus gros plafonds d'accords-cadres notifiés ?",
        reading=(f"Le plus gros plafond notifié depuis le {fr_day(WINDOW_FROM)} atteint {fr_eur(top['ceiling'])} "
                 f"({top['buyer']}) ; les 20 plus gros totalisent {fr_eur(sum(d['ceiling'] for d in data))} de "
                 f"capacité d'achat autorisée."),
        columns=[col("label", "Objet", "text"), col("buyer", "Acheteur", "text"), col("siret", "SIRET", "code"),
                 col("ceiling", "Plafond", "eur"),
                 col("titulaires", "Titulaires", "count"), col("notified", "Notifié le", "code"),
                 col("id", "Identifiant du marché", "code")],
        data=data, encoding={"label": "label", "values": []},
        sources=[ctx.decp],
        limits=[CEILING_CAVEAT,
                "L'objet est publié par l'acheteur, tel quel (tronqué à 160 caractères).",
                DECP_40K],
        coverage=note, n=tot_n, nLabel="contrats à plafond",
        entities=list({d["siret"]: mc.ChartEntity(kind="buyer", id=d["siret"], name=d["buyer"])
                       for d in data}.values()),
        period=ctx.window, related=["plafonds-acheteurs", "plafonds-titulaires"],
    )


# ─── Where the money goes ──────────────────────────────────────────────────────

def _cofog_ref(spending: ps.PublicSpending) -> mc.ChartSourceRef:
    return chart_ref(spending.source)


def _cofog_period(spending: ps.PublicSpending, years: tuple[int, int] | None = None) -> mc.ChartPeriod:
    a, b = years or (spending.latest, spending.latest)
    label = f"Année {a}" if a == b else f"Années {a} à {b}"
    return mc.ChartPeriod.model_validate({"from": f"{a}-01-01", "to": f"{b}-12-31", "label": label})


COFOG_LIMITS = [
    "Ce que ce graphique ne dit pas : qui reçoit l'argent. Il montre à quoi servent les dépenses, pas leurs "
    "bénéficiaires.",
    "Toutes les administrations publiques (État, collectivités locales, sécurité sociale), consolidées : un "
    "transfert entre administrations compte une fois.",
    "Les intérêts de la dette sont une ligne à part, sortie des services généraux ; le remboursement du capital "
    "emprunté n'est pas une dépense.",
]


def cofog_donut(spending: ps.PublicSpending) -> mc.Chart:
    y = spending.series[-1]
    labels = {c.code: c.label for c in spending.categories.functions}
    data = [{"label": labels[f.code], "code": f.code, "amount": f.amount, "per1000": f.per1000} for f in y.functions]
    first, debt = data[0], next(d for d in data if d["code"] == "GF0107")
    return make(
        id="depense-publique-fonctions", type="donut", signal=False, tags=["depense-publique", "dette"],
        title=f"À quoi servent 1 000 € de dépense publique en {y.year} ?",
        reading=(f"En {y.year}, sur 1 000 € de dépense publique, {fr_int(first['per1000'])} € vont au poste "
                 f"« {first['label']} » et {fr_int(debt['per1000'])} € aux intérêts de la dette ; le total "
                 f"atteint {fr_eur(y.total)}."),
        columns=[col("label", "Fonction", "text"), col("code", "Code COFOG", "code"), col("amount", "Montant", "eur"),
                 col("per1000", "Pour 1 000 €", "count")],
        data=data, encoding={"label": "label", "values": ["amount"]}, apart=[debt["label"]],
        sources=[_cofog_ref(spending)],
        limits=COFOG_LIMITS + (["Année provisoire : Eurostat peut la réviser."] if y.provisional else []),
        coverage=spending.scope, n=len(data), nLabel="fonctions", period=_cofog_period(spending),
        related=["depense-publique-detail", "interets-dette"],
    )


def cofog_treemap(spending: ps.PublicSpending) -> mc.Chart:
    y = spending.series[-1]
    flabel = {c.code: c.label for c in spending.categories.functions}
    glabel = {c.code: c.label for c in spending.categories.groups}
    data = []
    for f in y.functions:
        for g in f.groups or [f]:
            data.append({"label": glabel.get(g.code, flabel.get(g.code, g.code)), "group": flabel[f.code],
                         "code": g.code, "amount": g.amount})
    data.sort(key=lambda d: (-d["amount"], d["code"]))
    top = data[0]
    return make(
        id="depense-publique-detail", type="treemap", signal=False, tags=["depense-publique"],
        title=f"Comment se répartit la dépense publique en {y.year}, poste par poste ?",
        reading=(f"Le premier poste de dépense publique en {y.year} est « {top['label']} » "
                 f"({fr_eur(top['amount'])}, {fr_pct(pct(top['amount'], y.total))} du total)."),
        columns=[col("label", "Poste", "text"), col("group", "Fonction", "text"), col("code", "Code COFOG", "code"),
                 col("amount", "Montant", "eur")],
        data=data, encoding={"label": "label", "values": ["amount"], "group": "group"},
        sources=[_cofog_ref(spending)],
        limits=COFOG_LIMITS + ["Une fonction sans détail publié par Eurostat apparaît en un seul bloc."],
        coverage=spending.scope, n=len(data), nLabel="postes", period=_cofog_period(spending),
        related=["depense-publique-fonctions"],
    )


def debt_interest(spending: ps.PublicSpending) -> mc.Chart:
    data = []
    for y in spending.series:
        d = next(f for f in y.functions if f.code == "GF0107")
        data.append({"label": str(y.year), "amount": d.amount, "per1000": d.per1000, "pctGdp": d.pctGdp})
    first, last = data[0], data[-1]
    peak = max(data, key=lambda d: (d["amount"], d["label"]))
    return make(
        id="interets-dette", type="line", signal=False, tags=["dette", "depense-publique"],
        title="Combien coûtent les intérêts de la dette publique chaque année ?",
        reading=(f"Les intérêts de la dette publique passent de {fr_eur(first['amount'])} en {first['label']} à "
                 f"{fr_eur(last['amount'])} en {last['label']}, soit {fr_int(last['per1000'])} € sur 1 000 € de "
                 f"dépense publique ; le maximum de la série est atteint en {peak['label']}."),
        columns=[col("label", "Année", "text"), col("amount", "Intérêts de la dette", "eur"),
                 col("per1000", "Pour 1 000 € de dépense", "count"), col("pctGdp", "En % du PIB", "percent")],
        data=data, encoding={"label": "label", "values": ["amount"]},
        sources=[_cofog_ref(spending)],
        limits=["Ce que ce graphique ne dit pas : le montant de la dette, ni ce qu'elle a financé.",
                "Euros courants, sans correction de l'inflation.",
                "Intérêts versés par toutes les administrations publiques (COFOG 01.7), consolidés."],
        coverage=spending.scope, n=len(data), nLabel="années",
        period=_cofog_period(spending, (spending.series[0].year, spending.latest)),
        related=["depense-publique-fonctions"],
    )


def _family(division: str) -> str:
    return "Travaux" if division == "45" else "Fournitures" if division < "45" else "Services"


def procurement_sectors(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT division, {eur('amount')} AS t, count(*) FROM chart_contracts
                     WHERE year >= {WINDOW_FROM[:4]} AND declared AND amount > 0 GROUP BY 1""")
    known = sorted([r for r in rows if r[0] in CPV_DIVISIONS], key=lambda r: (-r[1], r[0]))
    unknown = sum(r[1] for r in rows if r[0] not in CPV_DIVISIONS)
    total = sum(r[1] for r in rows)
    data = [{"label": CPV_DIVISIONS[d], "group": _family(d), "code": d, "amount": int(t), "contracts": k}
            for d, t, k in known]
    fam: dict[str, float] = {}
    for d in data:
        fam[d["group"]] = fam.get(d["group"], 0) + d["amount"]
    top = data[0]
    return make(
        id="commande-publique-secteurs", type="treemap", signal=False, tags=["commande-publique"],
        title="Qu'achètent les acheteurs publics ?",
        reading=(f"Depuis le {fr_day(WINDOW_FROM)}, les travaux représentent {fr_pct(pct(fam.get('Travaux', 0), total))} "
                 f"du montant déclaré des marchés, les services {fr_pct(pct(fam.get('Services', 0), total))} et les "
                 f"fournitures {fr_pct(pct(fam.get('Fournitures', 0), total))} ; premier domaine : {top['label']} "
                 f"({fr_eur(top['amount'])})."),
        columns=[col("label", "Domaine d'achat (CPV)", "text"), col("group", "Famille", "text"),
                 col("code", "Division CPV", "code"), col("amount", "Montant déclaré", "eur"),
                 col("contracts", "Marchés", "count")],
        data=data, encoding={"label": "label", "values": ["amount"], "group": "group"},
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : ce qui a été payé. Ce sont des montants notifiés, hors taxes.",
                "Plafonds d'accords-cadres et marchés à plusieurs titulaires exclus : beaucoup d'achats courants "
                "passent par eux et sont donc sous-représentés.",
                f"Code CPV absent ou non reconnu : {fr_eur(unknown)} non classés ({fr_pct(pct(unknown, total))} du total).",
                DECP_40K],
        coverage=f"Marchés au montant déclaré notifiés depuis le {fr_day(WINDOW_FROM)}, classés par division CPV.",
        n=sum(r[2] for r in rows), nLabel="marchés", period=ctx.window, related=["commande-publique-departements"],
    )


def procurement_map(ctx: Ctx) -> mc.Chart:
    rows = ctx.q(f"""SELECT buyer_dept, {eur('amount')} AS t, count(*) FROM chart_contracts
                     WHERE year >= {WINDOW_FROM[:4]} AND declared AND amount > 0 GROUP BY 1""")
    total = sum(r[1] for r in rows)
    n = sum(r[2] for r in rows)
    placed = sorted([r for r in rows if r[0] in DEPARTEMENTS], key=lambda r: (-r[1], r[0]))
    n_placed = sum(r[2] for r in placed)
    data = [{"label": DEPARTEMENTS[c], "code": c, "amount": int(t), "contracts": k, "share": pct(t, total)}
            for c, t, k in placed]
    top3 = data[:3]
    fill = pct(n_placed, n)
    return make(
        id="commande-publique-departements", type="map-bubbles", signal=False, tags=["territoires", "commande-publique"],
        title="Où sont les acheteurs publics qui passent les marchés ?",
        reading=(f"Trois départements d'acheteurs concentrent {fr_pct(pct(sum(d['amount'] for d in top3), total))} du "
                 f"montant déclaré depuis le {fr_day(WINDOW_FROM)} : "
                 + ", ".join(f"{d['label']} ({fr_eur(d['amount'])})" for d in top3) + "."),
        columns=[col("label", "Département de l'acheteur", "text"), col("code", "Code", "code"),
                 col("amount", "Montant déclaré", "eur"), col("contracts", "Marchés", "count"),
                 col("share", "Part du total", "percent")],
        data=data, encoding={"label": "label", "values": ["amount"], "geo": "code"},
        sources=[ctx.decp],
        limits=["Ce que ce graphique ne dit pas : où l'argent est dépensé. Un marché est placé dans le département "
                "de l'acheteur (adresse de son SIRET), pas sur le lieu des travaux ou du service : les ministères et "
                "établissements nationaux installés à Paris y comptent des achats faits pour toute la France.",
                "Montants déclarés seulement : plafonds d'accords-cadres et valeurs aberrantes exclus.",
                "Le lieu d'exécution publié dans les données mélange codes postaux, communes, départements et "
                "régions : il n'est pas encore utilisé.",
                DECP_40K],
        coverage=(f"Département de l'acheteur connu pour {fr_pct(fill)} des marchés au montant déclaré "
                  f"({fr_int(n_placed)} sur {fr_int(n)}) ; les autres ne sont pas sur la carte."),
        n=n_placed, nLabel="marchés", period=ctx.window, related=["commande-publique-secteurs"],
    )


# ─── Aids ──────────────────────────────────────────────────────────────────────

AIDS_POP = f"quality = 'declared' AND {AID_YEAR} >= {HISTORY_FROM}"


def _aid_refs(mans: dict, kinds: list[str]) -> list[mc.ChartSourceRef]:
    sids = sorted({AID_SOURCES[k] for k in kinds if AID_SOURCES[k] in mans})
    return [chart_ref(source_ref(s, mans[s][1])) for s in sids]


AIDS_COVERAGE = ("Aides de 2019 à aujourd'hui. Couverture inégale selon la source : registre de minimis ouvert en "
                 "2026 ; jaune budgétaire « associations » pour 2023 ; aides de l'ADEME complètes ; aides d'État "
                 "(Commission européenne) et subventions de l'Union européenne recherchées seulement pour les "
                 "entreprises suivies par Sillage.")


def aids_by_nature(ctx: Ctx, mans: dict) -> mc.Chart:
    rows = ctx.q(f"""SELECT nature, count(*), {eur('amount')}, count(*) FILTER (WHERE amount IS NULL)
                     FROM aids WHERE {AIDS_POP} GROUP BY 1 ORDER BY 2 DESC, 1""")
    kinds = [k for (k,) in ctx.q(f"SELECT DISTINCT kind FROM aids WHERE {AIDS_POP} ORDER BY 1")]
    n = sum(r[1] for r in rows)
    data = [{"label": NATURES[nat], "nature": nat, "count": k, "amount": int(a), "ranged": r} for nat, k, a, r in rows]
    top = data[0]
    years = ctx.q(f"SELECT min({AID_YEAR}), max({AID_YEAR}) FROM aids WHERE {AIDS_POP}")[0]
    return make(
        id="aides-natures", type="donut", signal=False, tags=["aides"],
        title="Quelles formes prennent les aides publiques publiées ?",
        reading=(f"Sur {fr_int(n)} aides publiées, {fr_pct(pct(top['count'], n))} sont de nature « {top['label']} » ; "
                 f"les montants de natures différentes ne sont jamais additionnés."),
        columns=[col("label", "Nature du montant", "text"), col("nature", "Code", "code"), col("count", "Aides", "count"),
                 col("amount", "Montant de cette nature", "eur"), col("ranged", "Publiées par fourchette", "count")],
        data=data, encoding={"label": "label", "values": ["count"]},
        sources=_aid_refs(mans, kinds),
        limits=["Ce que ce graphique ne dit pas : combien d'argent a été versé en tout. Il compte des aides ; une "
                "subvention, l'équivalent-subvention d'un prêt et un avantage fiscal ne s'additionnent pas.",
                "Chaque montant est donné pour sa seule nature ; un avantage fiscal publié par fourchette n'a pas de "
                "montant et n'est pas compté dans la colonne des montants.",
                "Une aide trouvée à la fois à l'ADEME et dans la base européenne n'est comptée qu'une fois."],
        coverage=AIDS_COVERAGE, n=n, nLabel="aides",
        period=mc.ChartPeriod.model_validate({"from": f"{years[0]}-01-01", "to": f"{years[1]}-12-31",
                                              "label": f"Aides de {years[0]} à {years[1]}"}),
        related=["aides-subventions-sources"],
    )


def aids_grants_by_source(ctx: Ctx, mans: dict) -> mc.Chart:
    rows = ctx.q(f"""SELECT kind, {eur('amount')} AS t, count(*) FROM aids
                     WHERE {AIDS_POP} AND nature = 'montant-attribue' AND amount > 0
                     GROUP BY 1 ORDER BY t DESC, 1""")
    srcs = load_sources()
    data = [{"label": srcs[AID_SOURCES[k]].name, "kind": k, "nature": "montant-attribue", "amount": int(t), "count": c}
            for k, t, c in rows]
    total = sum(d["amount"] for d in data)
    top = data[0]
    years = ctx.q(f"SELECT min({AID_YEAR}), max({AID_YEAR}) FROM aids WHERE {AIDS_POP} AND nature = 'montant-attribue'")[0]
    return make(
        id="aides-subventions-sources", type="donut", signal=False, tags=["aides"],
        title="D'où viennent les subventions publiées ?",
        reading=(f"Parmi les subventions publiées (montants attribués, {fr_eur(total)}), "
                 f"{fr_pct(pct(top['amount'], total))} viennent de la source « {top['label']} »."),
        columns=[col("label", "Source", "text"), col("kind", "Type d'aide", "code"), col("nature", "Nature", "code"),
                 col("amount", "Montant attribué", "eur"), col("count", "Aides", "count")],
        data=data, encoding={"label": "label", "values": ["amount"]},
        sources=_aid_refs(mans, [d["kind"] for d in data]),
        limits=["Ce que ce graphique ne dit pas : le total des aides publiques aux entreprises et associations. "
                "Il additionne une seule nature de montant, les subventions attribuées ; prêts, garanties et avantages "
                "fiscaux sont à part.",
                "Montant attribué, pas forcément versé.",
                "Les sources ne couvrent pas les mêmes années ni les mêmes bénéficiaires : la part d'une source dit "
                "aussi l'étendue de ce qu'elle publie."],
        coverage=AIDS_COVERAGE, n=sum(d["count"] for d in data), nLabel="subventions",
        period=mc.ChartPeriod.model_validate({"from": f"{years[0]}-01-01", "to": f"{years[1]}-12-31",
                                              "label": f"Subventions de {years[0]} à {years[1]}"}),
        related=["aides-natures"],
    )


# ─── Catalogue ─────────────────────────────────────────────────────────────────

def build(con: duckdb.DuckDBPyConnection, mans: dict, spending: ps.PublicSpending) -> list[mc.Chart]:
    """Every chart, in gallery order (signals first, then where the money goes)."""
    ctx = context(con, mans)
    charts = [
        single_bid(ctx), single_bid_sectors(ctx), offers_received(ctx), no_publicity(ctx), no_publicity_sectors(ctx),
        bunching(ctx), growth(ctx), concentration(ctx), concentration_list(ctx), publication_delay(ctx),
        publication_delay_years(ctx), offers_missing(ctx),
        ceilings_buyers(ctx), ceilings_holders(ctx), ceilings_largest(ctx),
        cofog_donut(spending), cofog_treemap(spending), debt_interest(spending),
        procurement_sectors(ctx), procurement_map(ctx),
        aids_by_nature(ctx, mans), aids_grants_by_source(ctx, mans),
    ]
    con.execute("DROP TABLE IF EXISTS chart_contracts")
    return charts


def index_of(charts: list[mc.Chart]) -> mc.ChartIndex:
    used = {t for c in charts for t in c.tags}
    return mc.ChartIndex(
        version=mc.CHARTS_VERSION,
        themes=[mc.ChartThemeInfo(id=t, label=lb) for t, lb in THEMES if t in used],
        charts=[mc.ChartIndexEntry(**{k: getattr(c, k) for k in mc.ChartIndexEntry.model_fields}) for c in charts],
    )


def dump(model) -> str:
    return json.dumps(model.model_dump(mode="json", by_alias=True, exclude_none=True), ensure_ascii=False,
                      separators=(",", ":"))


def write(folder: Path, charts: list[mc.Chart]) -> int:
    """Validate (round trip) and write index.json plus <id>.json; returns bytes written."""
    folder.mkdir(parents=True, exist_ok=True)
    size = 0
    for c in charts:
        text = dump(c)
        mc.Chart.model_validate_json(text)
        (folder / f"{c.id}.json").write_text(text)
        size += len(text.encode())
    text = dump(index_of(charts))
    mc.ChartIndex.model_validate_json(text)
    (folder / "index.json").write_text(text)
    return size + len(text.encode())
