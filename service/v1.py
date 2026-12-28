"""What /v1 adds to the public questions: the map (buyers, départements), the innovation measures, the watcher, the jobs.

Each function returns the body to answer, or raises Refuse. The key, the throttle and the error mapping are in app.py.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from acces import Keys
from magasin import Magasin
from sillage import fraicheur
from travaux import TRAVAUX, GitHubError, Travaux

DEPARTMENT = re.compile(r"\d{2,3}|2[AB]")  # as the map writes them; the map itself says which exist
SLUG = re.compile(r"[a-z0-9-]{1,60}")
YEARS = re.compile(r"\d{4}")
KIND = {"mairie": "mairie", "collectivite": "collectivité", "sante": "santé", "ecole": "école ou université", "logement": "logement",
        "etat": "État", "autre": "autre"}
KEPT_BUYERS = 10
# which copy of the rules this image carries: the same fingerprint as `sha256sum src/sillage/fraicheur.py | cut -c1-12` in the repository
RULES_FILE = hashlib.sha256(Path(fraicheur.__file__).read_bytes()).hexdigest()[:12]


class Refuse(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


class V1:
    def __init__(self, keys: Keys, magasin: Magasin, travaux: Travaux, transport: httpx.AsyncBaseTransport | None = None):
        self.keys, self.magasin, self.travaux, self.transport = keys, magasin, travaux, transport
        self.clock = lambda: dt.datetime.now(dt.timezone.utc)
        self.http: httpx.AsyncClient | None = None

    @classmethod
    def from_env(cls, base: str) -> V1:
        return cls(Keys(os.environ.get("SILLAGE_CLES", "")), Magasin(base),
                   Travaux(os.environ.get("SILLAGE_GITHUB_TOKEN", ""), os.environ.get("SILLAGE_GITHUB_DEPOT", "Synap-core/sillage-donnees"),
                           os.environ.get("SILLAGE_GITHUB_BRANCHE", "main")))

    async def start(self) -> None:
        self.http = httpx.AsyncClient(timeout=20, transport=self.transport, headers={"user-agent": "sillage-collector"})
        self.magasin.http = self.travaux.http = self.http

    async def stop(self) -> None:
        if self.http:
            await self.http.aclose()


def pick(d: dict, *names: str) -> dict:
    return {k: d[k] for k in names if k in d}


def year_totals(years: dict) -> dict:
    """{year: [works, supplies, services, contracts]} -> {year: {...euros, nombre, total}}"""
    return {y: {"travaux": s[0], "fournitures": s[1], "services": s[2], "total": s[0] + s[1] + s[2], "nombre": s[3]}
            for y, s in sorted(years.items())}


def holders(rows: list) -> list[dict]:
    return [{"siren": h["siren"], "nom": h["name"], "montant": h["amount"], "contrats": h["contracts"]} for h in rows]


def carte_source(main: dict) -> dict:
    return {"donnees_du": main.get("generatedAt"), "sources": [pick(s, "label", "publisher", "date", "licence", "url") for s in main.get("sources", [])],
            "limites": main.get("limits", [])}


async def carte_main(v1: V1) -> dict:
    main = await v1.magasin.json_file("carte.json")
    if main is None:
        raise Refuse("La carte n'est pas encore publiée.", 503)
    return main


async def departement(v1: V1, code: str) -> dict:
    code = code.upper()
    if not DEPARTMENT.fullmatch(code):
        raise Refuse("Code de département : deux chiffres (33), 2A ou 2B, ou trois chiffres pour l'outre-mer (971).")
    main = await carte_main(v1)
    row = next((d for d in main["departments"] if d["code"] == code), None)
    if row is None:
        raise Refuse("Ce département n'est pas dans la carte.", 404)
    file = await v1.magasin.json_file(f"carte/{code}.json") or {"buyers": []}
    buyers = file["buyers"]
    ranked = [{"siret": b["siret"], "nom": b["name"], "type": KIND.get(b["kind"], b["kind"]), "commune": b["commune"],
               "total_declare": sum(sum(s[:3]) for s in b["years"].values()), "contrats": sum(s[3] for s in b["years"].values())}
              for b in buyers[:KEPT_BUYERS]]
    names = main["years"]
    return {"departement": {"code": code, "nom": row["name"]},
            "contrats_par_annee": year_totals(row["contracts"]),
            "plus_gros_titulaires": holders(row["top"]),
            "acheteurs": {"nombre": len(buyers), "les_plus_importants": ranked},
            "comptes_des_communes": {"annees": names, **{k: dict(zip(names, row[k])) for k in ("population", "depenses", "equipement", "dette")}},
            **carte_source(main)}


async def acheteur(v1: V1, siret: str, dep: str | None, find_dept: Callable[[str], Awaitable[list[str]]]) -> dict:
    siret = re.sub(r"\s", "", siret)
    if not re.fullmatch(r"\d{14}", siret):
        raise Refuse("Le numéro d'un acheteur a 14 chiffres (siret).")
    if dep is not None:
        dep = dep.upper()
        if not DEPARTMENT.fullmatch(dep):
            raise Refuse("Code de département : deux chiffres (33), 2A ou 2B, ou trois chiffres pour l'outre-mer (971).")
    main = await carte_main(v1)
    for code in [dep] if dep else await find_dept(siret):
        file = await v1.magasin.json_file(f"carte/{code}.json")
        b = next((b for b in (file or {"buyers": []})["buyers"] if b["siret"] == siret), None)
        if b:
            years = year_totals(b["years"])
            return {"acheteur": {"siret": siret, "nom": b["name"], "type": KIND.get(b["kind"], b["kind"]), "commune": b["commune"], "departement": code,
                                 "position": dict(zip(("longitude", "latitude"), b["at"])) if b["at"] else None},
                    "contrats_par_annee": years, "total_declare": sum(y["total"] for y in years.values()),
                    "contrats": sum(y["nombre"] for y in years.values()), "plus_gros_titulaires": holders(b["top"]),
                    "voir_aussi": f"/v1/contrats?acheteur={siret}", **carte_source(main)}
    raise Refuse("Cet organisme n'est pas dans la carte : aucun contrat déclaré avec un montant exploitable dans la période, "
                 "ou son département est inconnu (ajoutez departement=).", 404)


def measure_row(m: dict, series: bool) -> dict:
    row = pick(m, "id", "title", "question", "unit", "unitLabel", "latest", "speed", "comparison", "meaning", "limit")
    row["source"] = pick(m.get("source", {}), "label", "publisher", "licence", "date", "url")
    if series:
        row |= {"annees": m["years"], "series": [pick(s, "id", "label", "values") for s in m["series"]]}
    return row


async def innovation(v1: V1, domain: str | None, measure: str | None, series: bool) -> dict:
    for value in (domain, measure):
        if value is not None and not SLUG.fullmatch(value):
            raise Refuse("domaine et mesure : lettres minuscules, chiffres et tirets seulement.")
    doc = await v1.magasin.json_file("innovation-mesures.json")
    if doc is None:
        raise Refuse("Les mesures d'innovation ne sont pas encore publiées.", 503)
    out = []
    for d in [*doc["domains"], doc["overall"]]:
        if domain and d["slug"] != domain:
            continue
        for m in d["measures"]:
            if not measure or m["id"] == measure:
                out.append({"domaine": d["slug"], "domaine_titre": d["title"]} | measure_row(m, series))
    if (domain or measure) and not out:
        raise Refuse("Aucune mesure ne correspond à ce domaine ou à cet identifiant.", 404)
    return {"mesures": out, "domaines": [{"slug": d["slug"], "titre": d["title"]} for d in doc["domains"]],
            "donnees_du": doc["generatedAt"], "limites": doc.get("limits", []),
            "lecture": "Chaque mesure dit si un domaine progresse : valeur la plus récente (latest), vitesse sur quelques années (speed) et comparaison (comparison)."}


async def freshness(v1: V1, now: dt.datetime | None = None) -> dict:
    """The watcher's own rules (sillage.fraicheur.RULES), applied to the stamp of each published file."""
    now = (now or v1.clock()).replace(microsecond=0)
    documents: dict[str, object] = {}
    for group, rule in fraicheur.RULES.items():
        published, stamp = await v1.magasin.stamp(rule.file)
        documents[group] = ({"generatedAt": stamp} if stamp else {}) if published else None
    rows = fraicheur.judge(documents, now)
    late = [r for r in rows if r["status"] != "a-jour"]
    return {"ok": not late, "nombre_en_retard": len(late), "retards": [pick(r, "group", "label", "file", "status", "lastUpdate", "ageDays", "maxDays", "rhythm", "message") for r in late],
            "groupes": [pick(r, "group", "label", "status", "lastUpdate", "ageDays", "maxDays") for r in rows],
            "resume": fraicheur.summary(rows), "verifie_le": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "regles_de_l_image": {"groupes": len(fraicheur.RULES), "empreinte": RULES_FILE}}


async def jobs(v1: V1) -> dict:
    return await v1.travaux.liste()


async def start_job(v1: V1, name: str, publish: str | None) -> dict:
    if name not in TRAVAUX:
        raise Refuse(f"Travail inconnu. Travaux possibles : {', '.join(TRAVAUX)}.", 404)
    if publish not in (None, "oui", "non"):
        raise Refuse("publier : oui ou non (non par défaut : le travail tourne à blanc).")
    try:
        return await v1.travaux.start(name, publish == "oui")
    except GitHubError as exc:
        raise Refuse(exc.message, exc.status) from None
