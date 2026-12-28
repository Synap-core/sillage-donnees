"""Pydantic mirror of contract/charts.ts (CHARTS_VERSION 1): a chart is a pod cell spec plus Sillage's fields.

Same rules as models.py: optional TS fields are `X | None = None` and dropped from the JSON when unset;
tests/test_charts.py parses the TypeScript and fails if a field or a union drifts. `data` must have the shape of
its `cellKey` (DATA_SHAPES): checked whenever a Chart is validated, so `sillage check` checks it too.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, TypeAdapter, model_serializer, model_validator

from .models import IsoDay, Model

CHARTS_VERSION = 1

ChartCellKey = Literal["chart-bar", "chart-pie", "chart-line", "chart-area", "chart-composed", "chart-sankey",
                       "sillage-histogram", "sillage-treemap", "sillage-map-departements", "sillage-table"]
ChartTheme = Literal["concurrence", "transparence", "seuils", "avenants", "acheteurs", "accords-cadres",
                     "commande-publique", "territoires", "depense-publique", "dette", "aides"]
ChartFormat = Literal["text", "code", "eur", "percent", "count", "days"]
ChartSourceId = Literal["decp", "eurostat-cofog", "ademe", "de-minimis", "jaune-assos", "eu-tam", "eu-fts",
                        "recherche-entreprises"]
ChartCell = str | int | float | None
ChartRow = dict[str, ChartCell]
Number = int | float
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]


# ─── data shapes ───

class ChartCategory(Model):
    label: str
    value: Number


class ChartPoint(Model):
    x: str
    y: Number


class ChartComposedPoint(Model):
    x: str
    bar: Number
    line: Number


class ChartFlowNode(Model):
    id: str
    label: str


class ChartFlowLink(Model):
    source: str
    target: str
    value: Number
    estimated: bool | None = None


class ChartFlow(Model):
    nodes: list[ChartFlowNode]
    links: list[ChartFlowLink]


class ChartBin(Model):
    label: str
    values: dict[str, Number]


class ChartTreemapLeaf(Model):
    label: str
    group: str
    value: Number


class ChartDepartement(Model):
    code: str
    label: str
    value: Number


ChartData = (list[ChartCategory] | list[ChartPoint] | list[ChartComposedPoint] | ChartFlow | list[ChartBin]
             | list[ChartTreemapLeaf] | list[ChartDepartement] | list[ChartRow])

DATA_SHAPES: dict[str, TypeAdapter] = {
    "chart-bar": TypeAdapter(list[ChartCategory]),
    "chart-pie": TypeAdapter(list[ChartCategory]),
    "chart-line": TypeAdapter(list[ChartPoint]),
    "chart-area": TypeAdapter(list[ChartPoint]),
    "chart-composed": TypeAdapter(list[ChartComposedPoint]),
    "chart-sankey": TypeAdapter(ChartFlow),
    "sillage-histogram": TypeAdapter(list[ChartBin]),
    "sillage-treemap": TypeAdapter(list[ChartTreemapLeaf]),
    "sillage-map-departements": TypeAdapter(list[ChartDepartement]),
    "sillage-table": TypeAdapter(list[ChartRow]),
}


# ─── props ───

class ChartBand(Model):
    from_: float | None = Field(alias="from")
    to: float | None
    label: str
    tone: Literal["good", "middle", "bad"]

    @model_serializer(mode="wrap")
    def _keep_open_bounds(self, handler):
        # `from: number | null` and `to: number | null` are required in TS: keep them even under exclude_none.
        out = handler(self)
        return {"from": self.from_, "to": self.to, **{k: v for k, v in out.items() if k not in ("from", "to")}}


class ChartMarker(Model):
    bin: str
    label: str


class ChartSeries(Model):
    key: str
    label: str


class ChartColumn(Model):
    key: str
    label: str
    format: ChartFormat


class ChartProps(Model):
    valueLabel: str | None = None
    valueFormat: ChartFormat | None = None
    xLabel: str | None = None
    bands: list[ChartBand] | None = None
    donut: bool | None = None
    apart: list[str] | None = None
    series: list[ChartSeries] | None = None
    markers: list[ChartMarker] | None = None
    groupLabel: str | None = None
    columns: list[ChartColumn] | None = None


# ─── Sillage fields ───

class ChartSourceRef(Model):
    source: ChartSourceId
    label: str
    publisher: str
    date: IsoDay
    licence: str | None = None
    url: str | None = None


class ChartPeriod(Model):
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    label: str


class ChartEntity(Model):
    kind: Literal["company", "buyer"]
    id: Annotated[str, StringConstraints(pattern=r"^\d{9}(\d{5})?$")]
    name: str


class ChartTable(Model):
    columns: Annotated[list[ChartColumn], Field(min_length=1)]
    rows: list[ChartRow]


class Chart(Model):
    cellKey: ChartCellKey
    props: ChartProps
    data: ChartData
    capturedAt: IsoDay
    id: Slug
    title: str
    reading: str
    unit: ChartFormat
    sources: Annotated[list[ChartSourceRef], Field(min_length=1)]
    limits: Annotated[list[str], Field(min_length=1)]
    tags: Annotated[list[ChartTheme], Field(min_length=1)]
    entities: list[ChartEntity]
    period: ChartPeriod
    signal: bool
    coverage: str
    n: int
    nLabel: str
    related: list[str]
    table: ChartTable

    @model_validator(mode="before")
    @classmethod
    def _data_has_its_cell_shape(cls, values):
        # The union alone cannot tell list[ChartCategory] from list[ChartRow]: the cellKey decides, and a wrong
        # shape is refused here (with the shape's own error) instead of passing as generic rows.
        if isinstance(values, dict) and values.get("cellKey") in DATA_SHAPES:
            values = {**values, "data": DATA_SHAPES[values["cellKey"]].validate_python(values.get("data"))}
        return values


class ChartIndexEntry(Model):
    id: Slug
    title: str
    reading: str
    cellKey: ChartCellKey
    unit: ChartFormat
    signal: bool
    tags: list[ChartTheme]
    period: ChartPeriod
    capturedAt: IsoDay
    n: int
    nLabel: str


class ChartThemeInfo(Model):
    id: ChartTheme
    label: str


class ChartIndex(Model):
    version: int
    themes: list[ChartThemeInfo]
    charts: list[ChartIndexEntry]
