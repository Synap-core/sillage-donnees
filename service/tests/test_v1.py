"""/v1: the key, the map, the measures, the watcher, the jobs. No network: the store and GitHub are answered by a fake transport."""

from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import httpx
import pytest
from starlette.testclient import TestClient

import app as service
import v1 as api
from acces import Keys
from data import Data
from magasin import Magasin, StoreError, top_level_text
from sillage import fraicheur
from travaux import TRAVAUX, Travaux

KEY, OTHER = "k" * 12 + "-pod-" + "a1b2c3d4e5f6", "z" * 30
HEADERS = {"authorization": f"Bearer {KEY}"}
BASE = "https://store.test"
NOW = dt.datetime(2026, 12, 28, 13, 0, tzinfo=dt.timezone.utc)
CARTE = {"version": 1, "generatedAt": "2026-12-27T10:00:00Z", "years": [2022, 2023],
         "departments": [{"code": "33", "name": "Gironde", "population": [1, 2], "depenses": [10, 20], "equipement": [3, 4], "dette": [5, 6],
                          "contracts": {"2025": [1000, 500, 200, 3], "2024": [10, 0, 0, 1]},
                          "top": [{"siren": "100000001", "name": "Durand Bâtiment", "amount": 1000, "contracts": 2, "at": None, "department": "33", "page": False}]}],
         "sources": [{"label": "DECP", "publisher": "x", "date": "2026-12-01", "licence": "ODbL", "url": "https://x.test", "extra": 1}],
         "limits": ["Le montant est celui annoncé à la signature : il n'est pas forcément payé."]}
DEP33 = {"version": 1, "department": "33", "buyers": [
    {"siret": "11111111100011", "name": "Ville de Liège-sur-Mer", "kind": "mairie", "commune": "Liège", "at": [-0.5, 44.8],
     "years": {"2025": [1000, 0, 0, 1], "2026": [0, 900000, 0, 1]}, "top": [{"siren": "200000002", "name": "GAZ SA", "amount": 900000, "contracts": 1, "at": None, "department": None, "page": False}]},
    {"siret": "33333333300033", "name": "Hôpital X", "kind": "sante", "commune": None, "at": None, "years": {"2025": [0, 5, 0, 2]}, "top": []}]}
MEASURE = {"id": "bio", "title": "Bio", "question": "Ça progresse ?", "unit": "%", "unitLabel": "% de la surface", "kind": "part", "scope": "france",
           "years": [2023, 2024], "series": [{"id": "france", "label": "France", "values": [9.6, 9.5], "flags": [None, "e"]}],
           "latest": {"year": 2024, "value": 9.5, "seriesId": "france"}, "speed": None, "comparison": None, "meaning": "Part du bio.", "limit": "Estimation.",
           "source": {"id": "s", "label": "Eurostat", "publisher": "Eurostat", "licence": "CC BY 4.0", "date": "2026-11-18", "url": "https://e.test", "cadence": "x"}}
INNOVATION = {"version": 1, "generatedAt": "2026-12-27T22:00:00Z", "domains": [{"slug": "agriculture", "title": "Agriculture", "measures": [MEASURE]}],
              "overall": {"slug": "ensemble", "title": "Ensemble", "measures": []}, "limits": ["Une mesure n'est pas un jugement."]}


def stamped(age_days: float, pad: int = 0) -> bytes:
    when = (NOW - dt.timedelta(days=age_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"version": 1, "generatedAt": when, "rows": ["x" * pad]}).encode()


class World:
    """The store and GitHub, as a transport. `ages` overrides how old a group's file is; `runs` is what GitHub lists for a workflow."""

    def __init__(self):
        self.ages: dict[str, float] = {}
        self.pad: dict[str, int] = {}
        self.missing: set[str] = set()
        self.store_down = False
        self.runs: dict[str, list] = {}
        self.calls: list[tuple[str, str, str | None]] = []
        self.dispatch_status = 204
        self.github_status = 200

    def files(self) -> dict[str, bytes]:
        out = {r.file: stamped(self.ages.get(g, 0.5), self.pad.get(g, 0)) for g, r in fraicheur.RULES.items() if g not in self.missing}
        out["carte.json"], out["carte/33.json"], out["innovation-mesures.json"] = (json.dumps(x).encode() for x in (CARTE, DEP33, INNOVATION))
        return out

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "api.github.com":
            self.calls.append((request.method, url.path, request.content.decode() or None))
            assert request.headers["authorization"] == "Bearer ghp_secret", "the token goes to GitHub, and only there"
            if self.github_status != 200:
                return httpx.Response(self.github_status, json={"message": "Bad credentials, secret detail"})
            if request.method == "POST":
                return httpx.Response(self.dispatch_status)
            file = url.path.split("/workflows/")[1].split("/")[0]
            return httpx.Response(200, json={"workflow_runs": self.runs.get(file, [])[: int(url.params["per_page"])]})
        assert url.host == "store.test"
        if self.store_down:
            return httpx.Response(503)
        files = self.files()
        if url.path == "/current.json":
            return httpx.Response(200, json={"version": 1, "publishedAt": "2026-12-27T10:00:00Z", "files": {k: f"objects/{k}" for k in files}})
        name = url.path.removeprefix("/objects/")
        return httpx.Response(200, content=files[name]) if name in files else httpx.Response(404)


@pytest.fixture
def world():
    return World()


def make(data, world, keys=f"pod={KEY},autre={OTHER}", token="ghp_secret", per_minute=1000):
    v1 = api.V1(Keys(keys), Magasin(BASE), Travaux(token, "Org/depot", "main"), transport=httpx.MockTransport(world))
    v1.clock = lambda: NOW
    return TestClient(service.make_app(data, follow=False, per_minute=per_minute, v1=v1))


@pytest.fixture
def data(tmp_path):
    from tests.test_service import COLS, ROWS  # the same four contracts as the public tests

    f = tmp_path / "c.parquet"
    duckdb.execute(f"COPY (SELECT * FROM (VALUES {ROWS}) t({COLS})) TO '{f}' (FORMAT parquet)")
    d = Data("https://store.test", tmp_path / "db")
    d.folder.mkdir()
    d.load(f, {"version": 1, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "rows": 4, "window": {"from": "2024-02-05", "to": "2026-02-05"},
               "generatedAt": "2026-12-25T00:00:00Z", "source": {"label": "DECP"}})
    return d


@pytest.fixture
def web(data, world):
    with make(data, world) as c:
        yield c


def get(web, path, **kw):
    return web.get(path, headers=HEADERS, **kw)


# ---- the key

V1_PATHS = ["/v1/contrats", "/v1/compter", "/v1/contrats/22222222200022/A3", "/v1/acheteurs/11111111100011", "/v1/departements/33", "/v1/innovation",
            "/v1/fraicheur", "/v1/travaux"]


def test_closed_while_no_key_is_set(data, world):
    for keys in ("", "pod=short", "sans-egal"):
        with make(data, world, keys=keys) as c:
            assert [c.get(p, headers=HEADERS).status_code for p in V1_PATHS] == [503] * len(V1_PATHS)
            assert c.post("/v1/travaux/contrats", headers=HEADERS).status_code == 503
            assert c.get("/contrats").status_code == 200 and c.get("/sante").status_code == 200  # the public routes do not change


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Bearer wrong", f"Basic {KEY}", KEY, f"Bearer  {KEY}x", f"Bearer {KEY[:-1]}"])
def test_no_key_or_a_wrong_one_is_refused(web, header):
    r = web.get("/v1/fraicheur", headers={"authorization": header} if header is not None else {})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer" and KEY not in r.text


def test_every_named_key_works_and_a_removed_one_does_not(data, world):
    for keys, who in ((f"pod={KEY},autre={OTHER}", OTHER), (f"pod={KEY}\nautre={OTHER}", OTHER), (f"pod={KEY} autre={OTHER}", KEY)):
        with make(data, world, keys=keys) as c:
            assert c.get("/v1/travaux", headers={"authorization": f"bearer {who}"}).status_code == 200
    with make(data, world, keys=f"pod={KEY}") as c:
        assert c.get("/v1/travaux", headers={"authorization": f"Bearer {OTHER}"}).status_code == 401
    assert Keys(f"pod={KEY},autre={OTHER}").names() == ["autre", "pod"]
    assert Keys(f"pod={KEY},pod={OTHER}").names() == ["pod"]  # a name twice: the second is ignored, not silently swapped


def test_the_key_is_never_kept_or_logged_or_answered(data, world, caplog):
    caplog.set_level(logging.DEBUG)
    kept = Keys(f"pod={KEY}")
    assert KEY.encode() not in b"".join(kept.digests.values()) and KEY not in repr(vars(kept))
    with make(data, world) as c:
        bodies = [c.get(p, headers=h).text for p in V1_PATHS for h in (HEADERS, {"authorization": f"Bearer {OTHER}x"})]
    assert not any(KEY in b or OTHER in b for b in bodies)
    assert KEY not in caplog.text and OTHER not in caplog.text


def test_constant_time_compare_is_used_for_every_key():
    import acces

    seen = []
    real = acces.hmac.compare_digest
    acces.hmac.compare_digest = lambda a, b: seen.append(1) or real(a, b)
    try:
        Keys(f"a={KEY},b={OTHER},c={KEY}z").who("Bearer nope")
    finally:
        acces.hmac.compare_digest = real
    assert len(seen) == 3  # no early exit


def test_a_wrong_key_tried_again_and_again_is_stopped(web):
    codes = [web.get("/v1/travaux", headers={"authorization": "Bearer nope"}).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
    assert get(web, "/v1/travaux").status_code == 200  # the right key still works


def test_an_error_carries_its_sentence_as_message_for_the_pod(web, data, world):
    """The pod shows an agent the `message` (or `error`) of a failed call, nothing else."""
    for r in (web.get("/v1/travaux", headers={"authorization": "Bearer no"}), get(web, "/v1/acheteurs/12"), get(web, "/v1/contrats?annee=20x6"),
              get(web, "/v1/departements/2a")):
        assert r.json()["message"] == r.json()["erreur"] and len(r.json()["message"]) > 10
    assert web.get("/contrats?annee=20x6").json().keys() == {"erreur"}  # the public routes are as they were
    with make(data, world, keys="") as c:
        assert c.get("/v1/travaux").json()["message"]


def test_an_answer_with_a_key_is_never_cached_in_the_middle(web):
    for p in ("/v1/contrats", "/v1/innovation", "/v1/fraicheur", "/v1/departements/33"):
        assert get(web, p).headers["cache-control"] == "no-store"
    assert web.get("/contrats").headers["cache-control"] == "public, max-age=300"  # public routes: as before


def test_no_other_way_than_get_and_the_one_post(web):
    assert web.post("/v1/contrats", headers=HEADERS).status_code == 405
    assert web.get("/v1/travaux/contrats", headers=HEADERS).status_code == 405
    assert web.delete("/v1/travaux/contrats", headers=HEADERS).status_code == 405


# ---- the contracts: the same answers as the public routes

@pytest.mark.parametrize("path", ["/contrats?q=gaz&tri=montant", "/contrats?departement=2a", "/compter?par=titulaire", "/compter",
                                  "/contrats/22222222200022/A4/b", "/contrats/22222222200022/nope", "/contrats?annee=20x6"])
def test_the_contract_routes_answer_the_same(web, path):
    public, v1 = web.get(path), get(web, "/v1" + path)
    assert (public.status_code, public.json()) == (v1.status_code, {k: v for k, v in v1.json().items() if k != "message"})  # `message`: an error's sentence, for the pod


# ---- the map

def test_a_buyer_is_found_in_its_departement_file(web, world):
    r = get(web, "/v1/acheteurs/11111111100011")
    assert r.status_code == 200
    b = r.json()
    assert b["acheteur"] == {"siret": "11111111100011", "nom": "Ville de Liège-sur-Mer", "type": "mairie", "commune": "Liège", "departement": "33",
                             "position": {"longitude": -0.5, "latitude": 44.8}}
    assert b["contrats_par_annee"]["2026"] == {"travaux": 0, "fournitures": 900000, "services": 0, "total": 900000, "nombre": 1}
    assert b["total_declare"] == 901000 and b["contrats"] == 2 and b["plus_gros_titulaires"][0]["nom"] == "GAZ SA"
    assert b["donnees_du"] == CARTE["generatedAt"] and b["limites"] and "extra" not in b["sources"][0]
    # the département is the one of the contracts file (buyer_dept), unless given
    assert get(web, "/v1/acheteurs/11111111100011?departement=33").json() == b
    assert get(web, "/v1/acheteurs/111 111 111 00011").status_code == 200


def test_a_buyer_that_is_not_on_the_map_or_not_a_siret(web):
    assert get(web, "/v1/acheteurs/22222222200022").status_code == 404   # in the contracts, department 2A has no file
    assert get(web, "/v1/acheteurs/99999999900099").status_code == 404   # nowhere
    assert get(web, "/v1/acheteurs/33333333300033?departement=33").json()["acheteur"]["position"] is None
    assert get(web, "/v1/acheteurs/33333333300033?departement=34").status_code == 404
    for bad in ("12", "1111111110001x", "11111111100011?departement=%27"):
        assert get(web, f"/v1/acheteurs/{bad}").status_code == 400


def test_a_departement(web):
    r = get(web, "/v1/departements/33")
    d = r.json()
    assert r.status_code == 200 and d["departement"] == {"code": "33", "nom": "Gironde"}
    assert d["contrats_par_annee"]["2025"]["total"] == 1700 and list(d["contrats_par_annee"]) == ["2024", "2025"]
    assert d["acheteurs"]["nombre"] == 2 and d["acheteurs"]["les_plus_importants"][0]["total_declare"] == 901000
    assert d["comptes_des_communes"]["depenses"] == {"2022": 10, "2023": 20}
    assert get(web, "/v1/departements/2a").status_code == 404 and get(web, "/v1/departements/xx").status_code == 400
    assert get(web, "/v1/departements/33%27").status_code == 400


def test_what_is_kept_from_the_store_is_small_and_bounded(world):
    import anyio

    import magasin

    big = b'{"pad":"' + b"x" * (magasin.CACHE_BYTES // 3 + 10) + b'"}'
    original = world.files
    world.files = lambda: original() | {f"big{i}.json": big for i in range(5)} | {f"mid{i}.json": b'{"p":"' + b"y" * 800_000 + b'"}' for i in range(9)}

    async def scenario():
        m = Magasin(BASE)
        async with httpx.AsyncClient(transport=httpx.MockTransport(world)) as m.http:
            await m.json_file("carte.json")
            await m.json_file("carte/33.json")
            for i in range(5):
                await m.json_file(f"big{i}.json")        # too big to keep: read, answered from, forgotten
            for i in range(9):
                await m.json_file(f"mid{i}.json")        # kept, but never more than CACHE_BYTES together
            return m

    m = anyio.run(scenario)
    assert sum(map(len, m._objects.values())) <= magasin.CACHE_BYTES
    assert not any(k.startswith("objects/big") for k in m._objects) and len(m._objects) <= 3


def test_a_map_not_published_yet_is_said(data, world):
    world.missing = set()
    original = world.files
    world.files = lambda: {k: v for k, v in original().items() if not k.startswith("carte")}
    with make(data, world) as c:
        assert get(c, "/v1/departements/33").status_code == 503 and get(c, "/v1/acheteurs/11111111100011").status_code == 503


def test_a_store_that_does_not_answer_is_a_502_without_detail(data, world):
    world.store_down = True
    with make(data, world) as c:
        for p in ("/v1/departements/33", "/v1/innovation", "/v1/fraicheur"):
            r = get(c, p)
            assert r.status_code == 502 and "503" not in r.text and "store.test" not in r.text


# ---- innovation

def test_innovation_is_short_unless_the_series_are_asked_for(web):
    r = get(web, "/v1/innovation").json()
    m = r["mesures"][0]
    assert m["id"] == "bio" and m["domaine"] == "agriculture" and m["latest"]["value"] == 9.5 and "series" not in m and "years" not in m
    assert m["source"]["licence"] == "CC BY 4.0" and r["limites"] and r["domaines"] == [{"slug": "agriculture", "titre": "Agriculture"}]
    full = get(web, "/v1/innovation?mesure=bio&series=oui").json()["mesures"][0]
    assert full["series"] == [{"id": "france", "label": "France", "values": [9.6, 9.5]}] and full["annees"] == [2023, 2024]
    assert get(web, "/v1/innovation?domaine=agriculture").status_code == 200
    assert get(web, "/v1/innovation?domaine=autre").status_code == 404
    assert get(web, "/v1/innovation?mesure=Bio%27").status_code == 400


# ---- the watcher

def test_the_watcher_says_everything_is_fresh(web, world):
    r = get(web, "/v1/fraicheur")
    d = r.json()
    assert r.status_code == 200 and d["ok"] is True and d["nombre_en_retard"] == 0 and d["retards"] == [] and len(d["groupes"]) == len(fraicheur.RULES)
    assert d["resume"] == f"Tout est à jour : les {len(fraicheur.RULES)} groupes de données respectent leur délai."
    assert d["regles_de_l_image"]["groupes"] == len(fraicheur.RULES) and re.fullmatch(r"[0-9a-f]{12}", d["regles_de_l_image"]["empreinte"])


def test_the_watcher_uses_the_rules_of_the_repository_and_names_what_is_late(data, world):
    world.ages = {"medias": 5, "radar": 30}
    world.missing = {"votes"}
    with make(data, world) as c:
        d = get(c, "/v1/fraicheur").json()
    assert d["ok"] is False and d["nombre_en_retard"] == 3
    assert {r["group"]: r["status"] for r in d["retards"]} == {"medias": "en-retard", "radar": "en-retard", "votes": "absent"}
    assert d["resume"].startswith("3 groupes sur 14 en retard : ") and "5 jours sans mise à jour, maximum 3 jours" in d["resume"] and "fichier absent" in d["resume"]
    late = next(r for r in d["retards"] if r["group"] == "medias")
    assert late["maxDays"] == fraicheur.RULES["medias"].max_days and "medias.json" in late["message"]
    # the very same verdict as the command line's, row by row
    docs = {g: ({"generatedAt": (NOW - dt.timedelta(days=world.ages.get(g, 0.5))).strftime("%Y-%m-%dT%H:%M:%SZ")} if g != "votes" else None) for g in fraicheur.RULES}
    assert {r["group"]: r["status"] for r in fraicheur.judge(docs, NOW)} == {g["group"]: g["status"] for g in d["groupes"]}


@pytest.mark.parametrize("text, found", [
    ('{"version":1,"generatedAt":"2026-12-27T10:00:00Z","x":[]}', "2026-12-27T10:00:00Z"),
    ('{"rows":[{"generatedAt":"2020-01-01T00:00:00Z"}],"generatedAt":"2026-01-01T00:00:00Z"}', "2026-01-01T00:00:00Z"),
    ('{"a":"generatedAt","b":{"generatedAt":"2000-01-01T00:00:00Z"}}', None),
    ('{"a":"x\\"[{","generatedAt":"2026-02-02T00:00:00Z"}', "2026-02-02T00:00:00Z"),
    ('{"version":1,"generatedAt":"2026-12', None),
    ('[{"generatedAt":"2026-12-27T10:00:00Z"}]', None),
])
def test_the_date_is_the_top_level_one(text, found):
    assert top_level_text(text, "generatedAt") == found


def test_a_date_after_a_long_array_is_still_found(data, world):
    long_first = ('{"rows":["' + "y" * 700_000 + '"],"generatedAt":"2026-12-28T00:00:00Z"}').encode()
    original = world.files
    world.files = lambda: original() | {"radar.json": long_first}
    with make(data, world) as c:
        d = get(c, "/v1/fraicheur").json()
    assert next(g for g in d["groupes"] if g["group"] == "radar")["status"] == "a-jour"


def test_a_file_without_a_readable_date_is_not_fresh(data, world):
    original = world.files
    world.files = lambda: original() | {"votes.json": b'{"version":1}'}
    with make(data, world) as c:
        d = get(c, "/v1/fraicheur").json()
    assert d["ok"] is False and d["retards"][0]["status"] == "sans-date" and "date illisible" in d["resume"]


def test_the_dates_already_seen_are_not_read_twice(data, world):
    """current.json is kept for a minute and an object never changes: a second answer needs nothing from the store."""
    with make(data, world) as c:
        assert get(c, "/v1/fraicheur").status_code == 200
        world.store_down = True
        assert get(c, "/v1/fraicheur").json()["ok"] is True


# ---- the jobs

def run(status, conclusion=None, event="schedule", at="2026-12-27T19:17:00Z"):
    return {"status": status, "conclusion": conclusion, "event": event, "run_started_at": at, "updated_at": "2026-12-27T20:30:00Z", "created_at": at,
            "html_url": "https://github.com/Org/depot/actions/runs/1"}


def test_the_list_is_closed_and_shows_the_last_run_of_each(data, world):
    world.runs = {"contrats.yml": [run("completed", "success")], "medias.yml": [run("in_progress", event="workflow_dispatch")], "pages.yml": [run("completed", "failure")]}
    with make(data, world) as c:
        d = get(c, "/v1/travaux").json()
    assert [t["nom"] for t in d["travaux"]] == ["contrats", "communes", "economie", "medias", "pages", "innovation", "maison"] == list(TRAVAUX)
    by = {t["nom"]: t for t in d["travaux"]}
    assert by["contrats"]["dernier_passage"]["resultat"] == "reussi" and by["contrats"]["en_cours"] is False
    assert by["medias"]["en_cours"] is True and by["medias"]["dernier_passage"]["declencheur"] == "manuel"
    assert by["pages"]["dernier_passage"]["resultat"] == "echec" and by["communes"]["dernier_passage"] is None and d["regle"] is True
    assert {p for _, p, _ in world.calls} == {f"/repos/Org/depot/actions/workflows/{f}/runs" for f, _, _ in TRAVAUX.values()}


def test_without_a_token_it_says_not_set_and_calls_nobody(data, world):
    with make(data, world, token="") as c:
        d = get(c, "/v1/travaux").json()
        assert d["regle"] is False and "Pas réglé" in d["message"] and len(d["travaux"]) == len(TRAVAUX) and d["travaux"][0]["dernier_passage"] is None
        r = c.post("/v1/travaux/contrats", headers=HEADERS)
        assert r.status_code == 503 and "Pas réglé" in r.json()["erreur"] and "SILLAGE_GITHUB_TOKEN" in r.json()["erreur"]
    assert world.calls == []


def test_a_job_is_started_by_a_dispatch_and_by_default_publishes_nothing(data, world):
    with make(data, world) as c:
        r = c.post("/v1/travaux/innovation", headers=HEADERS)
        assert r.status_code == 202 and r.json()["lance"] is True and r.json()["publie"] is False and "à blanc" in r.json()["message"]
        assert r.json()["suivi"] == "https://github.com/Org/depot/actions/workflows/innovation.yml"
        assert world.calls[-1] == ("POST", "/repos/Org/depot/actions/workflows/innovation.yml/dispatches", '{"ref":"main","inputs":{"dry_run":"true"}}')
        r = c.post("/v1/travaux/medias?publier=oui", headers=HEADERS)
        assert r.status_code == 202 and r.json()["publie"] is True and world.calls[-1][2] == '{"ref":"main","inputs":{"dry_run":"false"}}'


def test_the_same_job_is_refused_while_it_runs_or_was_just_started(data, world):
    world.runs = {"economie.yml": [run("queued", event="workflow_dispatch"), run("completed", "success")]}
    with make(data, world) as c:
        r = c.post("/v1/travaux/economie", headers=HEADERS)
        assert r.status_code == 409 and "tourne déjà" in r.json()["erreur"] and all(m == "GET" for m, _, _ in world.calls)
        assert c.post("/v1/travaux/communes", headers=HEADERS).status_code == 202
        again = c.post("/v1/travaux/communes", headers=HEADERS)   # GitHub does not list the new run yet
        assert again.status_code == 409 and "vient d'être lancé" in again.json()["erreur"]
        assert [m for m, *_ in world.calls].count("POST") == 1


def test_the_name_of_a_job_comes_from_the_list_never_from_the_input(data, world):
    with make(data, world) as c:
        for name in ("nope", "..%2F..%2Fx", "contrats.yml", "CONTRATS", "contrats%00"):
            assert c.post(f"/v1/travaux/{name}", headers=HEADERS).status_code == 404
        assert c.post("/v1/travaux/contrats?publier=peut-etre", headers=HEADERS).status_code == 400
        assert c.post("/v1/travaux/contrats?publier=oui&publier=non", headers=HEADERS).status_code == 400
    assert world.calls == []


def test_a_github_refusal_is_said_without_its_words_or_the_token(data, world):
    world.github_status = 403
    with make(data, world) as c:
        for r in (get(c, "/v1/travaux"), c.post("/v1/travaux/contrats", headers=HEADERS)):
            assert r.status_code == 502 and "droits" in r.json()["erreur"] and "secret detail" not in r.text and "ghp_secret" not in r.text
    world.github_status = 200
    world.dispatch_status = 422
    with make(data, world) as c:
        assert c.post("/v1/travaux/contrats", headers=HEADERS).status_code == 502


def test_a_job_whose_state_cannot_be_read_is_not_started(data, world):
    world.github_status = 500
    with make(data, world) as c:
        assert c.post("/v1/travaux/contrats", headers=HEADERS).status_code == 502
    assert [m for m, *_ in world.calls] == ["GET"]


# ---- what the image carries

ROOT = Path(__file__).resolve().parents[2]


def copies():
    return [line.split()[1:-1] for line in (ROOT / "service" / "Dockerfile").read_text().splitlines() if line.startswith("COPY ")]


def test_the_image_carries_the_repository_rules_and_runs_with_only_what_it_copies(tmp_path):
    dockerfile = (ROOT / "service" / "Dockerfile").read_text().splitlines()
    copied = [line.split()[1:] for line in dockerfile if line.startswith("COPY ")]
    sources = [s for *ss, _ in copied for s in ss]
    for source in sources:
        assert (ROOT / source).exists(), f"{source} is copied by the Dockerfile and is not in the repository"
    # the watcher's rules are the very file of the package, copied as it is, never retyped
    assert "src/sillage/fraicheur.py" in sources
    # every path is let into the build context by Dockerfile.dockerignore
    allowed = [l[1:] for l in (ROOT / "service" / "Dockerfile.dockerignore").read_text().splitlines() if l.startswith("!")]
    for source in sources:  # a folder is let in by a pattern for the files it holds
        probe = f"{source}/x.toml" if (ROOT / source).is_dir() else source
        assert any(fnmatch.fnmatch(probe, pattern) for pattern in allowed), f"{source} is not let into the build context"
    # every module of the service that another one imports is copied
    modules = {p.stem for p in (ROOT / "service").glob("*.py")}
    assert {Path(s).stem for s in sources if s.startswith("service/") and s.endswith(".py")} == modules
    # the image's /app: only what the Dockerfile copies
    app = tmp_path / "app"
    for *srcs, dest in copied:
        if any("pyproject" in s for s in srcs):
            continue
        (app / dest).mkdir(parents=True, exist_ok=True)
        for source in srcs:
            if (ROOT / source).is_dir():  # COPY folder dest: the folder's content goes into dest
                shutil.copytree(ROOT / source, app / dest, dirs_exist_ok=True)
            else:
                shutil.copy(ROOT / source, app / dest / Path(source).name)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import app, v1; from sillage import fraicheur; "
            "assert 'sillage.publish' not in sys.modules and 'sillage.carte' not in sys.modules, 'the image would need the whole package'; "
            "import sillage.pistes as pistes; assert len(pistes.load_rules()) >= 4, 'the lead rules travel in the image'; "
            "print(len(fraicheur.RULES), v1.RULES_FILE)")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(app)], capture_output=True, text=True, cwd=tmp_path)
    assert out.returncode == 0, out.stderr
    count, fingerprint = out.stdout.split()
    assert int(count) == len(fraicheur.RULES)
    assert fingerprint == hashlib.sha256((ROOT / "src/sillage/fraicheur.py").read_bytes()).hexdigest()[:12]
