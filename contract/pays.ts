/**
 * Sillage pays contract, v1 (2026-12-24): `pays.json`, « le pays en quelques chiffres » (page Économie).
 *
 * Written by the collectors (`sillage pays`, src/sillage/pays.py); the site copies this file verbatim. Change both
 * sides together and bump `PAYS_VERSION`. The pydantic mirror is src/sillage/models_pays.py (tests/test_pays.py fails
 * when they drift). Published in its own group, `pays` (`sillage publish --only pays`), under 1.5 MB.
 *
 * Conventions
 * - Ten official Eurostat series; for each, France, Germany, Italy, Spain, the Netherlands and the EU aggregate
 *   `EU27_2020` (the European Union of 27 members, as Eurostat publishes it), from the first published period to the last.
 * - Values are as Eurostat publishes them, never rounded, filled, smoothed or converted. A value Eurostat does not
 *   publish is `null` (inside a series, the period stays in the list); a country with no value at all has `latest: null`.
 * - Eurostat's flags are kept as letters (`flags` says what each one means): `p` provisional, `e` estimated, `b` break in
 *   series... A flag is `null` when Eurostat gives none. Two letters can be joined (`bp`).
 * - Sillage does not judge: `goodDirection` is always null, nothing is ranked, no interpretation, no forecast.
 * - Labels, questions, definitions and limits are French, as displayed.
 */

export const PAYS_VERSION = 1;

export type Frequency = "mensuelle" | "trimestrielle" | "annuelle";

export interface PaysCountry {
  /** Eurostat geo code: FR, DE, IT, ES, NL, or EU27_2020. */
  code: string;
  name: string;
}

export interface PaysFlag {
  /** One Eurostat flag letter. */
  code: string;
  label: string;
}

/** `[period, value, flag]`. Period: `2025`, `2025-Q3` or `2025-09`. */
export type PaysPoint = [string, number | null, string | null];

export interface PaysValue {
  period: string;
  value: number;
  flag: string | null;
}

export interface PaysSource {
  /** Eurostat dataset code, e.g. `une_rt_m`. */
  dataset: string;
  label: string;
  /** The dataset's own last update (ISO day). */
  date: string;
  licence: string;
  url: string;
}

export interface PaysIndicator {
  /** Stable key: `croissance`, `chomage`, `emploi`, `inflation`, `revenu`, `logement`, `dette`, `deficit`, `pauvrete`, `compte-courant`. */
  id: string;
  /** The question a reader asks, in plain French. */
  question: string;
  /** What the figure is, in one sentence. */
  definition: string;
  /** Unit of every value: `%`, `% de la population active`, `indice (2008 = 100)`... */
  unit: string;
  /** Always null: Sillage does not say whether a rise is good or bad. */
  goodDirection: null;
  frequency: Frequency;
  /** Last published value of each country (null for a country with none). Key: country code. */
  latest: Record<string, PaysValue | null>;
  /** The value of the same period one year earlier (null when Eurostat publishes none). Key: country code. */
  previousYear: Record<string, PaysValue | null>;
  /** The whole history of each country, one point per period from its first to its last published value. */
  series: Record<string, PaysPoint[]>;
  source: PaysSource;
  /** What the figure does not say, and where countries are not comparable. */
  limits: string[];
}

export interface PaysCoverage {
  indicators: number;
  /** Series with at least one value. */
  series: number;
  /** Published values (not the null ones). */
  points: number;
}

export interface PaysFile {
  version: number;
  /** Date of the newest dataset update used (ISO instant, `Z`): the same inputs give the same bytes. */
  generatedAt: string;
  countries: PaysCountry[];
  flags: PaysFlag[];
  coverage: PaysCoverage;
  indicators: PaysIndicator[];
}
