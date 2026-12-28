# Sillage, les collecteurs

Ce dépôt rassemble des **données publiques françaises** sur l'argent public : qui reçoit quoi, de la part de qui, sur quelle base.
Il télécharge des sources officielles, vérifie les chiffres, puis publie des tableaux ouverts que tout le monde peut lire.
Il n'y a aucune intelligence artificielle dans les mises à jour : ce sont des règles écrites, relues et testées.

## D'où viennent les données

Chaque source est décrite dans [`sources.yaml`](sources.yaml) : son adresse, sa licence, sa date de lecture et les colonnes attendues.
Une source n'entre que si elle est officielle ou reconnue, avec une licence qui permet de la réutiliser.

| Source (exemples) | Licence |
| --- | --- |
| data.gouv.fr, Sirene, marchés publics (DECP), comptes des communes, Assemblée nationale | Licence Ouverte 2.0 |
| Commission européenne (aides d'État, dépenses), Eurostat | CC BY 4.0 |
| GLEIF (liens entre sociétés) | CC0 (domaine public) |
| Our World in Data, OpenAlex, ClinicalTrials.gov, CORDIS | licence propre à chaque source, écrite dans `sources.yaml` |
| Flux RSS publics des médias | seuls le titre, le lien et la date sont lus ; le texte n'est jamais gardé |

Une source qui change de forme, perd des données ou échoue à un contrôle **arrête la mise à jour** : rien n'est publié ce jour-là.

## Lancer un collecteur

Il faut [uv](https://docs.astral.sh/uv/) et Python 3.12.

```sh
uv run sillage collect eurostat-namq-10-gdp   # télécharge une source (les noms sont dans sources.yaml)
uv run sillage economie                       # calcule la page, et s'arrête si un contrôle échoue
uv run sillage publish --only economie --dry-run   # compare avec le magasin public, n'écrit rien
```

La liste des commandes : `uv run sillage --help`. Le détail de chaque page est dans [`docs/reference.md`](docs/reference.md).
Pour publier pour de vrai, il faut la clé du magasin public ; elle n'est pas dans ce dépôt (voir ci-dessous).

## Comment ça se met à jour

Des tâches GitHub (dossier `.github/workflows`) tournent toutes seules, chacune à son rythme : contrats chaque dimanche,
économie deux fois par semaine, médias chaque jour, et ainsi de suite. Un veilleur (`fraicheur`) prévient quand un fichier est en retard.
Seules les tâches lancées **à la main** ou **par le calendrier** publient. Une proposition de modification (pull request) lance
les mêmes contrôles « à blanc » : sans clé, sans rien écrire.

## Ce que ce dépôt ne fait pas

- **Aucune piste.** Les règles de `src/sillage/regles` décrivent des situations à regarder ; leur résultat n'est jamais publié ici, seulement compté.
- **Aucun nom de personne.** Les contrôles refusent un texte qui pourrait nommer un particulier.
- **Aucune note, aucun classement, aucun jugement.** Un chiffre est donné avec sa source, sa date et ses limites.
- **Aucune écriture sur un serveur privé.** Ce dépôt ne contient aucun secret et ne parle à aucun pod.

## Contribuer, signaler

Un chiffre vous semble faux ? Ouvrez une demande avec l'adresse de la source officielle. Une faille ou une donnée personnelle publiée
par erreur : voir [`SECURITY.md`](SECURITY.md). Licence du code : [MIT](LICENSE). Les données gardent la licence de leur source.
