/**
 * Sillage communes contract, v1 (2026-12-25): `communes.json`, `communes/index.json`, `communes/<department>.json`,
 * « les comptes de ma commune » (part Économie).
 *
 * Written by the collectors (`sillage communes`, src/sillage/communes.py); the site copies the types verbatim. Change
 * both sides together and bump `COMMUNES_VERSION`. The pydantic mirror is src/sillage/models_communes.py
 * (tests/test_communes.py fails when they drift). Published in its own group, `communes`; each file is under 1.5 MB.
 *
 * Conventions
 * - Amounts are the source's (OFGL, consolidated accounts), rounded to the euro. A negative amount is kept as published.
 * - Every series has one entry per year of `years`; `null` = the source has no account for that year.
 * - Communes are those of 2025. Before a merger, the former communes are added up and the year is in `mergedYears`.
 * - Per-inhabitant figures are not written: divide by `population` of the same year (0 in six villages destroyed in 1916).
 * - Medians are computed by Sillage, over the communes of the same size, for the last year. Nothing is ranked or scored.
 */

export const COMMUNES_VERSION = 1;

export interface CommunesIndicator {
  /** `depenses`, `recettes`, `fonctionnement`, `recettes-fonctionnement`, `personnel`, `equipement`, `impots`, `etat`, `dette`. */
  id: string;
  label: string;
  definition: string;
  /** The name the source gives this amount. */
  sourceName: string;
}

export interface CommunesStratum {
  /** The source's own size class, "0" to "10". */
  code: string;
  label: string;
  /** Communes counted in the medians: those with inhabitants and an account for the last year. */
  communes: number;
  /** By indicator id: median, in euros per inhabitant, last year. */
  medians: Record<string, number | null>;
}

export interface CommunesDepartment {
  code: string;
  name: string;
  communes: number;
  /** Path of its file, e.g. `communes/33.json`. */
  file: string;
}

export interface CommunesSource {
  label: string;
  publisher: string;
  /** The table's own last update (ISO day). */
  date: string;
  licence: string;
  url: string;
}

export interface CommunesCoverage {
  communes: number;
  /** Amounts written in all the department files. */
  values: number;
  /** Communes with an account, for each year of `years`. */
  byYear: number[];
}

/** `communes.json` */
export interface CommunesFile {
  version: number;
  generatedAt: string;
  years: number[];
  indicators: CommunesIndicator[];
  /** By indicator id: the sum over all communes, for each year. */
  national: Record<string, number[]>;
  strata: CommunesStratum[];
  departments: CommunesDepartment[];
  /** Path of the search list: `[INSEE code, name, department code][]`, by name. */
  index: string;
  coverage: CommunesCoverage;
  source: CommunesSource;
  limits: string[];
}

export interface CommuneGroup {
  siren: string;
  name: string;
}

export interface Commune {
  name: string;
  siren: string;
  /** Its intercommunality in 2025. */
  group: CommuneGroup | null;
  stratum: string;
  population: (number | null)[];
  /** By indicator id. */
  values: Record<string, (number | null)[]>;
  /** Years for which several former communes are added up. */
  mergedYears: number[];
}

/** `communes/<department>.json`, communes by INSEE code. */
export interface CommunesShard {
  department: string;
  communes: Record<string, Commune>;
}
