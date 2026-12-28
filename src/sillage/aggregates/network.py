"""network.json: buyer -> company graphs, one per CPV division, top edges only."""

from __future__ import annotations

import duckdb

from .. import models
from ..refs import CPV_DIVISIONS

YEAR = 2025          # last complete year of notifications
SLICES = 12          # CPV divisions with the largest declared totals that year
MAX_NODES, MAX_EDGES = 80, 150
CONCENTRATION_MIN_TOTAL = 1_000_000  # a buyer's slice total below this is not a meaningful share
CANDIDATE_EDGES = 200

EDGES_SQL = f"""
    SELECT left(cpv, 2) AS division, buyer_siret, siren,
           sum(montant) AS total, count(DISTINCT (id, buyer_siret)) AS n,
           count(DISTINCT (id, buyer_siret)) FILTER (WHERE offers = 1) AS single
    FROM decp_window
    WHERE quality = 'declared' AND montant IS NOT NULL AND year(notified) = {YEAR}
      AND regexp_full_match(left(cpv, 2), '\\d\\d')
    GROUP BY ALL
"""


def divisions(con: duckdb.DuckDBPyConnection) -> list[str]:
    rows = con.execute(
        f"""SELECT left(cpv, 2) d FROM decp_window
            WHERE quality = 'declared' AND year(notified) = {YEAR} AND siren IS NOT NULL
            GROUP BY 1 ORDER BY round(sum(montant), 2) DESC, 1"""
    ).fetchall()
    return [r[0] for r in rows if r[0] in CPV_DIVISIONS][:SLICES]


def network_candidates(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Companies that may appear as nodes: they must be identity-checked (no natural persons)."""
    divs = divisions(con)
    rows = con.execute(
        f"""WITH e AS ({EDGES_SQL})
            SELECT siren FROM (
                SELECT siren, row_number() OVER (PARTITION BY division ORDER BY round(total, 2) DESC, buyer_siret, siren) r
                FROM e WHERE siren IS NOT NULL AND division IN (SELECT unnest(?)))
            WHERE r <= {CANDIDATE_EDGES}""",
        [divs],
    ).fetchall()
    return list(dict.fromkeys(r[0] for r in rows))


def build(con: duckdb.DuckDBPyConnection, source: models.SourceRef) -> models.Network:
    con.execute(f"CREATE OR REPLACE TEMP TABLE net_edges AS {EDGES_SQL}")
    names = dict(con.execute(
        "SELECT siren, name FROM identities WHERE found AND NOT person").fetchall())
    buyer_names = dict(con.execute(
        "SELECT buyer_siret, mode(buyer_name) FROM decp_window GROUP BY 1").fetchall())
    slices = []
    for div in divisions(con):
        edges = con.execute(
            """SELECT buyer_siret, siren, total, n, single FROM net_edges
               WHERE division = ? AND siren IS NOT NULL ORDER BY round(total, 2) DESC, buyer_siret, siren""", [div]
        ).fetchall()
        buyer_tot = dict(con.execute(
            "SELECT buyer_siret, sum(total) FROM net_edges WHERE division = ? GROUP BY 1", [div]).fetchall())
        comp_tot = dict(con.execute(
            "SELECT siren, sum(total) FROM net_edges WHERE division = ? AND siren IS NOT NULL GROUP BY 1",
            [div]).fetchall())
        nodes: dict[str, models.NetworkNode] = {}
        chosen: list[models.NetworkEdge] = []
        for b, s, total, n, single in edges:
            if s not in names:  # natural person or unknown identity: never shown
                continue
            bid, cid = f"b-{b}", f"c-{s}"
            new = [x for x in (bid, cid) if x not in nodes]
            if len(nodes) + len(new) > MAX_NODES:
                continue
            nodes.setdefault(bid, models.NetworkNode(id=bid, kind="buyer", name=buyer_names.get(b) or b,
                                                     total=round(buyer_tot[b], 2)))
            nodes.setdefault(cid, models.NetworkNode(id=cid, kind="company", name=names[s],
                                                     total=round(comp_tot[s], 2)))
            chosen.append(models.NetworkEdge(source=bid, target=cid, total=round(total, 2), count=n,
                                             singleOffer=single))
            if len(chosen) >= MAX_EDGES:
                break
        conc = []
        for b, s, total, _, _ in edges:
            bt = buyer_tot[b]
            share = total / bt if bt else 0
            if (share > 0.5 and bt >= CONCENTRATION_MIN_TOTAL
                    and f"b-{b}" in nodes and f"c-{s}" in nodes):
                conc.append(models.Concentration(buyer=f"b-{b}", company=f"c-{s}", share=round(share, 3)))
        conc.sort(key=lambda c: -c.share)
        slices.append(models.Slice(cpv=div, label=CPV_DIVISIONS[div], year=YEAR, nodes=list(nodes.values()),
                                   edges=chosen, concentration=conc))
    return models.Network(slices=slices, source=source)
