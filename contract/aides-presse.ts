/**
 * Sillage « aides à la presse » contract, v1 (2026-12-24): `aides-presse.json`.
 *
 * Written by the collectors (`sillage aides-presse`, src/sillage/aides_presse.py); the site copies this file verbatim.
 * Change both sides together and bump `AIDES_PRESSE_VERSION`. The pydantic mirror is src/sillage/models_aides.py
 * (tests/test_aides_presse.py fails when they drift). `PageSource` and `Coverage` are those of `pages.ts`.
 *
 * Conventions
 * - Amounts in euros as published by the Ministry of Culture (no inflation, no conversion). Years are calendar years.
 * - No natural person is named: a title or group whose name could name one is not published (`name`/`group` null, the
 *   group not listed), its amounts stay in the totals. Press titles are quoted as the source writes them.
 * - A missing value is null, never 0. A 0 is a real zero. No score, no ranking: titles and groups are sorted by name.
 * - `perCopy` is computed by Sillage (total aid of the year / yearly circulation), only where both exist and the
 *   circulation is not zero. It is not the cost of a copy: see `limits`.
 * - `generatedAt` is the date of the newest input, so the same inputs give the same bytes.
 * - Labels and limits are French, as displayed.
 */

import type { Coverage, PageSource } from "./pages";

export const AIDES_PRESSE_VERSION = 1;

export type AidKind =
  | "pluralism"
  | "carried-copy"
  | "posted-copy"
  | "fsdp"
  | "fseip"
  | "distribution"
  | "paper-exceptional"
  | "social-modernisation"
  | "publishers-exceptional"
  | "overseas-exceptional";

/** Where a group's yearly total comes from: the Ministry's group file, or the sum of title rows naming the group. */
export type GroupOrigin = "groupes" | "titres";

export interface KindInfo {
  kind: AidKind;
  label: string;
  /** True for the lines the source counts as « aides directes ». */
  direct: boolean;
  /** Years in which at least one title has an amount of this kind: the scope of the aids changes over the years. */
  years: number[];
}

export interface KindAmount {
  kind: AidKind;
  amount: number;
}

export interface TitleYear {
  year: number;
  /** Total of the aids of the year, as published (`Total des aides individuelles`). */
  total: number;
  /** Split by kind, only the kinds with an amount; their sum is `total` (to the euro). */
  kinds: KindAmount[];
  /** Group of the title as published that year; null when none or withheld. */
  group: string | null;
  /** Yearly circulation in copies; null when the source gives none. */
  circulation: number | null;
  /** total / circulation, rounded to 6 decimals; null unless both exist and the circulation is above zero. */
  perCopy: number | null;
}

export interface Title {
  /** The source's identifier (`identifiant`), stable across years. */
  id: string;
  /** Name as published in the latest year the title appears; null when withheld. */
  name: string | null;
  /** Other spellings the source used for the same identifier. */
  otherNames: string[];
  /** Slug of the followed outlet (medias panel) with the same normalised name, or an alias listed in `outlets`. */
  outletSlug: string | null;
  years: TitleYear[];
}

export interface GroupYear {
  year: number;
  total: number;
  /** Number of title rows added up; null when the total is the Ministry's own group line. */
  titles: number | null;
  origin: GroupOrigin;
}

export interface Group {
  name: string;
  years: GroupYear[];
}

export interface NationalYear {
  year: number;
  /** Title rows of the year. */
  titles: number;
  /** Sum of the rows' total aid. */
  total: number;
  /** Sum of the rows' amounts by kind. */
  kindsSum: number;
  /** total - kindsSum: only the euro rounding of the source. */
  difference: number;
}

/** A figure the source states for a year, next to the sum of its own rows. */
export interface StatedFigure {
  year: number;
  label: string;
  stated: number;
  /** Sum of the rows' total aid of that year. */
  rows: number;
  /** stated - rows: said, not explained or corrected. */
  difference: number;
}

export interface OutletAlias {
  slug: string;
  /** The title name as the source writes it. */
  title: string;
  why: string;
}

export interface OutletMatch {
  /** Followed outlets (medias panel). */
  panel: number;
  matched: number;
  /** Slugs of the outlets with no title. A missing title is not proof of no aid. */
  unmatched: string[];
  aliases: OutletAlias[];
}

export interface AidesCounts {
  titleRows: number;
  titles: number;
  groupRows: number;
  /** Groups listed. */
  groups: number;
  /** Titles whose name is withheld (could name a person) and group labels withheld. */
  withheldTitles: number;
  withheldGroups: number;
}

export interface AidesPresse {
  version: number;
  generatedAt: string;
  /** Years with at least one title row, ascending. */
  years: number[];
  latestYear: number;
  sources: PageSource[];
  kinds: KindInfo[];
  counts: AidesCounts;
  national: NationalYear[];
  stated: StatedFigure[];
  outlets: OutletMatch;
  /** Titles with a circulation: for how many title-years `perCopy` exists. */
  perCopy: Coverage;
  limits: string[];
  titles: Title[];
  groups: Group[];
}
