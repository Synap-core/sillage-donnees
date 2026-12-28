/**
 * Sillage public-spending contract, v1 (2026-11-03): `public-spending.json`, where ALL public money goes.
 *
 * Kept apart from aggregates.ts (its own version) so it can change without touching the other files.
 * The collectors (src/sillage/aggregates/public_spending.py) WRITE it; the site reads it through
 * `lib/data/public-spending.ts`, a verbatim copy of this file. Change both sides together and bump
 * `PUBLIC_SPENDING_VERSION`. The pydantic mirror is src/sillage/models_public_spending.py
 * (tests/test_public_spending.py fails when they drift).
 *
 * Scope: general government (administrations publiques, S13): État, organismes divers d'administration centrale,
 * collectivités locales, sécurité sociale. Consolidated: a transfer between administrations counts once.
 * Conventions
 * - Amounts are whole euros as numbers. `pctGdp` is a percentage as published (57.3 = 57,3 % du PIB), or null.
 * - `per1000` is euros per 1 000 € of the year's total expenditure, an integer computed by Sillage. Each list
 *   adds up exactly: functions to 1 000, natures to 1 000, a function's groups to that function's `per1000`
 *   (largest-remainder rounding), so the receipt the site prints always totals 1 000 €.
 * - Labels and notes are French, as displayed.
 */

export const PUBLIC_SPENDING_VERSION = 1;

/** Same shape as aggregates.ts `SourceRef` (structurally assignable to it). */
export interface SpendingSourceRef {
  source: "eurostat-cofog";
  label: string;
  publisher: string;
  /** Date of the data version used (the dataset's last update), ISO day. */
  date: string;
  licence?: string;
  url?: string;
}

/** A line of the receipt: a COFOG function ("GF10"), group ("GF1002") or an economic nature ("D1"). */
export interface SpendingCategory {
  code: string;
  /** Short label for the receipt: "Protection sociale". */
  label: string;
  /** Label in the nomenclature, as published: "Protection sociale" (CFAP), "Rémunération des salariés" (SEC 2010). */
  official: string;
  /** One plain sentence: what is inside. */
  note: string;
  /** Source codes summed into this line (a nature can group several transactions: ["D62", "D632"]). */
  parts: string[];
}

export interface SpendingLine {
  code: string;
  amount: number;
  per1000: number;
  /** Share of GDP as published (23.7 = 23,7 %), null when Eurostat publishes none. */
  pctGdp: number | null;
  /** Functions only: the COFOG groups (level 2), sorted by amount desc; per1000 of the year's TOTAL. */
  groups?: SpendingLine[];
}

export interface SpendingYear {
  year: number;
  /** Total general government expenditure (TE), euros. */
  total: number;
  pctGdp: number | null;
  /** Eurostat marks the year provisional ("p"): it may be revised. */
  provisional: boolean;
  /** 11 lines, sorted by amount desc: the 10 COFOG functions, with debt interest (GF0107) taken out of GF01 as its own line ("GF01" = general services without it). */
  functions: SpendingLine[];
  /** The same total by economic nature, sorted by amount desc. */
  natures: SpendingLine[];
}

export interface SpendingCategories {
  functions: SpendingCategory[];
  natures: SpendingCategory[];
  groups: SpendingCategory[];
}

export interface PublicSpending {
  version: number;
  /** What is covered, one French sentence. */
  scope: string;
  /** Years available, ascending; `latest` is the last one. */
  years: number[];
  latest: number;
  categories: SpendingCategories;
  /** One entry per year, ascending. */
  series: SpendingYear[];
  /** Known limits and conventions, French sentences (sources.yaml `limits`). */
  notes: string[];
  source: SpendingSourceRef;
}
