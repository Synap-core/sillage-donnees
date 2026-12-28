/**
 * Sillage innovation-tree contract, v1 (2026-12-28): `arbre.json`, « l'arbre d'innovation qui pousse tout seul »
 * (part Innovation), refait chaque semaine à partir de données ouvertes, sans but choisi par nous et sans IA.
 *
 * Written by the collectors (`sillage arbre`, src/sillage/arbre.py); the site copies the types verbatim. Change both sides
 * together and bump `ARBRE_VERSION`. The pydantic mirror is src/sillage/models_arbre.py (tests/test_arbre.py fails when they
 * drift). Published in its own group, `arbre`, under 1.5 MB.
 *
 * Conventions
 * - The only human choice is curated/arbre-themes.yaml: which OpenAlex sub-fields a theme covers (and a few Wikidata classes).
 *   `themes` always lists the eight themes of the Innovation tree, in the order of that file; a theme with no sub-field has
 *   `rempli: false`, `absent` says so, and it has no point.
 * - A theme is a tree: `familles` (groups of points), each with its `points` (ids). A point is one real thing (a material, a
 *   technique, a process): an OpenAlex keyword that passed the rules in `regles`, each with the number of words it removed
 *   and a few examples. Duplicates are merged: `aussiAppele` keeps the other names, and the measures of a merged point are
 *   those of its most studied word (the studies of the other names are not added). Among the things left, the points are the
 *   most studied ones and the ones most proper to the theme (rule `selection`), so a niche thing is not drowned by the big ones.
 * - `nom` is the French label of the Wikidata item (CC0), `nomVerifie: true`. Without a French label `nom` is the English
 *   name, `nomVerifie: false`, to be read by a person.
 * - Measures are kept apart, never one score:
 *   `travail` = studies of the theme that carry the point, in the last three full years (`fenetres.travail`);
 *   `avant` = the same three years five years earlier (`fenetres.avant`);
 *   `elan` = (share of the theme's studies now) / (share five years earlier), so a field that grows with all science is not
 *   counted as moving; null when `avant` is under 15 studies (a ratio of small numbers says nothing);
 *   `portee` = share of the point's studies among the 10 % most cited (0.1 is the average of science);
 *   `france` = studies with at least one author in France, and their share;
 *   `argent` = euros (ecMaxContribution) and number of the Horizon Europe projects whose title or objective holds the word;
 *   `stade` = the stage of those projects from their funding scheme: `idee` (ERC, MSCA), `essai` (RIA, proof of concept,
 *   pathfinder), `terrain` (IA, EIC Accelerator, PCP); `valeur` is the median stage, null under 5 staged projects, never guessed;
 *   coordination actions are not staged (`ecartes`). A project is attached to a point when a name of the point is in its
 *   title, or in its objective (once for a name of several words, three times for a name of one word, which may be an everyday
 *   word: « concrete »). Counting projects, ERC and MSCA fellowships are many: the stage says where the projects are, not where
 *   the money is.
 * - The current year is incomplete and is never compared.
 * - `liens` join two points studied together much more often than chance (`rapport` = joint studies / expected joint studies,
 *   at least `ensemble` = 10 studies), the six strongest of each point. `a` < `b` in the alphabet.
 * - `familles` are made by the links (greedy modularity, no parameter); a point that no link joins is filed by its OpenAlex topic
 *   when at least three share it, else goes to « Points isolés ». `essaiFamilles` compares that with making families by topic alone
 *   and says which was kept. A family is named after its most studied point.
 * - `limites` are written by hand, once, in plain French. Sillage does not judge, rank or forecast.
 */

export const ARBRE_VERSION = 1;

export interface ArbreWindow {
  /** First and last year (included). */
  de: number;
  a: number;
}

export interface ArbreWindows {
  travail: ArbreWindow;
  avant: ArbreWindow;
}

export interface ArbreSource {
  id: string;
  label: string;
  publisher: string;
  url: string;
  licence: string;
  /** The source's own date (ISO day) when it gives one. */
  date: string | null;
  /** The day Sillage asked (ISO day). */
  fetchedAt: string;
}

export interface ArbreSubfield {
  /** OpenAlex sub-field id, as text. */
  id: string;
  nom: string;
}

export interface ArbreStudies {
  /** Studies of the whole theme in `fenetres.travail`, and in `fenetres.avant`. */
  travail: number;
  avant: number;
  /** With an author in France, and the share. */
  france: number;
  partFrance: number;
  /** Share among the 10 % most cited (0.1 = average). */
  top10: number;
}

export interface ArbreWords {
  /** Keywords looked at, those that are things, points kept. */
  candidats: number;
  choses: number;
  points: number;
}

export interface ArbreRule {
  id: string;
  texte: string;
  /** Words this rule removed (after the earlier ones). */
  ecartes: number;
  /** A few of them, shortest first. */
  exemples: string[];
}

export interface ArbreFamily {
  id: string;
  nom: string;
  nomVerifie: boolean;
  /** The most studied point of the family, null for the family of isolated points. */
  tete: string | null;
  points: string[];
}

export interface ArbreFrance {
  etudes: number;
  part: number | null;
}

export interface ArbreMoney {
  euros: number;
  projets: number;
}

export interface ArbreStage {
  /** `idee`, `essai` or `terrain`; null under 5 staged projects. */
  valeur: string | null;
  idee: number;
  essai: number;
  terrain: number;
  /** idee + essai + terrain. */
  projets: number;
  /** Coordination and support actions, not staged. */
  ecartes: number;
}

export interface ArbrePoint {
  /** The OpenAlex keyword (the most studied of the merged words). */
  id: string;
  nom: string;
  nomVerifie: boolean;
  nomAnglais: string;
  aussiAppele: string[];
  /** Wikidata item (Q…), null when OpenAlex gives none. */
  wikidata: string | null;
  famille: string;
  travail: number;
  avant: number;
  elan: number | null;
  portee: number | null;
  france: ArbreFrance;
  argent: ArbreMoney;
  stade: ArbreStage;
}

export interface ArbreLink {
  a: string;
  b: string;
  ensemble: number;
  rapport: number;
}

export interface ArbreFamilyScore {
  /** Families of at least 3 points. */
  familles: number;
  /** Points left in families too small. */
  petites: number;
  plusGrande: number;
  partDesPointsEnFamille: number;
  /** Share of the joint studies that fall inside a family. */
  partDesLiensDedans: number;
}

export interface ArbreFamilyTest {
  /** `liens` or `sujets`. */
  gardee: string;
  liens: ArbreFamilyScore;
  sujets: ArbreFamilyScore;
}

export interface ArbreTheme {
  slug: string;
  titre: string;
  question: string | null;
  rempli: boolean;
  sousDomaines: ArbreSubfield[];
  /** OpenAlex topics covered. */
  sujets: number;
  etudes: ArbreStudies | null;
  mots: ArbreWords;
  regles: ArbreRule[];
  familles: ArbreFamily[];
  points: ArbrePoint[];
  liens: ArbreLink[];
  essaiFamilles: ArbreFamilyTest | null;
  /** « Ce thème n'est pas encore rempli… » when `rempli` is false, else null. */
  absent: string | null;
}

export interface ArbreCoverage {
  themes: number;
  themesRemplis: number;
  points: number;
  liens: number;
  familles: number;
  nomsFrancais: number;
}

export interface ArbreFile {
  version: number;
  generatedAt: string;
  fenetres: ArbreWindows;
  themes: ArbreTheme[];
  sources: ArbreSource[];
  couverture: ArbreCoverage;
  limites: string[];
}
