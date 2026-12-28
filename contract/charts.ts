/**
 * Sillage chart catalogue contract, v1 (2026-11-03): `charts/index.json` and one `charts/<id>.json` per chart.
 *
 * Kept apart from aggregates.ts (its own version) so the gallery can change without touching the other files.
 * The collectors (src/sillage/aggregates/charts.py) WRITE it; the site reads it through `lib/data/charts.ts`, a
 * verbatim copy of this file. Change both sides together and bump `CHARTS_VERSION`. The pydantic mirror is
 * src/sillage/models_charts.py (tests/test_charts.py fails when they drift).
 *
 * SHAPED AS A SYNAP POD CELL SPEC. The gallery will later live in the pod as views and cells;
 * the site draws each chart with the renderer registered for its `cellKey`, so moving the source from these files to
 * the pod changes the site's loader only. Every chart is therefore:
 *   - the cell: `cellKey` (which renderer), `props` (its options), `data` (inline rows, in the cellKey's shape below),
 *     `capturedAt` (the date of the data);
 *   - the Sillage fields, top level: `id`, `title`, `reading`, `sources`, `limits`, `tags`, `entities`, `period`,
 *     `unit`, plus `signal`, `coverage`, `n`, `nLabel`, `related` and `table` (every row with every column: the
 *     chart's text alternative and its CSV, drawable whatever the cellKey; a site that does not know a cellKey shows
 *     the table and a neutral note).
 *
 * cellKey -> data shape
 *   Pod widgets (their keys and inline shapes):
 *   - "chart-bar"       categories  ChartCategory[]  [{ label, value }]          props: valueLabel, valueFormat, bands
 *   - "chart-pie"       categories  ChartCategory[]  [{ label, value }]          props: valueLabel, valueFormat, donut, apart
 *   - "chart-line"      series      ChartPoint[]     [{ x, y }]                  props: valueLabel, valueFormat, xLabel
 *   - "chart-area"      series      ChartPoint[]     [{ x, y }]                  props: as chart-line
 *   - "chart-composed"  composed    ChartComposedPoint[] [{ x, bar, line }]     props: valueLabel, valueFormat, xLabel
 *   - "chart-sankey"    flow        ChartFlow        { nodes, links }
 *   Sillage cells (the pod has none that fits; `chart-choropleth` is world countries only):
 *   - "sillage-histogram"         ChartBin[]          [{ label, values: { <series key>: number } }], ordered bins,
 *                                 stacked when props.series has several keys; props: series, markers (threshold
 *                                 lines before a bin), valueFormat
 *   - "sillage-treemap"           ChartTreemapLeaf[]  [{ label, group, value }]; props: valueLabel, valueFormat, groupLabel
 *   - "sillage-map-departements"  ChartDepartement[]  [{ code, label, value }], `code` the INSEE département ("75",
 *                                 "2A", "971"), bubble area = value; props: valueLabel, valueFormat
 *   - "sillage-table"             ChartRow[]          the rows, props.columns names them (same as `table`)
 *
 * Wording rule, checked by `sillage check`: a pattern is a « signal à examiner », never a finding about a person or
 * an organisation; every chart says « ce que ce graphique ne dit pas ».
 *
 * Conventions
 * - Money (format "eur") is whole euros as numbers, excluding taxes when the source is DECP.
 * - Percentages (format "percent") are 0..100 with one decimal (20.4 = 20,4 %).
 * - Dates are ISO days. Labels, readings and limits are French, as displayed.
 * - Rows come sorted as the chart shows them; every sort is deterministic (two builds write the same bytes).
 */

export const CHARTS_VERSION = 1;

/** The renderer: a pod widget key, or a namespaced Sillage cell. */
export type ChartCellKey =
  | "chart-bar"
  | "chart-pie"
  | "chart-line"
  | "chart-area"
  | "chart-composed"
  | "chart-sankey"
  | "sillage-histogram"
  | "sillage-treemap"
  | "sillage-map-departements"
  | "sillage-table";

/** Themes of the gallery's filters (labels in ChartIndex.themes). */
export type ChartTheme =
  | "concurrence"
  | "transparence"
  | "seuils"
  | "avenants"
  | "acheteurs"
  | "accords-cadres"
  | "commande-publique"
  | "territoires"
  | "depense-publique"
  | "dette"
  | "aides";

/** How a value prints: text, a code (mono), euros, a percentage (0..100), a count, a number of days. */
export type ChartFormat = "text" | "code" | "eur" | "percent" | "count" | "days";

/** sources.yaml ids a chart can cite. */
export type ChartSourceId =
  | "decp"
  | "eurostat-cofog"
  | "ademe"
  | "de-minimis"
  | "jaune-assos"
  | "eu-tam"
  | "eu-fts"
  | "recherche-entreprises";

export type ChartCell = string | number | null;
/** One table row: column key -> value. */
export type ChartRow = Record<string, ChartCell>;

// ─── data shapes, one per cellKey (see the header) ───

export interface ChartCategory {
  label: string;
  value: number;
}

export interface ChartPoint {
  x: string;
  y: number;
}

export interface ChartComposedPoint {
  x: string;
  bar: number;
  line: number;
}

export interface ChartFlowNode {
  id: string;
  label: string;
}

export interface ChartFlowLink {
  source: string;
  target: string;
  value: number;
  /** true when the split between sectors is an estimate; absent otherwise. */
  estimated?: boolean;
}

export interface ChartFlow {
  nodes: ChartFlowNode[];
  links: ChartFlowLink[];
}

export interface ChartBin {
  label: string;
  /** One number per series key of props.series. */
  values: Record<string, number>;
}

export interface ChartTreemapLeaf {
  label: string;
  group: string;
  value: number;
}

export interface ChartDepartement {
  /** INSEE département code. */
  code: string;
  label: string;
  value: number;
}

export type ChartData =
  | ChartCategory[]
  | ChartPoint[]
  | ChartComposedPoint[]
  | ChartFlow
  | ChartBin[]
  | ChartTreemapLeaf[]
  | ChartDepartement[]
  | ChartRow[];

// ─── props ───

/** A reference band on the value axis (EU Single Market Scoreboard thresholds). */
export interface ChartBand {
  /** Lower bound, null = open. */
  from: number | null;
  /** Upper bound, null = open. */
  to: number | null;
  label: string;
  tone: "good" | "middle" | "bad";
}

/** A vertical line before a bin (a legal threshold on a histogram). */
export interface ChartMarker {
  /** The label of the bin the line sits before. */
  bin: string;
  label: string;
}

/** A stacked series of a histogram: its key in ChartBin.values and its legend. */
export interface ChartSeries {
  key: string;
  label: string;
}

export interface ChartColumn {
  key: string;
  label: string;
  format: ChartFormat;
}

/** Renderer options; each cellKey reads the ones listed in the header and ignores the others. */
export interface ChartProps {
  /** What `value` / `y` is ("Part avec une seule offre"). */
  valueLabel?: string;
  valueFormat?: ChartFormat;
  /** chart-line / chart-area / chart-composed: what `x` is ("Année"). */
  xLabel?: string;
  /** chart-bar: reference bands. */
  bands?: ChartBand[];
  /** chart-pie: a ring (donut) rather than a full pie. */
  donut?: boolean;
  /** chart-pie: labels always kept as their own slice, never folded into « Autres » (debt interest). */
  apart?: string[];
  /** sillage-histogram: the stacked series, bottom first. */
  series?: ChartSeries[];
  /** sillage-histogram: threshold lines. */
  markers?: ChartMarker[];
  /** sillage-treemap: what `group` is ("Fonction"). */
  groupLabel?: string;
  /** sillage-table: the columns of `data`. */
  columns?: ChartColumn[];
}

// ─── Sillage fields ───

/** Same shape as aggregates.ts `SourceRef`. */
export interface ChartSourceRef {
  source: ChartSourceId;
  label: string;
  publisher: string;
  /** Date of the data version used (the snapshot's source date), ISO day. */
  date: string;
  licence?: string;
  url?: string;
}

export interface ChartPeriod {
  from: string;
  to: string;
  /** "Contrats notifiés du 1er janvier 2024 au 29 octobre 2026". */
  label: string;
}

/** An organisation the chart names. Natural persons are never named. */
export interface ChartEntity {
  kind: "company" | "buyer";
  /** SIREN (company) or SIRET (buyer). */
  id: string;
  name: string;
}

/** Every row with every column, in display order: the chart as a table and as a CSV. */
export interface ChartTable {
  columns: ChartColumn[];
  rows: ChartRow[];
}

export interface Chart {
  // the cell
  cellKey: ChartCellKey;
  props: ChartProps;
  data: ChartData;
  /** Date of the data drawn (the latest source date), ISO day. */
  capturedAt: string;
  // Sillage
  /** Stable slug: the page is /graphiques/<id>. */
  id: string;
  /** The question, in French. */
  title: string;
  /** One neutral sentence: what the data shows, computed from it. */
  reading: string;
  /** Format of the plotted value. */
  unit: ChartFormat;
  sources: ChartSourceRef[];
  /** What the chart does not say, then its known gaps (« ce que ce graphique ne dit pas »). */
  limits: string[];
  tags: ChartTheme[];
  entities: ChartEntity[];
  period: ChartPeriod;
  /** A pattern worth questioning (« signal à examiner »), not a description of where money goes. */
  signal: boolean;
  /** Coverage in one sentence: who and what is counted, the fill rate when a field can be empty. */
  coverage: string;
  /** Number of observations behind the chart, and what they are (`nLabel`: "marchés", "acheteurs"...). */
  n: number;
  nLabel: string;
  /** Ids of related charts. */
  related: string[];
  table: ChartTable;
}

/** A gallery card: everything but the rows. */
export interface ChartIndexEntry {
  id: string;
  title: string;
  reading: string;
  cellKey: ChartCellKey;
  unit: ChartFormat;
  signal: boolean;
  tags: ChartTheme[];
  period: ChartPeriod;
  capturedAt: string;
  n: number;
  nLabel: string;
}

export interface ChartThemeInfo {
  id: ChartTheme;
  label: string;
}

/** charts/index.json: the catalogue, in gallery order. */
export interface ChartIndex {
  version: number;
  themes: ChartThemeInfo[];
  charts: ChartIndexEntry[];
}
