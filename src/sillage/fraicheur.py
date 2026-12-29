"""`sillage fraicheur`: le veilleur. Lit le magasin publié et dit quel fichier du site est en retard.

Un seul endroit déclare le délai maximum de chaque groupe : `RULES`. Chaque jour, `fraicheur.yml` compare la date de
chaque fichier publié (son champ `generatedAt`) à ce délai. Un fichier en retard fait échouer la commande, avec une
phrase claire ; GitHub prévient alors le propriétaire. Le tableau `out/pages/fraicheur.json` (groupe, dernière mise à
jour, rythme, statut) est écrit à chaque fois, pour être publié plus tard.

Le délai est plus long que le rythme du travail qui met le groupe à jour : un travail manqué une fois ne déclenche rien,
deux fois de suite oui. Quand la date du fichier est celle de la source (Eurostat pour `pays`), le délai suit la source.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path

import httpx

from .config import OUT, USER_AGENT
# `publish` (and all it pulls in) is read only by `read` and `run`: the contracts service carries this file, `config.py`
# and nothing else of the package (service/Dockerfile), and reads the store itself.

FILE = OUT / "pages" / "fraicheur.json"
VERSION = 1


@dataclass(frozen=True)
class Rule:
    file: str          # le fichier du magasin dont la date fait foi
    label: str         # ce que le groupe contient, en français simple
    rhythm: str        # rythme réel du travail qui le met à jour
    source: str        # rythme de la source de données
    max_days: int      # délai maximum entre la date du fichier et aujourd'hui


# Le seul endroit où ces délais sont écrits. Un groupe publié sans règle ici fait échouer le test.
RULES: dict[str, Rule] = {
    "economie": Rule("economie.json", "Économie : croissance, chômage, récessions", "deux fois par semaine",
                     "Eurostat, plusieurs fois par mois", 8),
    "pays": Rule("pays.json", "Le pays en quelques chiffres (dix séries Eurostat)", "deux fois par semaine",
                 "Eurostat ; la date du fichier est celle d'Eurostat, pas celle du travail", 40),
    "aggregates": Rule("meta.json", "Contrats publics, entreprises, budget, dépenses publiques", "une fois par semaine",
                       "les sources du budget et des contrats changent au mois, la dépense publique à l'année", 12),
    "radar": Rule("radar.json", "Radar : décisions de Bordeaux et de la Métropole, biens publics", "une fois par semaine",
                  "délibérations en continu, répertoire des élus au fil des changements, biens à l'année", 9),
    "medias": Rule("medias.json", "Médias : médias suivis, propriété, vérifications", "chaque jour",
                   "flux publics des médias qui permettent la lecture, en continu", 3),
    "medias-historique": Rule("medias-historique.json", "Médias : nombre d'articles par jour et par rubrique",
                              "chaque jour", "flux publics des médias qui permettent la lecture, en continu", 3),
    "votes": Rule("votes.json", "Votes des groupes de l'Assemblée", "chaque jour",
                  "Assemblée nationale, après chaque scrutin public", 3),
    "aides-presse": Rule("aides-presse.json", "Aides publiques à la presse", "une fois par mois",
                         "annuelle (le ministère ajoute une année à la fois)", 45),
    "communes": Rule("communes.json", "Comptes de toutes les communes", "une fois par mois",
                     "annuelle (l'Observatoire des finances locales ajoute une année)", 45),
    "carte": Rule("carte.json", "La carte de l'argent public", "une fois par semaine",
                  "contrats en continu, comptes des communes et dépenses du pays à l'année", 12),
    "innovation-mesures": Rule("innovation-mesures.json", "Innovation : mesures de progrès par domaine", "une fois par semaine",
                               "annuelle pour la plupart, à des dates différentes selon la source", 9),
    "arbre": Rule("arbre.json", "Innovation : l'arbre qui pousse tout seul (huit domaines)", "un domaine par jour (deux le dimanche)",
                  "OpenAlex en continu, Wikidata en continu, CORDIS chaque mois", 12),
    "propriete": Rule("propriete.json", "Qui contrôle les entreprises suivies (liens de propriété GLEIF)", "une fois par semaine",
                      "GLEIF publie une copie complète chaque jour", 12),
    "possede": Rule("possede.json", "Qui possède la France ? Vue d'ensemble (titres, dividendes, contrôle étranger)", "une fois par semaine",
                    "annuelle ou trimestrielle selon le jeu Eurostat ; chiffres lus à la main à chaque nouveau bulletin", 9),
}


def _fr_age(days: float) -> str:
    return "moins d'un jour" if days < 1 else f"{int(days)} jour{'s' if int(days) > 1 else ''}"


def _stamp(doc) -> dt.datetime | None:
    value = doc.get("generatedAt") if isinstance(doc, dict) else None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
    except ValueError:
        return None


def judge(documents: dict[str, object], now: dt.datetime) -> list[dict]:
    """Une ligne par groupe. `documents` : groupe -> contenu du fichier daté, ou None s'il n'est pas dans le magasin."""
    rows = []
    for group, rule in RULES.items():
        doc = documents.get(group)
        when = _stamp(doc)
        row = {"group": group, "label": rule.label, "file": rule.file, "lastUpdate": None, "ageDays": None,
               "rhythm": rule.rhythm, "source": rule.source, "maxDays": rule.max_days}
        if doc is None:
            row |= {"status": "absent", "message": f"{rule.file} n'est pas dans le magasin publié (groupe « {group} »)."}
        elif when is None:
            row |= {"status": "sans-date", "message": f"{rule.file} n'a pas de date de mise à jour lisible (groupe « {group} »)."}
        else:
            age = (now - when).total_seconds() / 86400
            row |= {"lastUpdate": when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ageDays": round(age, 1)}
            if age > rule.max_days:
                row |= {"status": "en-retard", "message":
                        f"« {rule.label} » ({rule.file}) n'a pas été mis à jour depuis {_fr_age(age)} : "
                        f"le délai maximum est de {rule.max_days} jours (rythme prévu : {rule.rhythm}). "
                        f"Regardez les dernières exécutions du travail « {group} » sur GitHub."}
            else:
                row |= {"status": "a-jour", "message": f"À jour ({_fr_age(age)}, maximum {rule.max_days} jours)."}
        rows.append(row)
    return rows


def summary(rows: list[dict]) -> str:
    """Une phrase en français simple : tout va bien, ou quels groupes sont en retard et depuis combien de temps."""
    late = [r for r in rows if r["status"] != "a-jour"]
    if not late:
        return f"Tout est à jour : les {len(rows)} groupes de données respectent leur délai."

    def one(r: dict) -> str:
        if r["status"] == "en-retard":
            return f"{r['label']} ({_fr_age(r['ageDays'])} sans mise à jour, maximum {r['maxDays']} jours)"
        return f"{r['label']} ({'fichier absent' if r['status'] == 'absent' else 'date illisible'})"

    shown = "; ".join(one(r) for r in late[:3]) + (f" ; et {len(late) - 3} autre{'s' if len(late) > 4 else ''}" if len(late) > 3 else "")
    return f"{len(late)} groupe{'s' if len(late) > 1 else ''} sur {len(rows)} en retard : {shown}."


def table(rows: list[dict], now: dt.datetime) -> bytes:
    shown = [{k: r[k] for k in ("group", "label", "lastUpdate", "ageDays", "rhythm", "source", "maxDays", "status")}
             for r in rows]
    doc = {"version": VERSION, "generatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "groups": shown}
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def read(base: str, client: httpx.Client) -> dict[str, object]:
    """Le fichier daté de chaque groupe, lu dans le magasin publié. Une lecture qui échoue est une erreur, jamais « absent »."""
    from . import publish

    live = publish.read_live(client, base)
    if live is None:
        raise publish.PublishError("le magasin ne contient pas encore de current.json")
    return {group: publish.live_json(client, base, live["files"], rule.file) for group, rule in RULES.items()}


def run(dest: Path | None = None, now: dt.datetime | None = None, documents: dict | None = None) -> tuple[list[dict], int]:
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0)
    if documents is None:
        from . import publish

        base = os.environ.get("SILLAGE_DATA_URL", "").rstrip("/")
        if not base:
            raise publish.PublishError("la variable SILLAGE_DATA_URL (adresse du magasin publié) n'est pas définie")
        with httpx.Client(timeout=60, headers={"user-agent": USER_AGENT}) as client:
            documents = read(base, client)
    rows = judge(documents, now)
    path = dest or FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(table(rows, now))
    return rows, sum(r["status"] != "a-jour" for r in rows)
