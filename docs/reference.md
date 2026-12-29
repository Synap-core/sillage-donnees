# sillage-collectors

Collecteurs de **Sillage** : « qui reçoit l'argent public français, et sur quelle base ? ».
Ils téléchargent chaque source officielle, en gardent un instantané brut daté, normalisent,
appliquent des drapeaux de qualité, construisent un entrepôt DuckDB et écrivent les agrégats JSON
lus par le site, au format exact de `contract/aggregates.ts`.

## Lancer

Python 3.12 via `uv`.

```sh
uv run sillage collect all     # instantanés bruts dans data/raw/<source>/<jour>/
uv run sillage build           # entrepôt data/warehouse.duckdb + out/aggregates/
uv run sillage aggregates      # réécrit out/aggregates/ depuis l'entrepôt existant (lecture seule)
uv run sillage check                      # dérive de schéma, rapprochements, validation des agrégats
uv run pytest                  # tests unitaires (fixtures) + rapprochements sur données réelles
```

- `collect <source>` : une seule source (ids dans `sources.yaml`). `recherche-entreprises` a besoin d'un
  entrepôt construit (le périmètre des SIREN en dépend) ; `build` l'interroge aussi pour les SIREN manquants.
- `build --offline` : n'interroge pas l'API entreprises, utilise le cache `data/cache/`.
- `aggregates` : ouvre l'entrepôt en lecture seule et réécrit seulement les JSON (itération sur les agrégats sans
  recharger les sources ; un worktree peut lier `data/` à celui de la copie principale sans jamais le réécrire).
- Chaque commande écrit un journal `out/runs/<horodatage>-<commande>.json` (source, fetchedAt, lignes,
  lignes utilisées, sha256, drapeaux, durée, statut).
- DuckDB est limité à 3 Go de mémoire et 4 fils (`src/sillage/config.py`).
- Dépense publique seule (sans entrepôt complet) : `uv run sillage collect eurostat-cofog`, puis
  `uv run python -c "from sillage.aggregates.public_spending import write_standalone as w; print(*w())"` écrit
  `out/aggregates/public-spending.json` ; `sillage check` le contrôle depuis l'instantané (`check_public_spending.py`).

## Pages Radar et Médias (`sillage pages`)

`uv run sillage pages [--only radar|medias]` écrit `out/pages/radar.json` et `medias.json`, au format
`contract/pages.ts` (version propre, miroir `models_pages.py`), à partir des derniers instantanés et de `data/medias` :
rien n'est téléchargé. Radar : `bordeaux-*-deliberations`, `rne-*`, `biens-personnes-morales`. Médias : `data/medias`
(`sillage medias-flux`), `mdiplo-medias-francais` (`sillage medias-reperes`). Les rubriques de vérification du Monde, de Libération et de franceinfo ne sont plus lues (leurs sites réservent la lecture automatique) : `medias.json` n'a plus de champ `factChecks`. Une page dont un
contrôle échoue n'est pas écrite. Aucune personne physique n'est nommée par Sillage (`personnes.py` : civilités, élus
connus, prénom suivi d'un nom ; un nom seul ou un prénom rare passent) ; les titres de presse cités, eux, en nomment.

## Votes des groupes de l'Assemblée (`sillage votes`)

`uv run sillage votes` écrit `out/pages/votes.json` et `out/pages/votes/ballots-NNN.json` (500 scrutins par fichier, chacun
sous 1,5 Mo), au format `contract/votes.ts` (miroir `models_votes.py`), à partir des derniers instantanés `an-scrutins`
et `an-acteurs` : rien n'est téléchargé, les archives sont lues entrée par entrée, jamais décompressées sur le disque.
Par scrutin public : nature (texte entier, article, amendement, motion, autre), résultat, lien officiel, et par groupe
pour / contre / abstention / non-votants et position (le choix le plus voté dans le groupe : Sillage lit le décompte, pas
le champ `positionMajoritaire`, qui le contredit dans environ 3 % des cas). Le sujet n'est donné que si l'Assemblée rattache
le scrutin à un dossier législatif (« non rattaché » sinon, compté). Accords entre groupes : part des scrutins de même
position, avec leur nombre, sur tous les scrutins et sur les textes entiers ; participation par groupe. Aucun député n'est
nommé (les noms des auteurs sont retirés des titres), aucune note, aucun classement : ordre alphabétique. La page n'est
écrite que si tous les contrôles passent (totaux des groupes, groupe connu du référentiel et dans ses dates, effectifs
plausibles, une nature par scrutin, pas moins de scrutins que la fois d'avant).

## Comptes des communes (`sillage communes`)

`uv run sillage collect ofgl-communes` (data.ofgl.fr, Licence Ouverte, environ 7 minutes) puis `uv run sillage communes`
écrit `out/pages/communes.json`, `communes/index.json` et un fichier par département, au format `contract/communes.ts`.
Neuf montants par commune et par an depuis 2018, en euros. Médianes calculées par Sillage pour les communes de même taille.
Groupe de publication à part (`publish --only communes`), une fois par mois (`communes.yml`).

## La carte de l'argent public (`sillage carte`)

Après `sillage contrats` et `sillage build` : écrit `out/pages/carte.json` et `carte/<département>.json`, au format
`contract/carte.ts` (miroir `models_carte.py`). Contrats déclarés seulement (`quality='declared'`) de
`out/contrats/contrats.parquet`, placés chez l'acheteur avec les adresses de l'instantané `decp` ; entreprises seulement
dans `top` ; comptes des communes sommés par département (page écrite, sinon instantané OFGL, sinon magasin publié via
`SILLAGE_DATA_URL`) ; dépenses du pays par fonction (instantané `eurostat-cofog`, mêmes chiffres que `public-spending.json`).
Les achats groupés que plusieurs acheteurs déclarent chacun (mêmes entreprise et montant d'au moins 100 000 € sur au moins
trois lots) ne sont comptés qu'une fois : voir `excluded`. Les fichiers ne sont écrits que si tous les contrôles passent
(totaux qui recoupent `contrats.parquet`, coordonnées en France, un fichier par département sous 300 Ko, 2024 d'Eurostat).
Groupe de publication à part (`publish --only carte`), chaque lundi à la suite des contrats (`contrats.yml`).

## Mesures d'avancée de l'Innovation (`sillage innovation`)

`uv run sillage innovation` (environ une minute) interroge Eurostat, Our World in Data, ClinicalTrials.gov, OpenAlex et CORDIS,
garde chaque réponse sous `data/raw/innovation/<jour>/` et écrit `out/pages/innovation-mesures.json` (`contract/innovation-mesures.ts`) :
17 mesures annuelles (série, dernière valeur, vitesse sur cinq ans, comparaison avec l'Union européenne), pour les huit domaines de l'arbre
et la recherche en général. `--offline` relit le dernier instantané. Une source qui ne répond pas ou un contrôle qui échoue arrête
l'exécution sans rien écrire. Groupe de publication à part (`publish --only innovation-mesures`), chaque semaine (`innovation.yml`).

## L'arbre d'innovation qui pousse tout seul (`sillage arbre`)

`uv run sillage arbre` écrit `out/pages/arbre.json` (`contract/arbre.ts`) : pour chaque thème rempli, des points (une matière, une technique, un
procédé : seulement une chose qui a un article dans Wikipédia en français, dont le titre sert de nom), leurs familles (la classe Wikidata relue la plus proche), leurs liens, une explication sourcée,
une image libre (nom du fichier, auteur, licence ; jamais téléchargée) et des mesures séparées (travail, élan, portée, part de la France, âge, argent européen, stade).
Une mesure non comptée reste vide (`aMesurer`), jamais devinée ; `prochainAppel` dit ce que coûterait le comptage. Aucun but n'est
choisi par nous et aucune IA n'intervient : le seul choix humain est `curated/arbre-themes.yaml` (les sous-domaines OpenAlex de chaque thème et quelques classes
Wikidata). Les règles sont écrites dans `src/sillage/arbre.py`, publiées dans la page (`regles`, avec le nombre de mots écartés par chacune)
et chaque thème dit combien de mots sont candidats, sont des choses, deviennent des points. Les huit domaines sont choisis dans `curated/arbre-themes.yaml` ; un domaine non encore calculé le dit (`absent`), un domaine calculé porte sa date (`calculeLe`). Une chose présente dans deux domaines (même fiche Wikidata) liste ses `domaines`.

Sources : OpenAlex (CC0, sujets, mots-clés, comptes d'études), Wikidata (CC0, classes, fiches, descriptions), Wikipédia en français (CC BY-SA 4.0, titres et premières phrases), Wikimedia Commons (licence de chaque image), CORDIS Horizon Europe (CC BY 4.0, stade et argent).
Chaque réponse est gardée sous `data/raw/arbre/<jour>/` ; `--offline` relit le dernier instantané, `--reuse` ne demande que les réponses qui manquent, `--no-openalex` ne demande rien à OpenAlex (Wikidata, Wikipédia et Commons restent permis).
OpenAlex sans clé partage un budget gratuit d'environ 0,10 $ par jour et par adresse réseau : Sillage lit le coût renvoyé, s'arrête à 0,05 $
et enregistre ce qu'il a obtenu (un thème coûte environ 0,02 $) ; `OPENALEX_API_KEY` donne la clé gratuite d'un compte déjà existant.
Groupe de publication à part (`publish --only arbre`). `arbre.yml` refait UN domaine par jour (deux le dimanche), car le budget gratuit d'OpenAlex est par adresse et par jour : `--theme <domaine>` ne refait que lui, `--previous store` garde les autres tels que publiés. Un domaine qui ne peut pas être fini (budget de 0,08 $, source en panne) ou qui sortirait avec moins de 70 % des points publiés garde sa version publiée (lignes NOTE du journal). Lancement à la main : `workflow_dispatch` avec un domaine et `dry_run` (vrai par défaut) ; le résultat est dans l'artefact `arbre-<numéro>`.

## Qui possède la France ? (`sillage propriete` et `sillage possede`)

`uv run sillage propriete` lit les trois copies complètes de GLEIF (entités, liens de consolidation, raisons d'absence de lien ; CC0 ; environ
580 Mo, lues en flux) et écrit `out/maison/propriete.parquet` (une ligne par société française à SIREN valide et par niveau, direct ou ultime :
la mère, ou la raison pour laquelle GLEIF n'en donne pas) et `out/pages/propriete.json` (`contract/propriete.ts`) : la chaîne de chacune des
entreprises suivies par le site, et la couverture mesurée, en nombre et en part des montants de contrats fiables. GLEIF dit qui consolide
les comptes (le contrôle), pas qui détient quelle part ; une raison d'absence n'est pas « pas de mère » ; aucun nom de personne n'est écrit.
Un fichier qui n'a pas le nombre de lignes annoncé, ou dont les colonnes ont changé, arrête l'exécution ; la publication refuse de perdre plus
de 5 % des liens. Chaque mercredi (`propriete.yml`), groupe `propriete`. Seconde source, à part : l'annuaire des entreprises dit quelle société DIRIGE une autre (président, gérant, associé : relation `dirigee-par`) ou y siège (`administree-par`) ; ce n'est pas la propriété du capital et ce n'est jamais mêlé aux liens de GLEIF ; aucun dirigeant personne physique n'est lu ni gardé. `propriete.json` dit aussi, entreprise par entreprise, si les deux sources nomment la même mère. Sur le Mac, ne lancez pas ce travail : il tourne sur GitHub.

`uv run sillage possede` (environ une minute) interroge Eurostat (`nasa_10_f_bs`, `nasa_10_nf_tr`, `fats_ctrl`, `fats_out_part`), lit
`curated/possede-references.yaml` (chiffres de la Banque de France et de l'Insee saisis à la main, avec page et date) et écrit
`out/pages/possede.json` (`contract/possede.ts`) : titres émis et part détenue par l'étranger, détenteurs par secteur, dividendes, entreprises sous
contrôle étranger par pays, et ce que les groupes français contrôlent à l'étranger (`controlAbroad`, champ facultatif : filiales, emplois, chiffre d'affaires, investissements, par année et par pays ; une valeur secrète reste vide). Contrôles : les détenteurs font le total, les dividendes bouclent, les filiales à l'étranger font le total Union + hors Union sur la même dernière année que le contrôle étranger sans chute brutale, la forme des jeux est celle attendue.
Chaque mercredi (`possede.yml`), groupe `possede`. Les participations de l'État n'ont pas de source ouverte lisible par une machine : le fichier le dit.

## Aides à la presse (`sillage aides-presse`)

`uv run sillage collect aides-presse-titres` et `aides-presse-groupes` (data.gouv.fr, Licence Ouverte), puis
`uv run sillage aides-presse` écrit `out/pages/aides-presse.json` au format `contract/aides-presse.ts` (miroir
`models_aides.py`) : aides par titre et par année (total, détail par type d'aide, diffusion, aide par exemplaire seulement
si les deux chiffres existent), groupes, total national contrôlé contre la somme des lignes, rattachement exact (nom
normalisé, trois alias justifiés) aux médias suivis. Le fichier n'est pas écrit si les colonnes changent, si un montant est
négatif ou absurde, si un titre est en double dans une année, si un total ne tombe pas juste ou s'il y a moins de lignes
qu'à la dernière exécution. Un nom qui peut désigner une personne est retenu (ses montants restent dans les totaux) et
listé dans `out/pages/aides-presse-a-verifier.json` ; `curated/aides-presse-noms-verifies.yaml` reçoit ceux qu'un humain a lus.
Groupe de publication à part (`publish --only aides-presse`) : un fichier annuel aux contrôles stricts ne doit pas arrêter la page Médias du jour.

## Publier vers le site

```sh
uv run sillage publish --dry-run            # vérifie et compare, n'écrit rien
uv run sillage publish [--only economie|aggregates|radar|medias|votes|pays|aides-presse|communes|carte|innovation-mesures|arbre|propriete|possede|medias-historique]
```
`publish` refuse aussi de remplacer un fichier publié plus récent que le fichier local (`--allow-older`), et, pour les
agrégats, une source de `meta.json` absente ou avec plus de 5 % de lignes en moins (`--allow-shrink`).

Vérifie (`sillage check`, contrôles d'`economie`) puis envoie les JSON dans le magasin Vercel Blob lu par le site :
objets immuables `objects/<hash>.json`, puis `current.json` (caché 60 s au plus). Variables : `BLOB_READ_WRITE_TOKEN`,
`SILLAGE_DATA_URL` (`https://<id>.public.blob.vercel-storage.com`). La première publication est complète. Après une
publication, les objets sortis de `current.json` depuis plus de 7 jours (`retired.json`) sont supprimés, 500 au plus. Plan gratuit : 1 Go et 2 000 envois par mois ; une publication complète fait environ 160 envois et 67 Mo.

### Actualisation automatique des contrats

`.github/workflows/contrats.yml`, chaque dimanche soir : `collect files` → `build` → `collect eu-tam` → `build` →
`check` → `publish --only aggregates`, sur un runner GitHub qui part de zéro, sans écriture dans le pod. Le rapport de
`check` et les journaux sont gardés en artefact. Lancé à la main, il ne publie pas (`dry_run` coché par défaut). Sur
une pull request qui touche ce workflow, `sources.yaml` ou `probe.py`, seul `python -m sillage.probe` tourne : une
petite requête par source.

## Sources

Décrites dans `sources.yaml` (URL, cadence, licence, colonnes attendues, limites en français,
chiffres de rapprochement) : DECP (data.gouv, consolidation Colin Maudry), aides de minimis,
aides de l'ADEME, jaune « associations » du PLF 2025, AGORA (HATVP), amendements et scrutins de
l'Assemblée nationale (+ référentiel des députés et organes), PLF 2025 par destination, budget vert
PLF 2026, situations mensuelles budgétaires, API Recherche d'entreprises. Non disponibles :
Data.Subvention (réservé aux agents publics), registre des bénéficiaires effectifs (fermé),
LFI/loi de règlement détaillées (pas de version lisible par machine).
Aides européennes (sources facultatives : sans instantané, la construction continue sans elles) :
`eu-tam`, le module de transparence des aides d'État de la Commission (TAM), interrogé SIREN par SIREN pour le
périmètre (recherche publique sans compte, ~2 s par SIREN, reprise possible : `uv run sillage collect eu-tam`, à lancer
dans `screen` ou `tmux`) ; `eu-fts`, le Financial
Transparency System (fichiers annuels 2014-2025 lus en flux, seules les lignes France sont gardées). Licence : CC BY 4.0
(politique de réutilisation de la Commission). Chaque aide porte la NATURE de son montant (`montant-attribue`,
`equivalent-subvention`, `avantage-fiscal`, `esb-minimis`) : deux natures ne sont jamais additionnées, une fourchette
(avantage fiscal) jamais sommée ; une aide ADEME aussi publiée dans le TAM n'est comptée qu'une fois (sous l'ADEME).
Les marchés passés par la Commission (FTS) restent à part (`eu_contracts`), jamais dans les aides.
Toute la dépense publique (État, sécurité sociale, collectivités) par fonction COFOG et par nature : Eurostat
`gov_10a_exp` (CC BY 4.0), le jeu ouvert de l'Insee (DD_CNA_APU) n'ayant pas la dépense par fonction de l'ensemble
des administrations publiques ; son format est `contract/public-spending.ts` (version propre, hors `aggregates.ts`).
Le catalogue de graphiques de la galerie du site (`/graphiques`) : `out/aggregates/charts/index.json` et un
`charts/<id>.json` par graphique (`src/sillage/aggregates/charts.py`), au format `contract/charts.ts` (version propre),
façonné comme une cellule du pod Synap (`cellKey`, `props`, `data`, `capturedAt`) plus les champs de Sillage : la galerie
pourra vivre dans le pod sans changer le site, seulement son chargeur.
Chaque graphique pose une question, donne une lecture neutre calculée sur ses lignes, ses sources et « ce que ce
graphique ne dit pas » ; `sillage check` (`check_charts.py`) contrôle catalogue, fichiers, vocabulaire, avertissement
des plafonds, natures d'aide jamais additionnées, et qu'une reconstruction donne les mêmes octets.

## Règles de qualité (`src/sillage/quality.py`)

| Drapeau | Règle | Totaux |
|---|---|---|
| `aberrant` | montant ≥ 1 Md€, ≤ 0, composé uniquement de 9 (≥ 99 999 €), ou classé « aberrant » par la consolidation DECP | exclu, somme gardée à part |
| `ceiling` | accord-cadre (nature ou technique d'achat) : le montant est un plafond ; un marché subséquent reste `declared`. Aussi toute ligne d'un marché à plusieurs titulaires : le montant publié est un maximum partagé entre eux | exclu, somme gardée à part (une fois par marché au niveau national) |
| `ceiling` (suite) | `accord-cadre` aussi quand le titre l'annonce (sans nature ni technique, hors marché subséquent) ; `montant-partage` : même acheteur (SIREN), même objet, même montant, même année sous plusieurs identifiants et au moins quatre sociétés titulaires distinctes, hors procédure adaptée (le SIREN du titulaire compte, pas l'établissement ; deux ou trois titulaires : drapeau, pas d'exclusion) | exclu |
| `declared` | le reste, tel que publié | inclus |

Même marché publié deux fois (même acheteur SIREN, titulaire, objet, montant et jour de notification, identifiants différents) : une seule ligne. Les lignes gardées dans les totaux portent un drapeau `doubt` (`atypique-consolidation`, `concession`, `montant-eleve` à partir de 100 M€) et, si `curated/avis-montants.yaml` la donne, la référence de l'avis officiel (`notice_id`) ; `Home.topBuyersBySiren` regroupe les acheteurs par SIREN en gardant chaque établissement.

- DECP dédoublonnées sur (identifiant du marché, SIRET de l'acheteur), dernière modification gardée,
  une ligne par titulaire ; SIRET → SIREN. Dates de notification impossibles (avant 1990, après la
  collecte) : hors fenêtre.
- Fenêtre : contrats notifiés du 1er janvier 2024 à la dernière date de notification publiée (vue « Actuel »).
- Historique (contrat v3, `Company.history`) : chaque entreprise année par année depuis 2019 (première année complète
  des DECP) : totaux exacts des contrats, aides par année (le jaune « associations » du PLF 2025 = 2023), activités
  AGORA par exercice ; listes plafonnées (5 plus gros contrats par an, acheteurs parmi les 6 premiers de chaque année,
  30 activités AGORA par exercice). `sillage check` vérifie que les années de la fenêtre redonnent ses totaux.
- Pages entreprises : les 1 000 premiers SIREN par montant déclaré sur la fenêtre, plus les
  organisations inscrites à AGORA sous leur SIREN (jamais par le nom) titulaires d'au moins un contrat.
- Aucune personne physique : pas de dirigeants, entrepreneurs individuels et SIREN non diffusibles exclus ;
  seuls les députés apparaissent, comme auteurs d'amendements.
- Vocabulaire factuel (« a reçu », « attribué ») ; concentration et offre unique sont des signaux.

## Structure

`src/sillage/` : `collectors/` (téléchargement), `warehouse.py` (normalisation), `quality.py` (drapeaux),
`aggregates/` (un module par fichier JSON), `models.py` (miroir pydantic du contrat), `check.py` (porte
de contrôle). `tests/test_contract.py` échoue si `models.py` et `contract/aggregates.ts` divergent.

## Sillage Économie (Eurostat, no warehouse)

```bash
uv run sillage collect eurostat-namq-10-gdp
uv run sillage collect eurostat-nasa-nf-tr
uv run sillage economie      # out/economie/economie.json, written only if every check passes
```

Flows, series, recessions (FR, DE, IT, ES, NL: one rule) and the data tests, each with a stable key. A private tool,
outside this repository, can read the file and write it to a pod. The rules and their method version are
in `src/sillage/economie.py`.

## Le pays en quelques chiffres (`pays.json`, groupe `pays`)

```bash
uv run sillage collect pays    # dix sources `eurostat-pays-*`, une requête à la fois (environ 200 Ko)
uv run sillage pays            # out/pays/pays.json (contract/pays.ts), écrit seulement si tous les contrôles passent
uv run sillage publish --only pays [--dry-run]
```

Croissance du PIB, chômage, emploi des 20-64 ans, inflation (IPCH), revenu disponible réel des ménages par habitant,
prix des logements déflatés, dette publique, déficit public, pauvreté ou exclusion sociale, compte courant : France,
Allemagne, Italie, Espagne, Pays-Bas et l'UE à 27 (`EU27_2020`), de la première période publiée à la dernière, drapeaux
d'Eurostat gardés, valeur absente laissée absente. Aucun jugement (`goodDirection` toujours null), aucun classement.
Groupe de publication à part (et non dans `economie`) : `economie.json` est contrôlé par `economie.verify` et gardé par
ses tests, `pays.json` a son contrat, ses contrôles et ses garde-fous (refus d'un fichier plus ancien, d'une série ou de
5 % des valeurs en moins). Contrôles qui échouent l'exécution (`pays.verify`) : valeurs dans la plage déclarée par
indicateur, dernière période assez récente pour la fréquence, six séries présentes dont la France, aucune période
sautée, aucun drapeau sans sens, taille sous 1,5 Mo, vocabulaire. `tests/test_pays.py` relit trois valeurs par
indicateur dans l'API (`pytest -m real`, une requête à la fois). Lancé deux fois par semaine par `economie.yml`.

## Sillage Médias, every day (`.github/workflows/medias.yml`)

`sillage medias-flux`, then the Médias page and the daily counts go to the public store. Articles are not published: each
run keeps its run log (feed addresses, counts, errors; no title) as the artifact `medias-flux-<day>-<attempt>` for 14 days.
`sillage medias-reperes` (ownership; the fact-check feeds are no longer read) is not run here: its output names people and is read by a private tool.

**Which outlets are read.** `access` in `src/sillage/medias/panel.yaml` is the only rule, with its reason and the day it
was checked by hand: only `ouvert` is read, kept, counted or published (`flux.is_open`; tests hold it). Checked on
28 December 2026: 4 of 32 (L'Express, Mediapart, Public Sénat, Slate.fr). The others keep their card (name, type, owner
type), and `medias-flux` removes their articles from the working copy at the start of each run. With fewer than
`sujets.MIN_PANEL` (10) open outlets, the topics shared by several outlets are neither computed nor published
(`topics.published: false`), and the sentence model is not needed.

**Withdrawing outlets: one accepted drop.** The loss rules refuse a smaller `medias.json` or `medias-historique.json`.
After a change of `access` is merged, run once `gh workflow run medias.yml -f dry_run=false -f retrait=true` (without
`dry_run=false`, it only tries). `--retrait` compares with the published files reduced to the open outlets: what those
had may still not be lost, and the flag has no effect once the reduced files are out. Until then the daily run stops in
error for these two files and the site keeps the old ones.

**Retired fact-check lists: the same single exception.** The published `medias.json` still carries `factChecks` (79 titles
of three newsrooms). The new file has none, which the loss rules would refuse (`factChecks.total`). The same `--retrait`
run leaves that field out of the comparison, once: the open outlets stay protected, and a later run that loses articles
is refused again. Merge and publish the site first (it accepts both shapes), then run the withdrawal once.

State between runs is in the Actions cache: `medias-articles-*` (`data/medias`: article metadata, ETags). If it is evicted,
articles that have left their feeds are gone, and the outlet pages rebuild over the following days.

## Tous les contrats

`uv run sillage contrats` écrit `out/contrats/contrats.parquet` : chaque contrat public de la période, sans nom de particulier (registre Sirene). `sillage publish-contrats` le publie avec son pointeur `contrats.json`. Le dossier `service/` répond aux questions en lecture seule (`/contrats`, `/compter`) ; `service/compose.yaml` l'installe sur un serveur. Sous `/v1` (clé obligatoire, `SILLAGE_CLES`), le même service est l'outil qu'un pod peut installer : contrats, acheteurs et départements de la carte, mesures d'innovation, fraîcheur des données (les règles de `src/sillage/fraicheur.py`) et lancement des travaux (`SILLAGE_GITHUB_TOKEN`).
