"""The data house, for the pod: what is known about an organisation, a search over every table, the leads, what the house holds.

The tables are the public Parquet files of the store (pointer `maison.json`), read where they lie on this server's disk:
nothing is copied into memory. The LEADS are different: they name organisations, so they are never in the store. They are
computed here, at load, from those public tables by the rules of src/sillage/regles, kept in this process, and answered only
with a key (every /v1 route has one). Only the leads' identifiers and the day each was first listed are written to disk.

Questions are fixed, values are bound, a visitor's text is never SQL.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import duckdb
import httpx

import questions
from data import FOLD, NotReady, TooSlow
from sillage import pistes

log = logging.getLogger("contrats")
MEMORY = os.environ.get("MAISON_MEMORY", "50MB")            # the tables are read from disk, not held (measured: 128 to 178 MB for the whole process)
PISTES_MEMORY = os.environ.get("MAISON_PISTES_MEMORY", "50MB")
CHECK_EVERY = 900
QUERY_SECONDS = 5.0
TABLES = ("organisations", "argent", "lieux", "decisions", "propriete")
SEEN = "pistes-vues.json"
LEAD_ID = re.compile(r"[a-z0-9-]{8,90}")
TOP = 10
LECTURE = ("Une piste décrit une situation dans les données, à examiner. Ce n'est ni une accusation ni un constat de faute : "
           "chaque piste donne ses preuves, son calcul et les explications ordinaires possibles. Elle ne concerne aucune personne et n'a pas de note.")
LIMITS = [
    "Les montants plafonds, les accords-cadres et les montants aberrants sont montrés, jamais additionnés (colonne montant_fiable = montants déclarés seulement).",
    "Le nom d'une entreprise n'est donné que si son numéro est celui d'une société dont la fiche est publique ; sinon la ligne n'a pas de nom.",
    "Les aides n'ont pas de payeur identifié par un numéro : seul le nom de l'autorité qui les verse est connu.",
    "Les pistes sont calculées ici à chaque nouvelle version des tables ; elles ne sont publiées nulle part.",
]


class Maison:
    def __init__(self, base: str, folder: Path):
        self.base, self.folder = base.rstrip("/"), folder
        self.info: dict | None = None
        self.leads: list[dict] = []
        self.reports: list[dict] = []
        self.leads_error: str | None = None
        self.first_list = False
        self._con: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self._con is not None

    # ---- loading

    def refresh(self) -> bool:
        """Load the published tables if they are not the ones in use. True when a new version was swapped in."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with httpx.Client(timeout=120, headers={"user-agent": "sillage-contrats/0.1"}, follow_redirects=True) as client:
            r = client.get(f"{self.base}/maison.json")
            if r.status_code == 404:
                return False  # not published yet
            r.raise_for_status()
            info = r.json()
            if info.get("version") != 1 or not isinstance(info.get("files"), dict):
                raise ValueError("maison.json is not version 1")
            tag = hashlib.sha256(json.dumps(info["files"], sort_keys=True).encode()).hexdigest()[:16]
            if self.info and self.info["tag"] == tag:
                return False
            target = self.folder / f"maison-{tag}"
            part = self.folder / "download"
            shutil.rmtree(part, ignore_errors=True)
            part.mkdir()
            for t, path in info["files"].items():
                digest = hashlib.sha256()
                with client.stream("GET", f"{self.base}/{path}") as s, (part / f"{t}.parquet").open("wb") as out:
                    s.raise_for_status()
                    for chunk in s.iter_bytes():
                        digest.update(chunk)
                        out.write(chunk)
                if digest.hexdigest() != info["tables"][t]["sha256"]:
                    shutil.rmtree(part, ignore_errors=True)
                    raise ValueError(f"{t}: the downloaded file is not the one the pointer describes")
        shutil.rmtree(target, ignore_errors=True)
        part.rename(target)
        self.load(target, info | {"tag": tag})
        return True

    def load(self, folder: Path, info: dict) -> None:
        con = duckdb.connect(config={"memory_limit": MEMORY, "threads": 1})
        for t in info["files"]:
            if t not in TABLES:
                raise ValueError(f"unknown table {t}")
            con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{folder / (t + '.parquet')}')")
            rows = con.execute(f"SELECT count(*) FROM {t}").fetchall()[0][0]
            if rows != info["tables"][t]["rows"]:
                raise ValueError(f"{t}: {rows} rows read, {info['tables'][t]['rows']} announced")
        # nothing but this folder can be read from now on, and the settings can no longer be changed
        con.execute(f"SET allowed_directories=['{folder}']")
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        leads, reports, error = [], [], None
        try:
            leads, reports = pistes.run(folder, addresses=info.get("adresses", {}), today=dt.date.today(), memory=PISTES_MEMORY)
        except Exception as exc:  # noqa: BLE001  a rule that breaks must not take the tables down
            error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("pistes failed: %s", error)
        seen_file = self.folder / SEEN
        seen = json.loads(seen_file.read_text()) if seen_file.exists() else {}
        first = not seen_file.exists()
        record = pistes.mark_new(leads, seen, dt.date.today())
        if not error:
            seen_file.write_text(json.dumps({**seen, **record}))  # ids and days only: no name, no figure
        with self._lock:
            old, self._con, self.info = self._con, con, info
            self.leads, self.reports, self.leads_error, self.first_list = leads, reports, error, first
        if old is not None:
            threading.Timer(QUERY_SECONDS * 2, old.close).start()
        for other in self.folder.glob("maison-*"):
            if other != folder:
                shutil.rmtree(other, ignore_errors=True)
        log.info("house loaded: %s, %d leads", {t: v["rows"] for t, v in info["tables"].items()}, len(leads))

    def follow(self, contracts_ready=lambda: True) -> None:
        """Forever: look at the pointer, load what is new. Waits for the contracts first (memory: one load at a time)."""
        wait = 0.0
        while True:
            time.sleep(wait)
            try:
                if not contracts_ready():
                    wait = 5.0
                    continue
                self.refresh()
                wait = CHECK_EVERY
            except Exception as exc:  # noqa: BLE001
                log.warning("house refresh failed: %s", exc)
                wait = min(CHECK_EVERY, max(10.0, wait * 2)) if self.info is None else CHECK_EVERY

    # ---- reading

    def ask(self, sql: str, params: list | None = None) -> list[dict]:
        with self._lock:
            if self._con is None:
                raise NotReady
            cur = self._con.cursor()
        timer = threading.Timer(QUERY_SECONDS, cur.interrupt)
        timer.start()
        try:
            cur.execute(sql, params or [])
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]
        except duckdb.InterruptException:
            raise TooSlow from None
        finally:
            timer.cancel()
            cur.close()

    def has(self, table: str) -> bool:
        return bool(self.info and table in self.info["files"])


# ─── the fixed questions ──────────────────────────────────────────────────────

def siren_of(value: str) -> str:
    v = re.sub(r"\s", "", value)
    if not (v.isascii() and v.isdigit() and len(v) in (9, 14)):
        raise questions.Bad("siren : 9 chiffres attendus (un siret de 14 chiffres est ramené à son siren)")
    return v[:9]


def organisation_questions(siren: str, has_propriete: bool) -> dict[str, tuple[str, list]]:
    q: dict[str, tuple[str, list]] = {
        "organisation": ("SELECT siren, nom, departement, acheteur, titulaire, commune, beneficiaire_aide, representant_interets "
                         "FROM organisations WHERE siren = ?", [siren]),
        "recu": ("SELECT annee, titre, source, nature, sum(lignes) AS lignes, sum(montant_fiable) AS montant_fiable, "
                 "sum(lignes_non_additionnees) AS lignes_non_additionnees, max(montant_montre_max) AS montant_montre_max "
                 "FROM argent WHERE receveur_siren = ? GROUP BY ALL ORDER BY annee DESC NULLS LAST, titre, source", [siren]),
        "paye": ("SELECT annee, titre, source, nature, sum(lignes) AS lignes, sum(montant_fiable) AS montant_fiable "
                 "FROM argent WHERE payeur_siren = ? GROUP BY ALL ORDER BY annee DESC NULLS LAST, titre, source", [siren]),
        "acheteurs_principaux": (
            "SELECT a.payeur_siren AS siren, o.nom, sum(a.lignes) AS contrats, sum(a.montant_fiable) AS montant_fiable "
            "FROM argent a LEFT JOIN organisations o ON o.siren = a.payeur_siren "
            "WHERE a.receveur_siren = ? AND a.titre = 'contrat' AND a.payeur_siren IS NOT NULL GROUP BY ALL "
            f"ORDER BY montant_fiable DESC, contrats DESC, siren LIMIT {TOP}", [siren]),
        "fournisseurs_principaux": (
            "SELECT a.receveur_siren AS siren, o.nom, sum(a.lignes) AS contrats, sum(a.montant_fiable) AS montant_fiable "
            "FROM argent a LEFT JOIN organisations o ON o.siren = a.receveur_siren "
            "WHERE a.payeur_siren = ? AND a.titre = 'contrat' AND a.receveur_siren IS NOT NULL GROUP BY ALL "
            f"ORDER BY montant_fiable DESC, contrats DESC, siren LIMIT {TOP}", [siren]),
        "financeurs_des_aides": (
            "SELECT payeur_nom AS autorite, titre, source, sum(lignes) AS lignes, sum(montant_fiable) AS montant_fiable "
            "FROM argent WHERE receveur_siren = ? AND titre <> 'contrat' GROUP BY ALL "
            f"ORDER BY montant_fiable DESC, autorite LIMIT {TOP}", [siren]),
        "comptes": ("SELECT code, nom, departement, annee, population, depenses, fonctionnement, equipement, dette, fusion "
                    "FROM lieux WHERE siren = ? ORDER BY annee DESC LIMIT 8", [siren]),
        "decisions": ("SELECT date, type, titre, resultat, source, adresse FROM decisions WHERE siren = ? "
                      f"ORDER BY date DESC, id LIMIT {TOP}", [siren]),
        "decisions_nombre": ("SELECT count(*) AS n FROM decisions WHERE siren = ?", [siren]),
    }
    if has_propriete:
        # Two questions kept apart: who CONTROLS (accounting, GLEIF) and who DIRECTS (annuaire). Never one list.
        cols = "siren, lei, nom, relation, mere_lei, mere_nom, mere_pays, mere_siren, raison_absence, date, qualite, source"
        ctl = "source = 'gleif' AND relation IN ('directe', 'ultime')"
        drc = "source = 'annuaire' AND relation IN ('dirigee-par', 'administree-par')"
        q["controlee_par"] = (f"SELECT {cols} FROM propriete WHERE siren = ? AND {ctl} ORDER BY date DESC NULLS LAST, mere_nom LIMIT 20", [siren])
        q["controle"] = (f"SELECT {cols} FROM propriete WHERE mere_siren = ? AND {ctl} ORDER BY nom LIMIT 20", [siren])
        q["dirigee_par"] = (f"SELECT {cols} FROM propriete WHERE siren = ? AND {drc} ORDER BY relation, mere_nom LIMIT 20", [siren])
        q["dirige"] = (f"SELECT {cols} FROM propriete WHERE mere_siren = ? AND {drc} ORDER BY nom LIMIT 20", [siren])
    return q


def search_questions(p: Mapping[str, str]) -> tuple[dict[str, tuple[str, list]], list[str]]:
    known = {"q", "taille", "table"}
    if unknown := sorted(set(p) - known):
        raise questions.Bad(f"paramètre inconnu : {', '.join(x[:30] for x in unknown[:5])}. Connus : {', '.join(sorted(known))}")
    q = p.get("q", "").strip()
    if not q:
        raise questions.Bad("q : le texte à chercher est obligatoire")
    if len(q) > 200:
        raise questions.Bad("q : 200 caractères au plus")
    words = list(dict.fromkeys(questions.fold(q)))[:8]
    if not words or max(map(len, words)) < 2:
        raise questions.Bad("q : au moins un mot de deux lettres")
    size = questions._int(p, "taille", 10, 1, 50)
    only = p.get("table")
    if only is not None and only not in ("organisations", "decisions", "lieux", "aides"):
        raise questions.Bad("table : organisations, decisions, lieux ou aides")
    values = [f" {w}" for w in words]

    def cond(column: str) -> str:
        return " AND ".join(f"contains(' ' || {column}, ?)" for _ in words)

    out: dict[str, tuple[str, list]] = {}
    if only in (None, "organisations"):
        out["organisations"] = (f"SELECT siren, nom, departement, acheteur, titulaire, commune FROM organisations WHERE nom IS NOT NULL AND {cond('mots')} "
                                f"ORDER BY acheteur DESC, titulaire DESC, nom, siren LIMIT {size}", values)
    if only in (None, "decisions"):
        out["decisions"] = (f"SELECT date, type, siren, lieu, titre, resultat, source, adresse FROM decisions WHERE titre IS NOT NULL AND {cond('mots')} "
                            f"ORDER BY date DESC, id LIMIT {size}", values)
    if only in (None, "lieux"):
        out["lieux"] = (f"SELECT code, nom, departement, siren, derniere_annee FROM (SELECT code, nom, departement, siren, max(annee) AS derniere_annee, "
                        f"{FOLD.format('nom')} AS mots FROM lieux GROUP BY code, nom, departement, siren) WHERE {cond('mots')} ORDER BY nom, code LIMIT {size}", values)
    if only in (None, "aides"):
        out["aides"] = (f"SELECT autorite, titre, source, sum(lignes) AS lignes, sum(montant_fiable) AS montant_fiable FROM "
                        f"(SELECT payeur_nom AS autorite, {FOLD.format('payeur_nom')} AS mots, titre, source, lignes, montant_fiable FROM argent "
                        f"WHERE payeur_nom IS NOT NULL) WHERE {cond('mots')} GROUP BY ALL ORDER BY montant_fiable DESC, autorite LIMIT {size}", values)
    return out, words


# ─── the answers ──────────────────────────────────────────────────────────────

def context(m: Maison) -> dict:
    i = m.info or {}
    return {"donnees_du": i.get("generatedAt"), "limites": LIMITS}


def lead_line(lead: dict) -> dict:
    return {"id": lead["id"], "regle": lead["regle"], "phrase": lead["phrase"], "siren": lead["siren"], "lieu": lead["lieu"],
            "date": lead["date"], "nouvelle": lead["nouvelle"], "vue_depuis": lead["vue_depuis"], "preuves": len(lead["preuves"])}


def lead_list(m: Maison, p: Mapping[str, str]) -> dict:
    known = {"regle", "siren", "lieu", "nouvelle", "page", "taille"}
    if unknown := sorted(set(p) - known):
        raise questions.Bad(f"paramètre inconnu : {', '.join(x[:30] for x in unknown[:5])}. Connus : {', '.join(sorted(known))}")
    rules = {r["regle"] for r in m.reports}
    if (v := p.get("regle")) is not None and v not in rules:
        raise questions.Bad(f"regle : {', '.join(sorted(rules))}")
    siren = siren_of(p["siren"]) if p.get("siren") else None
    if (v := p.get("lieu")) is not None and not re.fullmatch(r"\d{5}|2[AB]\d{3}", v):
        raise questions.Bad("lieu : un code de commune à 5 caractères (33063)")
    if p.get("nouvelle") not in (None, "oui"):
        raise questions.Bad("nouvelle : oui, ou rien")
    size, page = questions._int(p, "taille", 20, 1, 100), questions._int(p, "page", 1, 1, 100_000)
    chosen = [x for x in m.leads if (not p.get("regle") or x["regle"] == p["regle"]) and (not siren or x["siren"] == siren)
              and (not p.get("lieu") or x["lieu"] == p["lieu"]) and (p.get("nouvelle") != "oui" or x["nouvelle"])]
    chosen.sort(key=lambda x: (not x["nouvelle"], x["regle"], x["id"]))
    return {"total": len(chosen), "page": page, "taille": size, "pistes": [lead_line(x) for x in chosen[(page - 1) * size: page * size]],
            "regles": m.reports, "premiere_liste": m.first_list, "erreur_de_calcul": m.leads_error, "lecture": LECTURE, **context(m)}


def lead_one(m: Maison, lead_id: str) -> dict | None:
    if not LEAD_ID.fullmatch(lead_id):
        raise questions.Bad("identifiant de piste : lettres minuscules, chiffres et tirets")
    lead = next((x for x in m.leads if x["id"] == lead_id), None)
    return None if lead is None else {"piste": lead, "lecture": LECTURE, **context(m)}


def tables_answer(m: Maison) -> dict:
    i = m.info or {}
    return {"tables": [{"nom": t, "lignes": v["rows"], "octets": v["bytes"], "part_sans_cle": v.get("sansCle", {})} for t, v in i.get("tables", {}).items()],
            "propriete": i.get("propriete"), "sources": i.get("sources", {}), "titres_masques": i.get("titresMasques"),
            "pistes": {"regles": m.reports, "total": len(m.leads), "nouvelles": sum(1 for x in m.leads if x["nouvelle"]),
                       "erreur_de_calcul": m.leads_error},
            "cles": {"organisations": "siren", "argent": "payeur_siren, receveur_siren, annee", "lieux": "code (commune), departement",
                     "decisions": "date, siren si connu", "propriete": "siren, lei"},
            "produit_le": i.get("generatedAt"), "limites": LIMITS}
