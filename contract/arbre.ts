/**
 * Sillage innovation-tree contract, v3 (2026-12-29): `arbre.json`, « l'arbre d'innovation qui pousse tout seul »
 * (part Innovation), refait chaque semaine à partir de données ouvertes, sans but choisi par nous et sans IA.
 *
 * Written by the collectors (`sillage arbre`, src/sillage/arbre.py); the site copies the types verbatim. Change both sides
 * together and bump `ARBRE_VERSION`. The pydantic mirror is src/sillage/models_arbre.py (tests/test_arbre.py fails when they
 * drift). Published in its own group, `arbre`, under 1.5 MB.
 *
 * Conventions
 * - The only human choice is curated/arbre-themes.yaml: which OpenAlex sub-fields a theme covers, a few Wikidata classes that say
 *   « this is a thing of the theme », and the short reviewed list of classes that make the families. `themes` always lists the eight
 *   themes of the Innovation tree, in the order of that file; a theme with no sub-field has `rempli: false`, `absent` says so, and it
 *   has no point.
 * - A theme is a tree: `familles` (groups of points, named in plain French from Wikidata classes), each with its `points` (ids). A point
 *   is one real thing (a material, a technique, a process): an OpenAlex keyword that passed the rules in `regles`, each with the number
 *   of words it removed and a few examples. The key rule: its Wikidata item must have an article in the French Wikipedia, else it is
 *   not a point. Duplicates are merged: `aussiAppele` keeps the other names, and the measures of a merged point are those of its most
 *   studied word.
 * - `nom` is the title of the French article without its parenthesis (`nomVerifie` is true: it is the name people use); `nomAnglais` is
 *   the OpenAlex keyword. `explication` is the French description of the Wikidata item (CC0) when it has five words or more, else the first sentence of the
 *   article (CC BY-SA 4.0, with its address), both without parenthesis and cut at 200 characters; null when neither exists; `wikipedia` is the article. `image` is the free image of the item (property P18): the
 *   Commons file name, its author and licence as Commons gives them, and the address of its page; it is never downloaded.
 * - Measures are kept apart, never one score. A measure that was not counted is `null` and the point has `aMesurer: true` with the list
 *   in `mesuresManquantes`; nothing is guessed, and `themes[].prochainAppel` says how many OpenAlex calls (and dollars) would fill them.
 *   `travailPlancher` = studies of the theme that carry the point in the last three full years, counted topic by topic: a sure minimum
 *   that every point has (at least 100);
 *   `travail` = the exact count of the same, `avant` = the same three years five years earlier (`fenetres`);
 *   `elan` = (share of the theme's studies now) / (share five years earlier), divided by the same ratio for the ordinary thing of the
 *   theme (`etudes.repere`, a median): 1 moves like the rest of its domain, 1.5 half as much again; null when `avant` is under 15 studies or a count is missing;
 *   `portee` = share of the point's studies among the 10 % most cited (0.1 is the average of science);
 *   `france` = studies with at least one author in France, and their share;
 *   `age` = the first year the point reaches 10 % of its present yearly volume in the theme (the mean of the last three full years):
 *   every point can have one, unlike the stage;
 *   `argent` = euros (ecMaxContribution) and number of the Horizon Europe projects whose title or objective holds the word;
 *   `stade` = the stage of those projects from their funding scheme: `idee` (ERC, MSCA), `essai` (RIA, proof of concept,
 *   pathfinder), `terrain` (IA, EIC Accelerator, PCP); `valeur` is the median stage, null under 5 staged projects, never guessed;
 *   coordination actions are not staged (`ecartes`). A project is attached to a point when a name of the point is in its title, or in
 *   its objective (once for a name of several words, three times for a name of one word). Counting projects, ERC and MSCA fellowships
 *   are many: the stage says where the projects are, not where the money is.
 * - The current year is incomplete and is never compared.
 * - `liens` join two points studied together much more often than chance (`rapport` = joint studies / expected joint studies, at least
 *   `ensemble` = 10 studies), the six strongest of each point; only points whose neighbours were counted can have links. `a` < `b`.
 * - `limites` are written by hand, once, in plain French. Sillage does not judge, rank or forecast.
 */

export const ARBRE_VERSION = 3;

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
  /** How the share of the ordinary thing of the theme moved between the two windows (the median of every candidate): `elan` is counted against it. */
  repere: number;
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
  /** Plain French, from a reviewed Wikidata class of the theme. */
  nom: string;
  /** The most studied point of the family. */
  tete: string | null;
  points: string[];
}

export interface ArbreWikipedia {
  /** Title of the French article, with its parenthesis if it has one. */
  titre: string;
  url: string;
  /** `CC BY-SA 4.0`. */
  licence: string;
}

export interface ArbreExplanation {
  texte: string;
  /** `Wikidata` or `Wikipédia`. */
  source: string;
  url: string;
  licence: string;
}

export interface ArbreImage {
  /** Commons file name. */
  fichier: string;
  auteur: string | null;
  licence: string | null;
  /** Address of the file's page on Commons. */
  page: string;
}

export interface ArbreFrance {
  etudes: number | null;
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

export interface ArbreSeries {
  /** First year of `valeurs` (2010). */
  de: number;
  /** Studies of the theme that carry the point, one count per year up to the last full year: the small curve of its card. */
  valeurs: number[];
}

export interface ArbrePoint {
  /** The OpenAlex keyword (the most studied of the merged words). */
  id: string;
  nom: string;
  nomVerifie: boolean;
  nomAnglais: string;
  aussiAppele: string[];
  /** Wikidata item (Q…). */
  wikidata: string | null;
  wikipedia: ArbreWikipedia;
  explication: ArbreExplanation | null;
  image: ArbreImage | null;
  famille: string;
  travailPlancher: number;
  travail: number | null;
  avant: number | null;
  elan: number | null;
  portee: number | null;
  france: ArbreFrance;
  age: number | null;
  annees: ArbreSeries | null;
  /** The domains (theme slugs) where this thing is a point: the same Wikidata item is the same thing. The point's own theme comes first. */
  domaines: string[];
  argent: ArbreMoney;
  stade: ArbreStage;
  aMesurer: boolean;
  /** Among travail, avant, france, portee, age, annees. */
  mesuresManquantes: string[];
}

export interface ArbreLink {
  a: string;
  b: string;
  ensemble: number;
  rapport: number;
}

export interface ArbreNextCall {
  /** Points with a measure to count, the OpenAlex calls that would count them, and their cost. */
  points: number;
  appels: number;
  coutUsd: number;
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
  prochainAppel: ArbreNextCall | null;
  /** Day this theme was last computed; one theme is redone a day. Null for a theme not computed yet. */
  calculeLe: string | null;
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
  aMesurer: number;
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
