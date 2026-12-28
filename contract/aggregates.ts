/**
 * Sillage aggregates contract, v4 (2026-11-03; v2 adds Company.aids.byKind; v3 adds Company.history, the
 * company's figures year by year, AidRow.year, AGORA activities of every year, and `lobbying` for every
 * company: `registered: false` when no organisation is registered under its SIREN; v4 adds two EU aid sources,
 * State aid from the Commission's transparency register (TAM, kind "aide-etat") and EU grants in direct
 * management (FTS, kind "subvention-ue"), and the NATURE of every aid amount (AidNature): amounts of two natures
 * are never added together. v4 changes `Company.aids.total` to the "montant-attribue" rows only, gives `byKind`
 * one entry per kind AND nature, and adds `aids.byNature`, `AidRow.nature`, `AidRow.range`, `AidRow.alsoIn`,
 * `YearAid.nature`. Every v3 field is kept).
 *
 * The collectors (Python, this repo) WRITE these JSON files to `out/aggregates/`;
 * the site READS them from `data/` (a copy). Both sides must match
 * this file exactly. Change it only together with both sides, and bump
 * `CONTRACT_VERSION`.
 *
 * Conventions
 * - Amounts are euros as numbers (not cents, not strings). `null` = unknown.
 * - Dates are ISO strings: "2026-10-29" (day) or full ISO timestamps for generatedAt.
 * - Every displayed figure must be traceable to a `SourceRef` (the site's
 *   SourceStamp renders it). A figure Sillage computed carries quality "estimate".
 * - Labels are French, as displayed.
 * - Files stay small: the site bundles them. Lists are capped where noted.
 */

export const CONTRACT_VERSION = 4;

/** Ids of the sources in meta.json `sources[]`. */
export type SourceId =
  | "decp"            // DECP tabular (Colin Maudry, data.gouv dataset 608c055b35eb4e6ee20eb325)
  | "de-minimis"      // aides_minimis, data.economie.gouv.fr
  | "ademe"           // ADEME aides financières
  | "jaune-assos"     // PLF 2025 jaune « associations »
  | "agora"           // HATVP AGORA register
  | "an-amendements"  // Assemblée nationale, amendements
  | "an-scrutins"     // Assemblée nationale, scrutins
  | "plf-destination" // plf25-depenses-2025-selon-destination
  | "budget-vert"     // plf-2026-budget-vert
  | "smb"             // situation mensuelle budgétaire
  | "recherche-entreprises" // annuaire des entreprises API (names, NAF, city)
  | "eurostat-cofog"  // Eurostat gov_10a_exp, all public spending by function (public-spending.ts)
  | "eu-tam"          // v4: EU State aid Transparency Award Module (TAM), queried per SIREN
  | "eu-fts";         // v4: EU Financial Transparency System (FTS), France rows of the yearly files

/** How far an amount can be trusted. Mirrors the QualityFlag component. */
export type Quality =
  | "declared"   // as published by the buyer/organisation (default)
  | "verified"   // same amount found in a second official source
  | "ceiling"    // framework-agreement maximum: shown, EXCLUDED from totals
  | "aberrant"   // impossible value (>= 1e9 €, all-9 placeholders, <= 0): shown struck, EXCLUDED
  | "estimate";  // computed by Sillage (method on /methode)

/** What a SourceStamp shows under a figure. */
export interface SourceRef {
  source: SourceId;
  /** Human label, e.g. "Scrutin public n° 9142" or "DECP consolidées". */
  label: string;
  publisher: string;      // "data.gouv.fr", "Assemblée nationale", "HATVP"...
  /** Date of the data version used (source's last update), ISO day. */
  date: string;
  licence?: string;       // "Licence Ouverte 2.0"
  url?: string;           // deep link to the row/vote/dataset when it exists
}

/** A declared amount kept in the totals but shown with a flag; `code` is stable, `label` is the French sentence. */
export interface Doubt {
  code: "atypique-consolidation" | "concession" | "montant-eleve" | string;
  label: string;
}

/** The official notice (BOAMP) read for a contract, when known. */
export interface Notice {
  id: string;             // "25-48607"
  url: string;            // https://www.boamp.fr/pages/avis/?q=idweb:25-48607
}

/** One flagged contract carries most of a company's total: « montant élevé, 1 seul contrat, à vérifier ». */
export interface CompanyDoubt {
  label: string;
  contractId: string;
  share: number;          // 0..1, the contract's share of the company's declared total
  code: string;           // the contract's Doubt code
  notice?: Notice;
}

/** A euro amount with its flag. */
export interface Amount {
  value: number | null;
  quality: Quality;
}

// ─── meta.json ──────────────────────────────────────────────────────────────

export interface SourceMeta {
  id: SourceId;
  name: string;           // "Contrats publics (DECP, format tabulaire)"
  publisher: string;
  url: string;            // dataset landing page
  licence: string;
  cadence: string;        // "Jours ouvrés", "Quotidienne", "Annuelle"...
  lastUpdated: string;    // source's own last-modified, ISO day
  collectedAt: string;    // when our collector fetched it, ISO timestamp
  rows: number;           // rows in the raw snapshot
  rowsUsed: number;       // rows after dedupe/filters
  sha256: string;         // of the raw snapshot file
  limits: string[];       // known flaws, French sentences
}

export interface QualityCount {
  quality: Quality;
  rows: number;
  amount: number;         // sum of the flagged rows' declared amounts (aberrant: capped/omitted, see note)
  note?: string;
}

export interface Meta {
  contractVersion: number;
  generatedAt: string;
  sources: SourceMeta[];
  /** DECP quality breakdown, for /methode. */
  decpQuality: QualityCount[];
  /** Companies with a page (scope rule, French sentence). */
  scope: { companies: number; rule: string };
}

// ─── home.json ──────────────────────────────────────────────────────────────

export interface Stat {
  label: string;
  value: number;
  unit: "€" | "contrats" | "entreprises" | "aides" | "amendements" | "scrutins" | "organisations" | string;
  quality: Quality;
  note?: string;
  source: SourceRef;
}

export interface Home {
  /** 3-4 headline stats for the hero. */
  stats: Stat[];
  /** Top recipients of public contracts over the window, capped at 10. */
  topCompanies: Array<{ siren: string; name: string; total: number; contracts: number; doubt?: CompanyDoubt }>;
  /** Top buyers by amount awarded, capped at 10 (one row per establishment, SIRET). */
  topBuyers: Array<{ siret: string; name: string; total: number; contracts: number }>;
  /** The same ranking by legal entity (SIREN): establishments added, each one kept. Capped at 10. */
  topBuyersBySiren?: Array<{
    siren: string; name: string; total: number; contracts: number;
    establishments: Array<{ siret: string; name: string; total: number; contracts: number }>;
  }>;
  window: { from: string; to: string }; // notification dates covered, ISO days
  source: SourceRef;
}

// ─── budget.json ────────────────────────────────────────────────────────────

export interface Programme { code: string; name: string; cp: number; ae: number }
export interface Mission { code: string; name: string; cp: number; ae: number; programmes: Programme[] }

export interface Budget {
  year: number;                 // 2025
  stage: "PLF";                 // projet de loi de finances (not execution)
  /** CP by budget type, Md€ not used: euros. BG, CCF (comptes de concours financiers), CAS, BA. */
  byBudgetType: Array<{ code: "BG" | "CCF" | "CAS" | "BA" | string; label: string; cp: number }>;
  /** Budget général missions, sorted by cp desc. */
  missions: Mission[];
  totalCpBG: number;
  source: SourceRef;
  /** Green budget (PLF 2026): CP by environmental rating. */
  green?: {
    year: number;
    byRating: Array<{ rating: string; label: string; cp: number }>; // "favorable", "defavorable", "mixte", "neutre"...
    source: SourceRef;
  };
  /** SMB monthly series (execution), latest months. */
  execution?: {
    asOf: string;               // ISO day of the latest month
    series: Array<{ id: string; label: string; unit: "€"; points: Array<{ month: string; value: number }> }>;
    source: SourceRef;
  };
}

// ─── plf2027.json ───────────────────────────────────────────────────────────

export type AmendmentSort = "adopte" | "rejete" | "retire" | "tombe" | "non-soutenu" | "en-attente";

export interface Amendment {
  number: string;               // "I-3945"
  article: string;              // "Après l'art. 15"
  title: string;                // plain-language summary (from the exposé sommaire, <= 160 chars)
  author: string;
  group: string;                // "GDR", "EPR", "LFI"... (from the AN organe ref, never guessed)
  sort: AmendmentSort;
  votes?: { pour: number; contre: number; abstention: number };
  scrutin?: number;
  date?: string;
  url: string;                  // assemblee-nationale.fr amendment page
  source: SourceRef;
}

export interface Plf2027 {
  bill: { number: number; title: string; url: string };
  timeline: Array<{ date: string; label: string; current?: boolean }>;
  counts: { amendments: number; publicVotes: number; adopted: number; asOf: string };
  /** Themes are keyword buckets over the amendment's dispositif/exposé; an amendment may be in one theme only. */
  themes: Array<{ id: string; label: string; amendments: Amendment[] }>; // each capped at 40, adopted+voted first
  lobbying: {
    year: number;               // 2025: last published year
    activities: number;
    organisations: number;
    topic: string;              // "crédit d'impôt recherche ou innovation"
    topOrganisations: Array<{ id: string; name: string; activities: number }>; // capped at 15
    source: SourceRef;
  };
  sources: { amendements: SourceRef; scrutins: SourceRef };
}

// ─── companies/index.json and companies/<siren>.json ───────────────────────

export interface CompanyIndexRow {
  siren: string;
  name: string;
  city?: string;
  total: number;                // declared contracts total, flagged rows excluded
  contracts: number;
  aids: number;                 // count of aid/grant rows
  doubt?: CompanyDoubt;         // one flagged contract carries most of the total
}
export type CompanyIndex = CompanyIndexRow[]; // the companies in scope, sorted by total desc

export interface ContractRow {
  id: string;                   // DECP id
  buyer: { siret: string; name: string };
  object: string;               // objet, <= 200 chars
  cpv?: string;
  procedure?: string;
  nature?: string;              // "Marché", "Accord-cadre"...
  notifiedAt?: string;
  amount: Amount;
  offers?: number;              // offresRecues
  doubt?: Doubt;                // kept in the totals, shown with a flag
  notice?: Notice;              // the official notice, when one was read
  source: SourceRef;            // url = data.gouv dataset
}

/** Where an aid row comes from. */
export type AidKind =
  | "de-minimis"              // registre des aides de minimis
  | "ademe"                   // aides financières de l'ADEME
  | "subvention-association"  // jaune « associations » (PLF 2025, subsidies paid in 2023)
  | "aide-etat"               // v4: State aid in the Commission's transparency register (TAM)
  | "subvention-ue";          // v4: EU grant in direct management (FTS: Horizon, Erasmus+, LIFE...)

/**
 * v4: what an aid amount measures. Two amounts of different natures are NEVER added together: every total of
 * this contract is per nature (`aids.total` is "montant-attribue" only).
 */
export type AidNature =
  | "montant-attribue"        // « Montant attribué » : a grant, the amount awarded (ADEME, jaune, TAM grants, FTS)
  | "equivalent-subvention"   // « Équivalent-subvention » : loan, repayable advance, guarantee, equity (TAM aid element)
  | "avantage-fiscal"         // « Avantage fiscal » : tax advantage; often a RANGE (AidRow.range), a range is never summed
  | "esb-minimis";            // « Équivalent-subvention brut (de minimis) »

export interface AidRow {
  kind: AidKind;
  nature: AidNature;            // v4
  grantor: string;
  object: string;
  date?: string;
  year?: number;                // v3: the date's year, or the year the source covers when it has no date (jaune: 2023, FTS: commitment year)
  amount: Amount;               // v4: value null when the source publishes a range (see range)
  range?: { low: number; high?: number }; // v4: amount published as a range ("> 30 M€": no high); never summed
  alsoIn?: SourceRef[];         // v4: the same aid found in another source, shown once (an ADEME aid also in TAM)
  source: SourceRef;
}

/** One aid kind and nature of a company: totals over ALL its rows (the items list is capped), its source and its date span. */
export interface AidKindTotal {
  kind: AidKind;
  nature: AidNature;            // v4: one entry per (kind, nature); a v3 kind has a single nature
  total: number;                // declared rows with an exact amount only
  count: number;
  ranged?: number;              // v4: rows published as a range: in count, never in total
  from?: string;                // earliest dated row, ISO day
  to?: string;                  // latest dated row, ISO day
  source: SourceRef;
}

/** v4: a company's aids of one nature, every kind together (amounts of one nature only). */
export interface AidNatureTotal {
  nature: AidNature;
  label: string;                // "Montant attribué", "Équivalent-subvention", "Avantage fiscal", "Équivalent-subvention brut (de minimis)"
  total: number;                // declared rows with an exact amount only
  count: number;
  ranged?: number;              // rows published as a range: in count, never in total
}

export interface Company {
  siren: string;
  name: string;
  legal?: { form?: string; naf?: string; nafLabel?: string; city?: string; created?: string; employees?: string };
  identity: SourceRef;          // recherche-entreprises
  contracts: {
    total: number;              // flagged rows excluded
    excluded: { ceiling: number; aberrant: number }; // sums kept aside
    count: number;
    byYear: Array<{ year: number; total: number; count: number }>;
    byBuyer: Array<{ siret: string; name: string; total: number; count: number }>; // capped at 15
    singleOfferShare?: number;  // 0..1, share of contracts with offresRecues == 1 (quality estimate)
    doubt?: CompanyDoubt;       // one flagged contract carries most of the total
    items: ContractRow[];       // capped at 100, newest first
  };
  /** Totals over all rows; items capped at 100. v4: `total` = "montant-attribue" rows only (never mixes natures);
   *  `count` = every row; byNature = one entry per nature present. */
  aids: { total: number; count: number; byKind: AidKindTotal[]; byNature: AidNatureTotal[]; items: AidRow[] };
  lobbying?: {
    registered: boolean;        // v3: always present; false = no AGORA organisation under this SIREN
    organisation?: { id: string; name: string; url: string };
    activities: Array<{ year: number; object: string; domains: string[] }>; // v3: every year, capped at 30 per year, newest first
    source: SourceRef;
  };
  /** v3: the same figures year by year (calendar years; AGORA: the exercise's start year). */
  history?: CompanyHistory;
  updatedAt: string;
}

/** v3: a contract in a company's year-by-year history (the year's figures share one DECP SourceRef). */
export interface ContractBrief {
  id: string;
  buyer: { siret: string; name: string };
  object: string;               // <= 200 chars
  nature?: string;
  notifiedAt?: string;
  amount: Amount;
  offers?: number;
  doubt?: Doubt;
  notice?: Notice;
}

/** v3: one year of a company. Totals and counts cover every row of the year; `top` is capped. */
export interface CompanyYear {
  year: number;
  contracts: {
    total: number;              // declared rows notified that year
    excluded: { ceiling: number; aberrant: number };
    count: number;
    offersKnown: number;        // rows with a published number of offers
    singleOffer: number;        // of which a single offer
    top: ContractBrief[];       // the year's largest declared amounts first, capped at 5
  };
  aids: YearAid[];              // by AidRow.year; v4: one entry per (kind, nature)
  lobbying: number;             // AGORA activities of the exercise starting that year
}

/** v3: one aid kind of a company in one year. v4 adds `nature` (a total never mixes natures). */
export interface YearAid {
  kind: AidKind;
  nature: AidNature;            // v4
  total: number;                // declared rows with an exact amount
  count: number;
}

/** v3: a buyer that is among the company's 6 largest buyers in at least one year, with every year's totals. */
export interface BuyerYears {
  siret: string;
  name: string;
  years: Array<{ year: number; total: number; count: number }>;
}

export interface CompanyHistory {
  from: number;                 // first year offered (the same for every company: the first full DECP year)
  to: number;                   // last year with data (the current year)
  years: CompanyYear[];         // ascending; a year without any figure is left out
  buyers: BuyerYears[];         // sorted by total over all years, desc
}

// ─── network.json ───────────────────────────────────────────────────────────

export interface NetworkNode { id: string; kind: "buyer" | "company"; name: string; total: number }
export interface NetworkEdge { source: string; target: string; total: number; count: number; singleOffer: number }

export interface Network {
  /** One graph per CPV division (2-digit), top edges only. */
  slices: Array<{
    cpv: string;                // "72"
    label: string;              // "Services informatiques"
    year: number;
    nodes: NetworkNode[];       // <= 80
    edges: NetworkEdge[];       // <= 150
    concentration: Array<{ buyer: string; company: string; share: number }>; // buyers giving > 50% to one company
  }>;
  source: SourceRef;
}
