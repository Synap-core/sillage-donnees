"""budget.json: PLF 2025 by destination, PLF 2026 green budget, SMB execution series."""

from __future__ import annotations

import re
import unicodedata

import duckdb

from .. import models
from ..refs import source_ref

BUDGET_TYPES = {
    "BG": "Budget général",
    "CCF": "Comptes de concours financiers",
    "CAS": "Comptes d'affectation spéciale",
    "BA": "Budgets annexes",
}
RATINGS = {
    "Favorable": ("favorable", "Favorable"),
    "Défavorable": ("defavorable", "Défavorable"),
    "Mixte": ("mixte", "Mixte"),
    "Neutre": ("neutre", "Neutre"),
    "NC": ("non-cote", "Non coté"),
}


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def build(con: duckdb.DuckDBPyConnection, mans: dict) -> models.Budget:
    by_type = [
        models.BudgetType(code=c, label=BUDGET_TYPES.get(c, c), cp=round(cp, 2))
        for c, cp in con.execute(
            "SELECT typebudget, sum(credit_de_paiement) FROM plf_destination GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
    ]
    missions = []
    for code, name, cp, ae in con.execute(
        """SELECT mission, libelle_mission, sum(credit_de_paiement), sum(autorisation_engagement)
           FROM plf_destination WHERE typebudget = 'BG' GROUP BY 1, 2 ORDER BY 3 DESC"""
    ).fetchall():
        progs = [
            models.Programme(code=p, name=n, cp=round(pcp, 2), ae=round(pae, 2))
            for p, n, pcp, pae in con.execute(
                """SELECT programme, libelle_programme, sum(credit_de_paiement), sum(autorisation_engagement)
                   FROM plf_destination WHERE typebudget = 'BG' AND mission = ? GROUP BY 1, 2 ORDER BY 3 DESC""",
                [code],
            ).fetchall()
        ]
        missions.append(models.Mission(code=code, name=name, cp=round(cp, 2), ae=round(ae, 2), programmes=progs))
    total_bg = con.execute(
        "SELECT sum(credit_de_paiement) FROM plf_destination WHERE typebudget = 'BG'").fetchall()[0][0]

    green_rows = con.execute(
        """SELECT cotation_globale, sum(plf_2026_cp_ou_prevision_2026_si_depense_fiscale)
           FROM budget_vert WHERE type_depense = 'Crédits budgétaires' GROUP BY 1 ORDER BY 2 DESC"""
    ).fetchall()
    green = models.Green(
        year=2026,
        byRating=[models.GreenRating(rating=RATINGS.get(r, (_slug(r), r))[0], label=RATINGS.get(r, (r, r))[1],
                                     cp=round(cp or 0, 2)) for r, cp in green_rows],
        source=source_ref("budget-vert", mans["budget-vert"][1], label="PLF 2026, budget vert (crédits budgétaires)"),
    )

    cols = [r[0] for r in con.execute("DESCRIBE smb").fetchall()]
    months = [c for c in cols if re.fullmatch(r"\d{2}_\d{2}_\d{4}", c)]
    months.sort(key=lambda c: (c[6:], c[3:5], c[:2]))
    series = []
    for row in con.execute(
        f"""SELECT ligne_d_information, {', '.join(f'"{m}"' for m in months)} FROM smb
            WHERE niveau_hierarchique <= 1 ORDER BY niveau_hierarchique, ligne_d_information"""
    ).fetchall():
        label, values = row[0], row[1:]
        points = [models.Point(month=f"{m[6:]}-{m[3:5]}", value=round(v, 2))
                  for m, v in zip(months, values) if v is not None]
        series.append(models.Series(id=_slug(label), label=label, unit="€", points=points))
    last = months[-1]
    execution = models.Execution(
        asOf=f"{last[6:]}-{last[3:5]}-{last[:2]}", series=series,
        source=source_ref("smb", mans["smb"][1], label="Situation mensuelle budgétaire de l'État"),
    )
    return models.Budget(
        year=2025, stage="PLF", byBudgetType=by_type, missions=missions, totalCpBG=round(total_bg, 2),
        source=source_ref("plf-destination", mans["plf-destination"][1], label="PLF 2025, dépenses selon destination"),
        green=green, execution=execution,
    )
