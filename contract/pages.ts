/**
 * Sillage pages contract, v1 (2026-12-24): `radar.json` (public property) and `medias.json` (press coverage).
 *
 * Written by the collectors (`sillage pages`, src/sillage/pages.py); the site copies this file verbatim. Change both
 * sides together and bump `PAGES_VERSION`. The pydantic mirror is src/sillage/models_pages.py (tests/test_pages.py
 * fails when they drift).
 *
 * Conventions
 * - No natural person is named by Sillage. Press and fact-check titles are quotations of public headlines: they can.
 * - A missing value is null, never 0. A 0 is a real count of zero.
 * - `generatedAt` is the date of the newest input, so the same inputs give the same bytes.
 * - No score, no ranking of outlets or officials, no article text.
 * - Labels and limits are French, as displayed.
 */

export const PAGES_VERSION = 1;

export interface PageSource {
  id: string;
  label: string;
  publisher: string;
  /** Date of the data: the publisher's update date, else the day Sillage fetched it (ISO day). */
  date: string;
  url: string | null;
  licence: string | null;
}

/** « Known for `known` of `total` ». */
export interface Coverage {
  known: number;
  total: number;
}

export type DecisionKind = "sale" | "lease" | "rental" | "occupation" | "transfer" | "provision" | "exchange";
export type VoteResult = "unanimous" | "unanimous-of-votes-cast" | "majority";
export type Body = "ville" | "metropole";

export interface KindLabel {
  kind: DecisionKind;
  label: string;
  count: number;
}

export interface ResultCount {
  /** null: the source gives no result. */
  result: VoteResult | null;
  count: number;
}

export interface BodyCount {
  body: Body;
  label: string;
  count: number;
  /** First and last vote date of this body: the two sources do not start the same year. */
  from: string;
  to: string;
}

export interface DecisionYear {
  year: number;
  total: number;
  /** Only the kinds present that year. */
  kinds: { kind: DecisionKind; count: number }[];
  /** False when a body's data starts or stops during the year, or has not started yet. */
  complete: boolean;
}

export interface DecisionRow {
  date: string;
  /** null: the title may name or point to a person (see `masked`); read it at `url`. */
  object: string | null;
  kind: DecisionKind;
  body: Body;
  result: VoteResult | null;
  url: string | null;
}

export interface Decisions {
  sources: PageSource[];
  from: string;
  to: string;
  total: number;
  /** Rows about property by their title, left out of `total`. */
  excluded: { loanGuarantees: number; withdrawnFromAgenda: number; withoutVoteDate: number };
  /** Rows with `object: null`, by reason: it may name a person, or it names a property company (SCI, société civile). */
  masked: { person: number; propertyCompany: number };
  byBody: BodyCount[];
  byKind: KindLabel[];
  byYear: DecisionYear[];
  votes: ResultCount[];
  coverage: {
    voteResult: Coverage;
    /** The free text says how a political group voted (abstention, vote against). Its absence proves nothing. */
    groupPositions: Coverage;
    /** The free text says an elected official did not take part in the vote. Its absence proves nothing. */
    nonParticipation: Coverage;
    object: Coverage;
    link: Coverage;
  };
  limits: string[];
  rows: DecisionRow[];
}

export type OwnerKind =
  | "commune" | "intercommunalite" | "departement" | "region" | "etat" | "action-sociale" | "secours" | "hopital"
  | "consulaire" | "etablissement-industriel-commercial" | "autre-public";

export interface HoldingLine {
  ownerKind: OwnerKind;
  label: string;
  /** Premises (locaux), not parcels of bare land. */
  premises: number;
  owners: number;
  parcels: number;
}

export interface Holdings {
  sources: PageSource[];
  /** Situation date of the land files. */
  asOf: string;
  commune: string;
  premises: number;
  byKind: HoldingLine[];
  /** Premises counted here out of all premises of legal persons in the file. */
  coverage: Coverage;
  excluded: { noValidSiren: number; individual: number; notPublicBody: number; otherRight: number };
  limits: string[];
}

export interface RadarPage {
  version: number;
  generatedAt: string;
  city: string;
  decisions: Decisions;
  holdings: Holdings;
}

/**
 * May the outlet's titles be read? Only `ouvert` is read. `ecarte`: it reserves text and data mining, forbids robots or its
 * server refuses. `a-demander`: doubtful. `sans-archive`: robots.txt does not clearly say yes. One source: panel.yaml.
 */
export type Access = "ouvert" | "ecarte" | "a-demander" | "sans-archive";

export interface PanelOutlet {
  name: string;
  type: string;
}

export interface TopicArticle {
  title: string;
  outlet: string;
  /** null: the feed gives no date. */
  published: string | null;
  url: string;
}

export interface Topic {
  id: string;
  /** Outlets of the panel with an article on it. */
  outletCount: number;
  articleCount: number;
  first: string | null;
  last: string | null;
  /** The first article of each outlet. */
  articles: TopicArticle[];
}

export interface Topics {
  sources: PageSource[];
  method: string;
  windowDays: number;
  from: string;
  to: string;
  minOutlets: number;
  /** Topics found in the window; `items` holds the most recent ones. */
  total: number;
  coverage: { datedArticles: Coverage };
  items: Topic[];
  /** false: too few outlets allow reading, the topics are not computed (`items` empty, `total` 0 means « not computed », never « none »).
   * Added without a version bump: absent in the files of before, where it reads as true. */
  published?: boolean;
  /** French sentence saying why they are not published, else null. */
  note?: string | null;
}

export interface SpreadBucket {
  label: string;
  minOutlets: number;
  maxOutlets: number | null;
  topics: number;
  articles: number;
}

export interface Spread {
  sources: PageSource[];
  articles: number;
  /** The first bucket (one outlet) counts each article the method grouped with no other outlet's. Empty when `topics.published` is false. */
  buckets: SpreadBucket[];
  limits: string[];
}

export type OwnerType = "personne-ou-famille" | "etat" | "association-ou-fondation" | "autre-organisation" | "non-renseigne";

export interface OwnerTypeCount {
  type: OwnerType;
  label: string;
  /** Outlets with at least one final owner of this type. An outlet can count in several types. */
  outlets: number;
}

export interface Ownership {
  sources: PageSource[];
  outlets: number;
  coverage: { owner: Coverage };
  /** Outlets with final owners of two types or more. */
  severalTypes: number;
  byOwnerType: OwnerTypeCount[];
  byMediaType: { mediaType: string; label: string; outlets: number; byOwnerType: OwnerTypeCount[] }[];
  limits: string[];
}

/** Topics listed in `topics.items` where the outlet has an article. */
export interface WeekTopics {
  covered: number;
  /** The listed topics (`topics.items.length`). */
  total: number;
}

export interface LatestArticle {
  title: string;
  url: string;
  published: string;
}

export interface SectionCount {
  label: string;
  articles: number;
}

export interface OutletSections {
  /** Empty when `enough` is false: a breakdown of a minority of the articles would mislead. Alphabetical. */
  items: SectionCount[];
  /** Articles whose section matches none of the plain categories (src/sillage/medias/rubriques.py). */
  unclassified: number;
  /** Classified articles / articles; null when there is none. */
  share: number | null;
  /** share >= 0.5. */
  enough: boolean;
  /** French sentence saying why there is no breakdown, else null. */
  note: string | null;
}

export interface OutletLink {
  /** Another outlet's `slug`. */
  slug: string;
  /** Listed topics both have. */
  topics: number;
}

export type OutletOwnerType = OwnerType | "plusieurs";

export interface MediaOutlet {
  /** The panel id: stable. */
  slug: string;
  name: string;
  type: string;
  site: string;
  /** Articles read in the window (a short feed gives few: show it next to any count). */
  articles: number;
  /** Of which dated by the feed. */
  dated: number;
  /** Absent unless `outletsInfo.coverage.checked`: the topic matcher has not been measured. */
  weekTopics?: WeekTopics;
  /** Ids of those topics. Absent unless checked. */
  topicIds?: string[];
  /** Oldest dated article read: the count covers the days from there to `topics.to`. null: none dated. */
  firstArticle: string | null;
  /** The 10 most recent dated articles at most, ties by title. */
  latest: LatestArticle[];
  sections: OutletSections;
  /** Five at most, by shared topics then slug: never a ranking of value. Absent unless checked. */
  sharesTopicsWith?: OutletLink[];
  /** Type only, never a name. null: no line of the ownership source has this exact normalised name. */
  ownerType: OutletOwnerType | null;
  /** Any other value than `ouvert`: nothing is read, `articles` is 0 and `latest` empty. Absent in the files of before 28 Dec 2026. */
  access?: Access | null;
  /** The reason, in French, and the day it was checked by hand. */
  accessWhy?: string | null;
  accessChecked?: string | null;
}

export interface OutletsCoverage {
  /** true only once the topic matcher was measured against a hand-checked sample; until then the per-outlet topic
   * fields (weekTopics, topicIds, sharesTopicsWith) are NOT in the file: a missing topic would read as a zero. */
  checked: boolean;
  /** Measures of the matcher: null while `checked` is false, all three set when true. */
  precision: number | null;
  recall: number | null;
  /** Size of the checked sample. */
  sample: number | null;
  /** The matcher, e.g. "title-words-v1". */
  method: string;
}

export interface OutletsInfo {
  coverage: OutletsCoverage;
  /** Outlets with `ownerType` null. */
  ownerUnmatched: number;
  limits: string[];
}

export interface FactCheck {
  title: string;
  publisher: string;
  date: string;
  url: string;
}

export interface FactChecks {
  sources: PageSource[];
  total: number;
  limits: string[];
  items: FactCheck[];
}

export interface MediasPage {
  version: number;
  generatedAt: string;
  panel: {
    size: number;
    /** Panel outlets with at least one article in the window, out of the outlets that may be read. */
    coverage: Coverage;
    outlets: PanelOutlet[];
  };
  topics: Topics;
  spread: Spread;
  /** null: no snapshot of the ownership source. */
  ownership: Ownership | null;
  factChecks: FactChecks;
  /** Added without a version bump (the site refuses any other version than its own): optional, the files of before have none. Alphabetical, one per panel outlet. */
  outlets?: MediaOutlet[] | null;
  outletsInfo?: OutletsInfo | null;
}
