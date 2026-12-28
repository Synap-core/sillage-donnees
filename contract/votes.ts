/**
 * Sillage votes contract, v1 (2026-12-24): `votes.json` and its shards `votes/ballots-NNN.json`
 * (how each group of the National Assembly voted, ballot by ballot).
 *
 * Written by the collectors (`sillage votes`, src/sillage/votes.py); the site copies this file verbatim. Change both
 * sides together and bump `VOTES_VERSION`. The pydantic mirror is src/sillage/models_votes.py (tests/test_votes.py
 * fails when they drift). Own publish group `votes`: `votes.json` plus every shard, replaced together.
 *
 * Conventions
 * - Public ballots only (the votes by show of hands leave no record). One ballot, one kind.
 * - No deputy is named or exported: only counts per group. Titles have the authors' names removed.
 * - No score, no ranking, no left/right order: groups and pairs are in alphabetical order of their official name.
 * - Agreement between groups is a fact about ballots (same position), not about ideas.
 * - A missing value is null, never 0. A 0 is a real count of zero.
 * - Two groups with the same short name stay two groups (their ids differ); nothing is merged.
 * - `generatedAt` is the date of the newest input, so the same inputs give the same bytes.
 * - Labels and limits are French, as displayed. Each object stays under 1.5 MB (the site cannot cache more).
 */

import type { Coverage, PageSource } from "./pages";

export const VOTES_VERSION = 1;

/** text: the whole text. article: an article or a part of a text. amendment: amendment or sub-amendment. motion: motion (previous question, rejection, censure...). other: anything else (statement, adjournment request...). */
export type BallotKind = "text" | "article" | "amendment" | "motion" | "other";
export type BallotResult = "adopted" | "rejected";
export type Position = "for" | "against" | "abstention";
/** all: every ballot. texts: ballots on a whole text only. */
export type Scope = "all" | "texts";

/** [group id, for, against, abstention, not voting, position of the group]. The position is the option with the most votes inside the group; null when no vote was cast or two options tie. "Not voting" are members present who did not take part (the chair, ministers): absent members are in none of the four. */
export type GroupVote = [string, number, number, number, number, Position | null];

export interface Ballot {
  number: number;
  /** ISO day. */
  date: string;
  /** As published by the Assembly, with the names of deputies removed. */
  title: string;
  kind: BallotKind;
  /** A motion of censure (a subset of kind "motion"). */
  censure: boolean;
  result: BallotResult;
  url: string;
  /** Id of an entry of `subjects.items`: the legislative file the Assembly ties the ballot to. null: "non rattaché". */
  subject: string | null;
  total: { for: number; against: number; abstention: number; notVoting: number };
  /** null: the source gives no usable group reference for this ballot (see limits). */
  groups: GroupVote[] | null;
}

export interface SeatsAt {
  /** YYYY-MM. */
  month: string;
  /** Members of the group at the last ballot of the month. */
  seats: number;
  min: number;
  max: number;
}

export interface Group {
  /** Reference of the group in the Assembly's data (the same for the whole life of the group). */
  id: string;
  /** Official name. */
  name: string;
  shortName: string;
  /** Official first and last day of the group (null: still open). */
  from: string | null;
  to: string | null;
  firstBallot: string;
  lastBallot: string;
  /** Ballots with a breakdown for this group. */
  ballots: number;
  /** The unaffiliated members are not a political group: left out of the agreement table. */
  unaffiliated: boolean;
  seats: SeatsAt[];
}

export interface KindCount {
  kind: BallotKind;
  label: string;
  count: number;
}

export interface MonthCount {
  month: string;
  total: number;
  kinds: { kind: BallotKind; count: number }[];
}

export interface Shard {
  /** Served path, e.g. votes/ballots-001.json. */
  file: string;
  /** First and last ballot number and date. */
  fromNumber: number;
  toNumber: number;
  from: string;
  to: string;
  count: number;
}

export interface Ballots {
  total: number;
  censure: number;
  byKind: KindCount[];
  byMonth: MonthCount[];
  /** Ballots with a usable breakdown by group, out of all. */
  groupDetail: Coverage;
  /** Every whole-text ballot and every motion of censure, in full (they are also in the shards). */
  key: Ballot[];
  /** All the ballots, in order of number, in shards. */
  shards: Shard[];
}

export interface Subject {
  /** Reference of the legislative file in the Assembly's data. */
  id: string;
  label: string;
  ballots: number;
  /** Of which on a whole text. */
  texts: number;
}

export interface Subjects {
  /** Ballots the Assembly ties to a legislative file, out of all. */
  coverage: Coverage;
  /** "Non rattaché" ballots, by kind. */
  unlinked: KindCount[];
  /** In alphabetical order of label. */
  items: Subject[];
}

export interface PairAgreement {
  /** Group ids, in the order of `groups`. */
  a: string;
  b: string;
  /** Ballots where the two positions are the same. */
  same: number;
  /** Ballots where both groups have a position (not null). */
  both: number;
  /** same / both; null when both is 0 (the groups never sat together). */
  share: number | null;
}

export interface AgreementScope {
  scope: Scope;
  label: string;
  /** Ballots of the scope. */
  ballots: number;
  /** In the alphabetical order of the pair's group names. */
  pairs: PairAgreement[];
}

export interface GroupTurnout {
  group: string;
  /** Ballots counted (with a breakdown for this group). */
  ballots: number;
  /** Votes cast (for, against, abstention) and members' seats, summed over those ballots. */
  cast: number;
  seats: number;
  /** cast / seats. */
  share: number;
}

export interface TurnoutScope {
  scope: Scope;
  label: string;
  groups: GroupTurnout[];
}

export interface VotesPage {
  version: number;
  generatedAt: string;
  sources: PageSource[];
  /** First and last ballot date. */
  from: string;
  to: string;
  groups: Group[];
  ballots: Ballots;
  subjects: Subjects;
  agreement: AgreementScope[];
  turnout: TurnoutScope[];
  limits: string[];
}

export interface VotesShard {
  version: number;
  generatedAt: string;
  ballots: Ballot[];
}
