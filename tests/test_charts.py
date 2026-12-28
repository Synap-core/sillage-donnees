"""Chart catalogue: contract mirror, contract-level facts kept by the warehouse, charts on a fixture, the checks."""

from __future__ import annotations

import datetime as dt
import re
import typing

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from conftest import B1, B2, DECP_ROWS, T1, _row
from sillage import models_charts as mc
from sillage import warehouse as w
from sillage.aggregates import charts as agg
from sillage.check_charts import chart_problems
from sillage.config import ROOT, connect
from sillage.snapshot import Manifest
from test_contract import _compare, _fields, _strip_comments

CONTRACT = ROOT / "contract" / "charts.ts"
D = dt.date


# ─── Contract mirror (contract/charts.ts <-> models_charts.py) ──────────────────

def _interfaces() -> dict:
    ts = _strip_comments(CONTRACT.read_text())
    out = {}
    for m in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = m.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[m.group(1)] = _fields(ts[m.end(): i - 1])
    return out


def test_charts_version_matches():
    m = re.search(r"CHARTS_VERSION = (\d+)", CONTRACT.read_text())
    assert int(m.group(1)) == mc.CHARTS_VERSION


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_charts_interface_mirrored(name):
    model = getattr(mc, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("alias", ["ChartCellKey", "ChartTheme", "ChartFormat", "ChartSourceId"])
def test_charts_unions_mirrored(alias):
    ts = _strip_comments(CONTRACT.read_text())
    m = re.search(rf"export type {alias} =(.*?);", ts, flags=re.S)
    assert set(re.findall(r'"([^"]+)"', m.group(1))) == set(typing.get_args(getattr(mc, alias)))


def test_every_theme_has_a_label():
    assert sorted(t for t, _ in agg.THEMES) == sorted(typing.get_args(mc.ChartTheme))


# ─── Fixture warehouse ─────────────────────────────────────────────────────────

EXTRA = [
    # an order under another accord-cadre, flagged « plafond » by its techniques (plan §1.2)
    _row("O1", B1, T1, 400_000.0, techniques="Accord-cadre", ac="AC-PARENT"),
    # no publicity, single offer: out of the EU single-bid population
    _row("N1", B2, T1, 60_000.0, procedure="Marché passé sans publicité ni mise en concurrence préalable", offers=1),
    # just under 90 k€, notified in 2024, then raised by +60 % (modification 1, its own row)
    _row("U1", B1, T1, 89_500.0, notified=D(2024, 6, 1), published=D(2024, 9, 15), dept="2A"),
    _row("U1", B1, T1, 143_200.0, notified=D(2025, 1, 1), published=D(2025, 1, 10), mod=1, dept="2A"),
]


@pytest.fixture
def chart_con(tmp_path):
    path = tmp_path / "decp.parquet"
    pq.write_table(pa.Table.from_pylist(DECP_ROWS + EXTRA), path)
    con = connect()
    w.load_decp(con, path, "2026-10-30")
    con.execute("""CREATE TABLE identities AS SELECT * FROM (VALUES
                   ('100000001', true, false, 'Titulaire Un', '2026-10-30T00:00:00Z')) t(siren, found, person, name, fetchedAt)""")
    m = Manifest(source="decp", url="u", file=path.name, fetchedAt="2026-10-30T00:00:00Z", sha256="0" * 64, bytes=1,
                 rows=len(DECP_ROWS), lastUpdated="2026-10-29")
    return con, agg.context(con, {"decp": (str(path), m)})


def test_warehouse_keeps_contract_level_facts(chart_con):
    con, _ = chart_con
    rows = dict(((i, (d, ini, pub, ref))) for i, d, ini, pub, ref in con.execute(
        "SELECT id, buyer_dept, initial_amount, first_published, framework_ref FROM decp").fetchall())
    assert rows["C2"][1] == 100_000.0 and rows["C2"][2] == D(2026, 4, 1)  # modification 0, not the kept modification 1
    assert rows["U1"][0] == "2A" and rows["U1"][1] == 89_500.0 and rows["U1"][2] == D(2024, 9, 15)
    assert rows["O1"][3] == "AC-PARENT" and rows["C1"][3] is None


def test_contracts_are_counted_once_and_dated_by_first_notification(chart_con):
    con, _ = chart_con
    n, year = con.execute("SELECT count(*), min(year) FILTER (WHERE id = 'U1') FROM chart_contracts").fetchall()[0]
    assert year == 2024  # first notification, not the avenant's 2025
    assert n == con.execute("SELECT count(DISTINCT (id, buyer_siret)) FROM decp WHERE date_valid "
                            "AND notified >= DATE '2019-01-01'").fetchall()[0][0]


def test_single_bid_population_excludes_frameworks_and_no_publicity(chart_con):
    _, ctx = chart_con
    chart = agg.single_bid(ctx)
    total = chart.table.rows[-1]
    # window contracts minus accords-cadres (C5, C6, C15, O1) and the no-publicity N1; C9 is the only single offer
    assert (total["single"], total["n"]) == (1, 12) and chart.n == 12
    assert "8,3 %" in chart.reading and "zone" in chart.reading


def test_growth_uses_the_initial_amount(chart_con):
    _, ctx = chart_con
    chart = agg.growth(ctx)
    by = {d["label"]: d["count"] for d in chart.table.rows}
    assert chart.n == 2 and by["10 à 25 %"] == 1 and by["50 à 100 %"] == 1  # C2 +20 %, U1 +60 %


def test_bunching_bins_the_initial_amount(chart_con):
    _, ctx = chart_con
    chart = agg.bunching(ctx)
    assert [b.label for b in chart.data][:2] == ["80 à 81 k€", "81 à 82 k€"] and len(chart.data) == 20
    assert next(d for d in chart.table.rows if d["label"] == "89 à 90 k€")["total"] == 1  # U1, at its initial 89 500 €
    assert chart.cellKey == "sillage-histogram" and [x.key for x in chart.props.series] == ["other", "round"]
    assert chart.props.markers[0].bin == "90 à 91 k€"
    assert not chart_problems(chart, {c for c in chart.related} | {chart.id})


def test_ceiling_note_counts_orders_under_another_framework(chart_con):
    _, ctx = chart_con
    note, n, _ = agg.ceiling_note(ctx)
    assert "Parmi eux, 1 renvoient à un autre accord-cadre" in note
    assert n >= 5


def test_charts_are_deterministic(chart_con):
    _, ctx = chart_con
    first = [agg.dump(f(ctx)) for f in (agg.single_bid, agg.growth, agg.bunching, agg.no_publicity)]
    second = [agg.dump(f(ctx)) for f in (agg.single_bid, agg.growth, agg.bunching, agg.no_publicity)]
    assert first == second


# ─── Checks ────────────────────────────────────────────────────────────────────

def _chart(**kw) -> mc.Chart:
    """A chart built the way charts.py builds them (table terms, then `make` -> the pod cell spec)."""
    base = dict(
        id="essai", title="Une question ?", reading="Une lecture.", type="bar", signal=True,
        columns=[mc.ChartColumn(key="label", label="Catégorie", format="text"),
                 mc.ChartColumn(key="v", label="Valeur", format="percent")],
        data=[{"label": "a", "v": 1.0}, {"label": "b", "v": 2.0}],
        encoding={"label": "label", "values": ["v"]},
        sources=[mc.ChartSourceRef(source="decp", label="DECP", publisher="data.gouv.fr", date="2026-10-29")],
        limits=["Ce que ce graphique ne dit pas : tout."], coverage="Tout.", n=2, nLabel="marchés",
        tags=["concurrence"], entities=[], related=[],
        period=mc.ChartPeriod.model_validate({"from": "2024-01-01", "to": "2026-10-29", "label": "Période"}),
    )
    base.update(kw)
    return agg.make(**base)


def test_a_clean_chart_passes():
    assert chart_problems(_chart(), {"essai"}) == []


@pytest.mark.parametrize("word", ["corruption", "conflit d'intérêts", "Suspect", "fraude", "frauduleux"])
def test_forbidden_words_fail(word):
    assert any("interdits" in p for p in chart_problems(_chart(reading=f"Une {word} ici."), {"essai"}))


def test_wording_and_structure_rules():
    ids = {"essai"}
    assert "titre qui n'est pas une question" in chart_problems(_chart(title="Affirmation."), ids)
    assert any("ne dit pas" in p for p in chart_problems(_chart(limits=["Autre limite."]), ids))
    assert any("double" in p for p in chart_problems(_chart(data=[{"label": "a", "v": 1.0}, {"label": "a", "v": 2.0}]), ids))
    assert any("liés" in p for p in chart_problems(_chart(related=["inconnu"]), ids))
    assert any("avertissement" in p for p in chart_problems(_chart(tags=["accords-cadres"]), ids))


def test_aid_natures_are_never_plotted_together():
    cols = [mc.ChartColumn(key="label", label="Source", format="text"),
            mc.ChartColumn(key="nature", label="Nature", format="code"),
            mc.ChartColumn(key="amount", label="Montant", format="eur")]
    mixed = _chart(tags=["aides"], columns=cols, encoding={"label": "label", "values": ["amount"]},
                   data=[{"label": "a", "nature": "montant-attribue", "amount": 1},
                         {"label": "b", "nature": "avantage-fiscal", "amount": 2}])
    assert any("natures" in p for p in chart_problems(mixed, {"essai"}))
    one = _chart(tags=["aides"], columns=cols, encoding={"label": "label", "values": ["amount"]},
                 data=[{"label": "a", "nature": "montant-attribue", "amount": 1},
                       {"label": "b", "nature": "montant-attribue", "amount": 2}])
    assert not chart_problems(one, {"essai"})


def test_band_keeps_open_bounds_in_json():
    band = mc.ChartBand.model_validate({"from": None, "to": 10.0, "label": "vert", "tone": "good"})
    assert band.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "from": None, "to": 10.0, "label": "vert", "tone": "good"}


def test_flow_link_estimated_is_optional_and_only_written_when_set():
    plain_link = mc.ChartFlowLink.model_validate({"source": "a", "target": "b", "value": 2})
    assert plain_link.estimated is None
    assert plain_link.model_dump(mode="json", exclude_none=True) == {"source": "a", "target": "b", "value": 2}
    flow = mc.ChartFlow.model_validate({"nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], "links": [
        {"source": "a", "target": "b", "value": 2}, {"source": "a", "target": "b", "value": 1, "estimated": True},
        {"source": "b", "target": "a", "value": 1, "estimated": False}]})
    assert [link.estimated for link in flow.links] == [None, True, False]
    again = mc.ChartFlow.model_validate_json(flow.model_dump_json(exclude_none=True))
    assert again == flow and "estimated" not in again.model_dump(exclude_none=True)["links"][0]
    with pytest.raises(ValueError):
        mc.ChartFlowLink.model_validate({"source": "a", "target": "b", "value": 1, "estimated": [1]})


# ─── The pod cell spec ─────────────────────────────────────────────────────────

def test_make_shapes_each_type_as_its_cell():
    bar = _chart()
    assert bar.cellKey == "chart-bar" and [d.model_dump() for d in bar.data] == [
        {"label": "a", "value": 1.0}, {"label": "b", "value": 2.0}]
    assert bar.props.valueLabel == "Valeur" and bar.unit == "percent" and bar.capturedAt == "2026-10-29"
    assert bar.table.rows == [{"label": "a", "v": 1.0}, {"label": "b", "v": 2.0}]
    line = _chart(type="line")
    assert line.cellKey == "chart-line" and line.data[0].model_dump() == {"x": "a", "y": 1.0}
    pie = _chart(type="donut", apart=["b"])
    assert pie.cellKey == "chart-pie" and pie.props.donut and pie.props.apart == ["b"]
    table = _chart(type="table", encoding={"label": "label", "values": []})
    assert table.cellKey == "sillage-table" and table.props.columns == table.table.columns and table.unit == "percent"
    data = mc.Chart.model_validate_json(agg.dump(bar))
    assert agg.dump(data) == agg.dump(bar)  # a JSON round trip keeps the cell shape


def test_data_must_have_its_cell_shape():
    good = mc.Chart.model_validate_json(agg.dump(_chart())).model_dump(mode="json", by_alias=True, exclude_none=True)
    with pytest.raises(ValueError):
        mc.Chart.model_validate({**good, "data": [{"x": "a", "y": 1}]})  # series data under chart-bar
    with pytest.raises(ValueError):
        mc.Chart.model_validate({**good, "cellKey": "sillage-histogram"})  # categories are not bins
