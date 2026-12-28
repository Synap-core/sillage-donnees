"""Read-only HTTP questions over every public contract. GET only, JSON only, no SQL from outside.

    /contrats              search, filter, sort (q, acheteur, titulaire, departement, domaine, annee, du, au, min, max,
                           montant, a_verifier, offre_unique, tri, page, taille)
    /contrats/{siret}/{id} one contract, every holder
    /compter?par=          totals by annee, departement, acheteur, titulaire, domaine, procedure (same filters)
    /                      what this is, and the parameters
    /sante                 200 once a file is loaded

    /v1/...                the same three questions, plus /v1/acheteurs/{siret}, /v1/departements/{code}, /v1/innovation,
                           /v1/fraicheur, /v1/travaux (GET) and /v1/travaux/{nom} (POST), and the data house:
                           /v1/organisations/{siren}, /v1/chercher?q=, /v1/pistes, /v1/pistes/{id}, /v1/tables. A key is required
                           (Authorization: Bearer, SILLAGE_CLES); without any key set, /v1 is not served.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from decimal import Decimal
from pathlib import Path

import anyio
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import maison as house
import questions
import v1 as api
from acces import Keys
from data import Data, NotReady, TooSlow
from magasin import Magasin, StoreError
from travaux import Travaux

PER_MINUTE = int(os.environ.get("CONTRATS_PER_MINUTE", "60"))
AT_ONCE = 4          # questions run at the same time; the others wait their turn
WAIT_SECONDS = 8.0   # then « come back later »
CACHE_ENTRIES = 500
LIMITS = [
    "Montants déclarés par l'acheteur à l'attribution, pas des sommes payées.",
    "Plafonds (accords-cadres, marchés à plusieurs titulaires) et montants aberrants sont montrés mais jamais additionnés.",
    "Un montant « à vérifier » reste compté : il est inhabituel, pas forcément faux.",
    "Le nom d'un entrepreneur individuel, d'une personne protégée ou d'un titulaire non vérifié n'est pas donné.",
    "Un intitulé qui semble nommer une personne n'est pas donné.",
]


class Throttle:
    """At most PER_MINUTE questions a minute for one address. Kept in memory, forgotten after a minute, never logged."""

    def __init__(self, per_minute: int):
        self.per_minute, self.seen, self.lock = per_minute, OrderedDict(), threading.Lock()

    def allows(self, who: str, now: float) -> bool:
        with self.lock:
            hits = self.seen.setdefault(who, deque())
            self.seen.move_to_end(who)
            while hits and now - hits[0] > 60:
                hits.popleft()
            while self.seen and (not (first := next(iter(self.seen.values()))) or now - first[-1] > 60) and len(self.seen) > 1:
                self.seen.popitem(last=False)
            if len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True


def visitor(request: Request) -> str:
    """The address the ONE proxy in front of us appended: the rightmost, the only one a visitor cannot write."""
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.rsplit(",", 1)[-1].strip() or (request.client.host if request.client else "?")


def plain(value):
    if isinstance(value, Decimal):
        return float(value)
    return value.isoformat() if isinstance(value, (dt.date, dt.datetime)) else value


def answer(body: dict, status: int = 200, cache: int = 0, **headers) -> JSONResponse:
    headers["cache-control"] = f"public, max-age={cache}" if cache else "no-store"
    return JSONResponse(body, status, headers)


def make_app(data: Data, follow: bool = True, per_minute: int = PER_MINUTE, v1: api.V1 | None = None,
             maison: house.Maison | None = None) -> Starlette:
    v1 = v1 or api.V1(Keys(), Magasin(data.base), Travaux())
    maison = maison or house.Maison(data.base, data.folder / "maison")
    throttle, cache, turn = Throttle(per_minute), OrderedDict(), anyio.Semaphore(AT_ONCE)
    failures = Throttle(10)  # wrong keys, per address

    async def ask(sql: str, values: list) -> list[dict]:
        key = (data.info["sha256"] if data.info else "", sql, tuple(values))
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        with anyio.fail_after(WAIT_SECONDS):
            await turn.acquire()
        try:
            rows = await anyio.to_thread.run_sync(data.ask, sql, values)
        finally:
            turn.release()
        rows = [{k: plain(v) for k, v in r.items()} for r in rows]
        cache[key] = rows
        while len(cache) > CACHE_ENTRIES:
            cache.popitem(last=False)
        return rows

    async def ask_house(sql: str, values: list) -> list[dict]:
        with anyio.fail_after(WAIT_SECONDS):
            await turn.acquire()
        try:
            rows = await anyio.to_thread.run_sync(maison.ask, sql, values)
        finally:
            turn.release()
        return [{k: plain(v) for k, v in r.items()} for r in rows]

    def context() -> dict:
        i = data.info or {}
        return {"source": i.get("source"), "periode": i.get("window"), "donnees_du": i.get("generatedAt"), "limites": LIMITS}

    def question(handler):
        async def run(request: Request) -> JSONResponse:
            if not throttle.allows(visitor(request), time.monotonic()):
                return answer({"erreur": f"Trop de questions : {per_minute} par minute au plus."}, 429, **{"retry-after": "60"})
            twice = [k for k in request.query_params if len(request.query_params.getlist(k)) > 1]
            try:
                if twice:
                    raise questions.Bad(f"{twice[0][:30]} : une seule valeur attendue")
                return await handler(request)
            except questions.Bad as exc:
                return answer({"erreur": str(exc)}, 400)
            except api.Refuse as exc:
                return answer({"erreur": exc.message}, exc.status)
            except StoreError:
                return answer({"erreur": "Le magasin des données publiées ne répond pas comme prévu, réessayez plus tard."}, 502)
            except NotReady:
                return answer({"erreur": "Les données se chargent, réessayez dans une minute."}, 503, **{"retry-after": "60"})
            except (TooSlow, TimeoutError):
                return answer({"erreur": "Question trop longue ou service occupé : ajoutez un filtre ou réessayez."}, 503,
                              **{"retry-after": "10"})
        return run

    @question
    async def contrats(request: Request) -> JSONResponse:
        rows, totals, page, size = questions.search(request.query_params)
        found = (await ask(*totals))[0]
        return answer({"total": found, "page": page, "taille": size, "contrats": await ask(*rows), **context()}, cache=300)

    @question
    async def contrat(request: Request) -> JSONResponse:
        rows = await ask(*questions.one(request.path_params["acheteur"], request.path_params["id"]))
        if not rows:
            return answer({"erreur": "Aucun contrat sous cet identifiant chez cet acheteur."}, 404)
        return answer({"titulaires": rows, **context()}, cache=300)

    @question
    async def compter(request: Request) -> JSONResponse:
        sql, values, by = questions.count(request.query_params)
        return answer({"par": by, "lignes": await ask(sql, values), **context()}, cache=300)

    async def accueil(request: Request) -> JSONResponse:
        return answer({"service": "Sillage : tous les contrats publics", "site": "https://sillage.thearchitech.xyz",
                       "chemins": {"/contrats": [*questions.FILTERS, "tri", "page", "taille"],
                                   "/contrats/{siret de l'acheteur}/{identifiant}": [],
                                   "/compter": ["par", *questions.FILTERS, "taille"]},
                       "par": list(questions.GROUPS), "tri": list(questions.SORTS), "montant": list(questions.AMOUNTS),
                       "lignes": (data.info or {}).get("rows"), **context()}, cache=300)

    async def sante(request: Request) -> JSONResponse:
        ready = data.info is not None
        return answer({"pret": ready, "donnees_du": (data.info or {}).get("generatedAt")}, 200 if ready else 503)

    async def find_dept(siret: str) -> list[str]:
        rows = await ask("SELECT DISTINCT buyer_dept FROM contrats WHERE buyer_siret = ? AND buyer_dept IS NOT NULL ORDER BY 1", [siret])
        return [r["buyer_dept"] for r in rows]

    @question
    async def acheteur(request: Request) -> JSONResponse:
        return answer(await api.acheteur(v1, request.path_params["siret"], request.query_params.get("departement"), find_dept))

    @question
    async def departement(request: Request) -> JSONResponse:
        return answer(await api.departement(v1, request.path_params["code"]))

    @question
    async def innovation(request: Request) -> JSONResponse:
        q = request.query_params
        return answer(await api.innovation(v1, q.get("domaine"), q.get("mesure"), q.get("series") == "oui"))

    @question
    async def fraicheur(request: Request) -> JSONResponse:
        return answer(await api.freshness(v1))

    @question
    async def travaux(request: Request) -> JSONResponse:
        try:
            return answer(await api.jobs(v1))
        except api.GitHubError as exc:
            raise api.Refuse(exc.message, exc.status) from None

    @question
    async def lancer(request: Request) -> JSONResponse:
        return answer(await api.start_job(v1, request.path_params["nom"], request.query_params.get("publier")), 202)

    @question
    async def organisation(request: Request) -> JSONResponse:
        siren = house.siren_of(request.path_params["siren"])
        if not maison.ready:
            raise NotReady
        got = {k: await ask_house(*v) for k, v in house.organisation_questions(siren, maison.has("propriete")).items()}
        if not (got["organisation"] or got["recu"] or got["paye"] or got["comptes"] or got["decisions"]):
            return answer({"erreur": "Cette maison ne connaît aucune organisation sous ce numéro."}, 404)
        owner = ({"disponible": False, "raison": "La table de propriété n'est pas encore produite."} if "controlee_par" not in got
                 else {"disponible": True,
                       # accounting control (GLEIF) and direction (annuaire) are two answers, never one list
                       "controlee_par": got["controlee_par"], "controle": got["controle"],
                       "dirigee_par": got["dirigee_par"], "dirige": got["dirige"]})
        return answer({"organisation": (got["organisation"] or [{"siren": siren}])[0], "propriete": owner,
                       "contrats_et_aides_recus_par_annee": got["recu"], "acheteurs_principaux": got["acheteurs_principaux"],
                       "paye_par_annee": got["paye"], "fournisseurs_principaux": got["fournisseurs_principaux"],
                       "financeurs_des_aides": got["financeurs_des_aides"], "comptes_de_la_commune": got["comptes"],
                       "decisions": {"nombre": got["decisions_nombre"][0]["n"], "dernieres": got["decisions"]},
                       "pistes": [house.lead_line(x) for x in maison.leads if x["siren"] == siren],
                       "fiche": f"https://annuaire-entreprises.data.gouv.fr/entreprise/{siren}", **house.context(maison)})

    @question
    async def chercher(request: Request) -> JSONResponse:
        found, words = house.search_questions(request.query_params)
        if not maison.ready:
            raise NotReady
        return answer({"mots": words, "resultats": {k: await ask_house(*v) for k, v in found.items()}, **house.context(maison)})

    @question
    async def pistes(request: Request) -> JSONResponse:
        if not maison.ready:
            raise NotReady
        return answer(house.lead_list(maison, request.query_params))

    @question
    async def piste(request: Request) -> JSONResponse:
        if not maison.ready:
            raise NotReady
        body = house.lead_one(maison, request.path_params["id"])
        return answer(body) if body else answer({"erreur": "Aucune piste sous cet identifiant (les pistes changent à chaque nouvelle version des tables)."}, 404)

    @question
    async def tables(request: Request) -> JSONResponse:
        if not maison.ready:
            raise NotReady
        return answer(house.tables_answer(maison))

    def keyed(handler):
        """/v1: the key first, whatever else. Not served at all while no key is set. Never cached by anyone in the middle.
        An error also carries its sentence as `message`: that is the key the pod reads to tell an agent why a call failed."""
        def finish(response: JSONResponse) -> JSONResponse:
            response.headers["cache-control"] = "no-store"
            if response.status_code >= 400:
                body = json.loads(response.body)
                if "erreur" in body and "message" not in body:
                    kept = {k: v for k, v in response.headers.items() if k in ("retry-after", "www-authenticate")}
                    return answer(body | {"message": body["erreur"]}, response.status_code, **kept)
            return response

        async def run(request: Request) -> JSONResponse:
            if not v1.keys:
                return finish(answer({"erreur": "Cette partie du service est fermée : aucune clé n'est réglée (SILLAGE_CLES)."}, 503))
            if v1.keys.who(request.headers.get("authorization")) is None:
                if not failures.allows(visitor(request), time.monotonic()):
                    return finish(answer({"erreur": "Trop d'essais avec une mauvaise clé."}, 429, **{"retry-after": "60"}))
                return finish(answer({"erreur": "Clé absente ou refusée : en-tête Authorization: Bearer <clé>."}, 401, **{"www-authenticate": "Bearer"}))
            return finish(await handler(request))
        return run

    @contextlib.asynccontextmanager
    async def lifespan(app):
        await v1.start()
        if follow:
            threading.Thread(target=data.follow, daemon=True).start()
            threading.Thread(target=maison.follow, args=(lambda: data.info is not None,), daemon=True).start()
        try:
            yield
        finally:
            await v1.stop()

    return Starlette(
        routes=[Route("/", accueil), Route("/sante", sante), Route("/contrats", contrats),
                Route("/contrats/{acheteur}/{id:path}", contrat), Route("/compter", compter),
                Route("/v1/contrats", keyed(contrats)), Route("/v1/contrats/{acheteur}/{id:path}", keyed(contrat)),
                Route("/v1/compter", keyed(compter)), Route("/v1/acheteurs/{siret}", keyed(acheteur)),
                Route("/v1/departements/{code}", keyed(departement)), Route("/v1/innovation", keyed(innovation)),
                Route("/v1/fraicheur", keyed(fraicheur)), Route("/v1/travaux", keyed(travaux)),
                Route("/v1/travaux/{nom}", keyed(lancer), methods=["POST"]),
                Route("/v1/organisations/{siren}", keyed(organisation)), Route("/v1/chercher", keyed(chercher)),
                Route("/v1/pistes", keyed(pistes)), Route("/v1/pistes/{id}", keyed(piste)), Route("/v1/tables", keyed(tables))],
        middleware=[Middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])], lifespan=lifespan)


def main() -> Starlette:
    logging.basicConfig(level=logging.INFO)
    data = Data(os.environ["SILLAGE_DATA_URL"], Path(os.environ.get("CONTRATS_DIR", "/data")))
    v1 = api.V1.from_env(data.base)
    if not v1.keys:
        logging.getLogger("contrats").warning("SILLAGE_CLES has no valid key: /v1 is closed")
    return make_app(data, v1=v1)
