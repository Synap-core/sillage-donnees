/**
 * Sillage innovation-measures contract, v1 (2026-12-27): `innovation-mesures.json`, « est-ce que ça avance, à quelle
 * vitesse, et où est la France ? » (part Innovation).
 *
 * Written by the collectors (`sillage innovation`, src/sillage/innovation.py); the site copies the types verbatim. Change
 * both sides together and bump `INNOVATION_MESURES_VERSION`. The pydantic mirror is src/sillage/models_innovation.py
 * (tests/test_innovation.py fails when they drift). Published in its own group, `innovation-mesures`, under 1.5 MB.
 *
 * Conventions
 * - `domains` are the eight domains of the Innovation tree, in its order; `overall` holds the measures that belong to no
 *   one domain (research spending, patents, European funding). A domain with no sure measure has `measures: []` and
 *   says so in `missing`; `tried` lists what was looked at and why it was not kept (also written for a domain that has one).
 * - A measure is a yearly series: `years` is every year from the first to the last, `series[i].values` has one entry per
 *   year, `null` = the source has no value that year. `series[0]` is the main series (France, or the world when
 *   `scope` is `monde`); a second series, when there is one, is the reference (the European Union).
 * - Values are the source's, or a sum or a ratio of the source's (the measure's `limit` says which); never smoothed,
 *   filled or converted. `flags` keeps Eurostat's letters (`p` provisional, `e` estimated, `b` break in series...), or null.
 * - `speed` is computed by Sillage over the last five years of the main series (less if it is shorter): in percent per
 *   year for a `niveau` (an amount), in points per year for a `part` (a share). It says how fast, never whether it is good.
 * - `comparison` is France against the reference in the latest year both have a value.
 * - `source.date` is the source's own date (ISO day) when it says one: the data may be older than `fetchedAt`, the day
 *   the weekly run asked. The year of the latest value is `latest.year`.
 * - `meaning` and `limit` are written by hand, once, in plain French. Sillage does not judge, rank or forecast.
 */

export const INNOVATION_MESURES_VERSION = 1;

export interface InnovationSeries {
  /** `france`, `ue` or `monde`. */
  id: string;
  label: string;
  values: (number | null)[];
  flags: (string | null)[];
}

export interface InnovationLatest {
  year: number;
  value: number;
  /** The series the value is read from: the main one. */
  seriesId: string;
}

export interface InnovationSpeed {
  fromYear: number;
  toYear: number;
  /** `pourcent-par-an` (an amount) or `points-par-an` (a share). */
  kind: string;
  perYear: number;
}

export interface InnovationComparison {
  year: number;
  france: number;
  reference: number;
  referenceLabel: string;
}

export interface InnovationSource {
  /** Key of the source in sources.yaml. */
  id: string;
  /** The exact table, e.g. `Eurostat, nrg_bal_peh`. */
  label: string;
  publisher: string;
  url: string;
  licence: string;
  /** How often the source really changes, in its own words. */
  cadence: string;
  /** The source's own last update (ISO day), null when it gives none. */
  date: string | null;
  /** The day Sillage asked (ISO day). */
  fetchedAt: string;
}

export interface InnovationMeasure {
  id: string;
  title: string;
  /** The simple question the measure answers. */
  question: string;
  /** Short, as written next to a number: `%`, `$/W`. */
  unit: string;
  unitLabel: string;
  /** `niveau` (an amount) or `part` (a share). */
  kind: string;
  /** `france` or `monde`. */
  scope: string;
  years: number[];
  series: InnovationSeries[];
  latest: InnovationLatest;
  speed: InnovationSpeed | null;
  comparison: InnovationComparison | null;
  meaning: string;
  limit: string;
  source: InnovationSource;
}

export interface InnovationDomain {
  slug: string;
  title: string;
  measures: InnovationMeasure[];
  /** « Nous n'avons pas encore trouvé de mesure sûre. » when `measures` is empty, else null. */
  missing: string | null;
  tried: string[];
}

export interface InnovationCoverage {
  domains: number;
  domainsWithMeasure: number;
  measures: number;
  /** Values in all the series. */
  points: number;
}

export interface InnovationMesuresFile {
  version: number;
  generatedAt: string;
  domains: InnovationDomain[];
  overall: InnovationDomain;
  coverage: InnovationCoverage;
  limits: string[];
}
