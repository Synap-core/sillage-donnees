/**
 * Sillage ownership contract, v2 (2026-12-29): `propriete.json`, « qui contrôle les entreprises que le site suit ? »
 * (page « Qui possède la France ? »).
 *
 * Written by the collectors (`sillage propriete`, src/sillage/propriete.py); the site copies the types verbatim. Change
 * both sides together and bump `PROPRIETE_VERSION`. The pydantic mirror is src/sillage/models_propriete.py
 * (tests/test_propriete.py fails when they drift). Published in its own group, `propriete`, under 1.5 MB.
 *
 * Sources: GLEIF golden copies (level 1 entities, level 2 consolidation links and reasons for no link), CC0; and, kept apart,
 * the annuaire des entreprises (companies that direct a company), Licence Ouverte 2.0 (`directionSource`).
 * v2 adds `direction`, `combined`, `agreement`, `coverage.sources` and `directionSource`; nothing of v1 changes.
 *
 * Conventions
 * - GLEIF says who CONSOLIDATES the accounts of a company (control), never who holds which share of the capital. A link
 *   « directe » is the company that consolidates it, « ultime » the one at the top of the group.
 * - `companies` are the companies the site follows, biggest reliable contract amount first (ties: SIREN). `total` is
 *   that amount in euros (ceilings and aberrant amounts left out, as everywhere on the site).
 * - `status`: `relie` (a direct or an ultimate parent is given), `sans-lien` (the company has an identifier but GLEIF
 *   gives no parent: `reasonDirect` / `reasonUltimate` say why; a reason is NOT « no parent »), `sans-lei` (no GLEIF
 *   identifier found for the SIREN: nothing is known, which says nothing about its owner).
 * - `chain` climbs the direct links from the company, nearest parent first, at most 8, and stops at the first company
 *   with no direct parent. `ultimate` is read from GLEIF, not from the chain.
 * - A node `name` is null when the parent is unknown to the copy or is an individual entrepreneur (never a person's name);
 *   `country` is the ISO code of its legal address, `siren` is set when it is a French company.
 * - DIRECTED BY IS NOT OWNED BY. `direction` is what the annuaire says: companies that are president, manager or associate of the
 *   company (`role` `dirige`) or sit on its board (`role` `siege`, they do not direct alone); `quality` is written as the annuaire
 *   writes it. Natural persons are never read or kept: only companies with a valid SIREN. `chain` climbs the first company that
 *   directs, level by level, at most 6, a loop cut. It is never merged into GLEIF's `direct`, `ultimate` and `chain`.
 * - `combined` is the chain read from both sources, each step saying which one gives it (`source` `gleif` or `annuaire`, `relation`
 *   `consolidee-par` or `dirigee-par`): the GLEIF consolidation parent when there is one, else the company that directs.
 * - `agreement`: `meme-mere` (the GLEIF direct parent is the company that directs), `meme-groupe` (one is in the other's chain),
 *   `differentes` (both name a mother, not the same: shown, never arbitrated), `gleif-seule`, `direction-seule`, `aucune`.
 * - `coverage` is measured on the companies followed, in number and in reliable contract amounts; `perimeter` counts the
 *   whole French register (all entities with a valid SIREN), for the checks of the run.
 */

export const PROPRIETE_VERSION = 2;

export interface ProprieteSource {
  id: string;
  label: string;
  publisher: string;
  url: string;
  licence: string;
  /** Day of the source's copy or reading (ISO day). */
  date: string;
  /** Day Sillage asked (ISO day). */
  fetchedAt: string;
}

export interface ProprieteNode {
  /** GLEIF identifier (20 characters). */
  lei: string;
  name: string | null;
  country: string | null;
  siren: string | null;
  /** GLEIF category: GENERAL, FUND, BRANCH, SOLE_PROPRIETOR... */
  category: string | null;
  /** Start of the relationship as declared (ISO day). */
  since: string | null;
  /** End of the last accounting period it was declared for (ISO day). */
  accountsTo: string | null;
}

export interface ProprieteReason {
  /** GLEIF code: NON_PUBLIC, NO_LEI, NATURAL_PERSONS, NO_KNOWN_PERSON, NON_CONSOLIDATING, NON_DECLARE (Sillage: nothing declared)... */
  code: string;
  label: string;
}

export interface ProprieteLeader {
  siren: string;
  name: string;
  /** As the annuaire writes it: « Président de SAS », « Gérant », « Associé unique »... */
  quality: string;
  /** `dirige` (president, manager, associate, general manager) or `siege` (administrator, board member). */
  role: string;
}

export interface ProprieteLeaderStep {
  siren: string;
  name: string;
  quality: string;
  role: string;
  /** 1 = the company that directs the company followed. */
  level: number;
}

export interface ProprieteDirection {
  /** `dirigee` (a company directs it), `sans-societe` (found, no company among its leaders), `non-trouvee`. */
  status: string;
  leaders: ProprieteLeader[];
  chain: ProprieteLeaderStep[];
  top: ProprieteLeaderStep | null;
}

export interface ProprieteStep {
  /** `gleif` or `annuaire`. */
  source: string;
  /** `consolidee-par` (GLEIF) or `dirigee-par` (annuaire). */
  relation: string;
  level: number;
  siren: string | null;
  lei: string | null;
  name: string | null;
  country: string | null;
  /** The annuaire's quality; null for GLEIF. */
  quality: string | null;
}

export interface ProprieteCompany {
  siren: string;
  name: string;
  total: number;
  lei: string | null;
  category: string | null;
  status: string;
  direct: ProprieteNode | null;
  ultimate: ProprieteNode | null;
  chain: ProprieteNode[];
  reasonDirect: ProprieteReason | null;
  reasonUltimate: ProprieteReason | null;
  direction: ProprieteDirection;
  combined: ProprieteStep[];
  agreement: string;
}

export interface ProprieteAmounts {
  total: number;
  linked: number;
  withoutLink: number;
  withoutLei: number;
  /** Linked companies whose ultimate (else last known) parent is outside France. */
  foreignTop: number;
  frenchTop: number;
}

export interface ProprieteReasonCount {
  code: string;
  label: string;
  companies: number;
  amount: number;
}

export interface ProprieteCountry {
  /** ISO code of the country of the ultimate (else last known) parent. */
  country: string;
  companies: number;
  amount: number;
}

export interface ProprietePerimeter {
  /** French entities with a valid SIREN in the GLEIF copy. */
  frEntities: number;
  /** Rows of the table with a parent (direct and ultimate). */
  frLinks: number;
  frDirectLinks: number;
  /** Rows of the table with a reason instead of a parent. */
  frWithReason: number;
}

export interface ProprieteSourcesAmounts {
  gleif: number;
  direction: number;
  both: number;
  either: number;
  none: number;
}

export interface ProprieteSourcesCoverage {
  /** Companies linked by GLEIF (`status` `relie`). */
  gleif: number;
  /** Companies directed by a company (`direction.status` `dirigee`). */
  direction: number;
  both: number;
  either: number;
  none: number;
  /** Reliable contract amounts of the same sets, in euros. */
  amount: ProprieteSourcesAmounts;
  sameMother: number;
  sameGroup: number;
  different: number;
  onlyGleif: number;
  onlyDirection: number;
  neither: number;
}

export interface ProprieteCoverage {
  tracked: number;
  withLei: number;
  linked: number;
  linkedDirect: number;
  linkedUltimate: number;
  withoutLei: number;
  withoutLink: number;
  foreignTop: number;
  frenchTop: number;
  amount: ProprieteAmounts;
  byReason: ProprieteReasonCount[];
  byCountry: ProprieteCountry[];
  perimeter: ProprietePerimeter;
  sources: ProprieteSourcesCoverage;
}

export interface ProprieteReasonText {
  code: string;
  label: string;
}

export interface ProprieteFile {
  version: number;
  generatedAt: string;
  source: ProprieteSource;
  directionSource: ProprieteSource;
  coverage: ProprieteCoverage;
  /** Every reason code GLEIF uses, in plain French. */
  reasons: ProprieteReasonText[];
  companies: ProprieteCompany[];
  limits: string[];
}
