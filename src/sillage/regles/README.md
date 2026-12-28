# Les règles de pistes

Une règle = un fichier `<identifiant>.toml` ici. Ajouter une règle ne demande rien d'autre : le moteur (`src/sillage/pistes.py`) lit le dossier.

| Clé | Rôle |
|---|---|
| `id` | le même que le nom du fichier : lettres minuscules, chiffres, tirets |
| `titre`, `cherche` | ce que la règle cherche, en une phrase |
| `besoin` | les tables lues : `organisations`, `argent`, `lieux`, `decisions`, `propriete`. Si une table manque, la règle est « non évaluée », jamais « rien trouvé » |
| `explications` | les explications ordinaires possibles, qui accompagnent chaque piste |
| `phrase` | le gabarit de la phrase neutre. `{colonne}` vient du SQL ; `{colonne_fr}` écrit un nombre à la française, `{colonne_pct}` une part en pour cent |
| `sql` | une requête qui ne lit que : une ligne par situation, avec `cle` (ce qui fait que c'est la même situation la semaine suivante), `siren`, `lieu` (vides si sans objet), puis les chiffres du calcul. `$nom` est un seuil |
| `preuves` | une requête sur la table `pistes` (le résultat de `sql`) qui rend `cle`, `ligne` (JSON) et `adresse` (l'adresse officielle de la source) |
| `[seuils.<nom>]` | `valeur` et `origine` : d'où vient le nombre (un choix, avec pourquoi, ou une source). Sans `origine`, la règle est refusée |

Les tables vues par les règles s'ajoutent `groupes` (un SIREN et son groupe, avec le pays de la mère) et les macros `adresse_source(source)` et `adresse_org(siren)`.

**Ce qu'une règle ne fait jamais** : nommer une personne, noter, classer, employer un mot accusateur (la liste est dans `pistes.py` et dans `check.py`). Le moteur refuse un fichier ou une phrase qui en contient un.
**Montants** : on ne lit que `montant_fiable`. Les plafonds et les montants aberrants ne sont jamais additionnés.
**Taille** : une règle qui rend plus de 5 000 situations échoue (« trop large ») : son seuil ne filtre pas.
**Avant d'ajouter une règle** : lire 10 pistes à la main, écrire dans le fichier ce qui est banal et resserrer le seuil. Les lectures restent hors de ce dépôt : elles nomment des organisations.
