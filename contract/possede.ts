/**
 * Sillage « Qui possède la France ? » overview contract, v1 (2026-12-28): `possede.json`, who holds the shares of the
 * companies resident in France, who receives the dividends, which companies are under foreign control.
 *
 * Written by the collectors (`sillage possede`, src/sillage/possede.py); the site copies the types verbatim. Change both
 * sides together and bump `POSSEDE_VERSION`. The pydantic mirror is src/sillage/models_possede.py (tests/test_possede.py
 * fails when they drift). Published in its own group, `possede`, under 1.5 MB.
 *
 * Sources: Eurostat (national financial accounts `nasa_10_f_bs`, national non-financial accounts `nasa_10_nf_tr`,
 * foreign control of enterprises `fats_ctrl`, subsidiaries abroad of French groups `fats_out_part`), CC BY 4.0; and figures read by hand from the Banque de France and the Insee
 * (curated/possede-references.yaml), each with its page and date.
 *
 * Conventions
 * - Amounts are millions of euros at current prices and, for stocks, at market value (unlisted shares: estimated by the
 *   statisticians). Percentages are 0-100. `null` = the source has no value.
 * - `issued` is what ALL companies resident in France have issued (all the shares and fund units that exist, the
 *   liabilities of the whole economy). `heldAbroad` is the part held by non-residents (the assets of the rest of the
 *   world). `issuedAbroad` is the shares of foreign companies held by residents (liabilities of the rest of the world).
 *   `shareAbroad` = `heldAbroad` / `issued`, computed by Sillage.
 * - `total` = shares + fund units; `listed`, `unlisted`, `otherEquity` are the three kinds of shares, `fundUnits` the units
 *   of investment funds. total = listed + unlisted + otherEquity + fundUnits.
 * - `holdings` is what each resident sector owns in shares and fund units, ALL issuers (French or foreign): the national
 *   accounts do not say who owns which French company. A company owned by another French company is counted twice,
 *   once as an issuer and once as a holder.
 * - `issuers` is the shares and fund units issued, by sector of the issuer.
 * - `dividends` are the « revenus distribués des sociétés » (D42): dividends and withdrawals from the income of quasi-companies.
 * - `control` : enterprises (industry, construction, market services) by country of their ultimate controller; `foreign` =
 *   intra-EU + extra-EU. Series from 2021: the count of enterprises before and after 2021 is not comparable.
 * - `controlAbroad` (optional: the file published before it existed has none) is the other way round, from `fats_out_part`:
 *   the subsidiaries abroad of groups whose last controller is in France, by country where they are established. `world` is
 *   the total (code `WRL_REST`), always = `intraEu` + `extraEu`. A secret value is `null`, never 0. `countries` = the countries
 *   of `control.countries` plus the 15 with the most jobs abroad, in `countriesYear` (= the last year of `control`), most jobs
 *   first, no region or offshore total. The survey does not cover exactly the same activities as `control` (see `limits`).
 * - `references` are figures read by hand; `missing` says what was looked for and not found.
 */

export const POSSEDE_VERSION = 1;

export interface PossedeSource {
  id: string;
  label: string;
  publisher: string;
  url: string;
  licence: string;
  /** The source's own date (ISO day or month), null when it gives none. */
  date: string | null;
  /** Day Sillage asked (ISO day). */
  fetchedAt: string;
}

export interface PossedeInstruments {
  total: number | null;
  listed: number | null;
  unlisted: number | null;
  otherEquity: number | null;
  fundUnits: number | null;
}

export interface PossedeIssuedYear {
  year: number;
  /** Eurostat marks the latest year `p` (provisional). */
  provisional: boolean;
  issued: PossedeInstruments;
  heldAbroad: PossedeInstruments;
  issuedAbroad: PossedeInstruments;
  /** Percent of `issued` held by non-residents. */
  shareAbroad: PossedeInstruments;
}

export interface PossedeHolding {
  year: number;
  /** Eurostat sector code: S11, S12, S121_S122_S123, S124, S125_S126_S127, S128_S129, S13, S14_S15, S2. */
  sector: string;
  label: string;
  amounts: PossedeInstruments;
}

export interface PossedeDividendYear {
  year: number;
  provisional: boolean;
  /** Paid by all companies resident in France. */
  paidByResidents: number | null;
  /** Received by all residents (from French and foreign companies). */
  receivedByResidents: number | null;
  /** Part of `paidByResidents` that went to non-residents. */
  paidAbroad: number | null;
  /** Paid by foreign companies to residents. */
  receivedFromAbroad: number | null;
  households: number | null;
  nonFinancial: number | null;
  financial: number | null;
  government: number | null;
  /** Percent of `paidByResidents` that went abroad. */
  shareAbroad: number | null;
  /** `receivedFromAbroad` minus `paidAbroad`: positive when more comes in than goes out. */
  net: number | null;
}

export interface PossedeControlGroup {
  /** `WORLD`, `DOM`, `FOREIGN`, `INT_EU27_2020`, `EXT_EU27_2020` or a country code. */
  code: string;
  label: string;
  enterprises: number | null;
  employed: number | null;
  /** Million euros. */
  valueAdded: number | null;
  /** Million euros. */
  turnover: number | null;
}

export interface PossedeControlYear {
  year: number;
  world: PossedeControlGroup;
  domestic: PossedeControlGroup;
  foreign: PossedeControlGroup;
  intraEu: PossedeControlGroup;
  extraEu: PossedeControlGroup;
  /** Percent of the world total that is under foreign control. */
  shareEnterprises: number | null;
  shareEmployed: number | null;
  shareValueAdded: number | null;
  shareTurnover: number | null;
}

export interface PossedeControl {
  years: PossedeControlYear[];
  /** Latest year: the countries that control the most jobs, biggest first. */
  countries: PossedeControlGroup[];
  countriesYear: number;
}

export interface PossedeAbroadGroup {
  /** `WRL_REST`, `INT_EU27_2020`, `EXT_EU27_2020` or a country code. */
  code: string;
  label: string;
  /** Number of subsidiaries. */
  enterprises: number | null;
  employed: number | null;
  /** Million euros. */
  turnover: number | null;
  /** Gross investment in tangible goods, million euros. */
  investment: number | null;
}

export interface PossedeAbroadYear {
  year: number;
  world: PossedeAbroadGroup;
  intraEu: PossedeAbroadGroup;
  extraEu: PossedeAbroadGroup;
}

export interface PossedeControlAbroad {
  years: PossedeAbroadYear[];
  /** Latest year: countries of `control.countries` and the 15 where French groups employ the most, most jobs first. */
  countries: PossedeAbroadGroup[];
  countriesYear: number;
}

export interface PossedeReference {
  id: string;
  label: string;
  value: number;
  unit: string;
  period: string;
  publisher: string;
  document: string;
  url: string;
  page: string;
  /** ISO day or month. */
  published: string;
  licence: string;
  note: string;
}

export interface PossedeSeriesPoint {
  year: number;
  value: number;
}

export interface PossedeMissing {
  id: string;
  label: string;
  reason: string;
}

export interface PossedeCoverage {
  sources: number;
  years: number;
  holdings: number;
  references: number;
  missing: number;
}

export interface PossedeFile {
  version: number;
  generatedAt: string;
  sources: PossedeSource[];
  issued: PossedeIssuedYear[];
  holdings: PossedeHolding[];
  issuers: PossedeHolding[];
  dividends: PossedeDividendYear[];
  control: PossedeControl;
  /** Optional: absent from files published before this field existed. */
  controlAbroad?: PossedeControlAbroad;
  references: PossedeReference[];
  /** CAC 40: share of capital held by non-residents, % at year end (Banque de France, Bulletin 267/4, graph. 1). */
  cac40Series: PossedeSeriesPoint[];
  missing: PossedeMissing[];
  coverage: PossedeCoverage;
  methods: string[];
  limits: string[];
}
