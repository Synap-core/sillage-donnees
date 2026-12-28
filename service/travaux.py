"""The jobs of the repository (GitHub workflows), seen and started from here. The list is closed: a name is looked up, never used.

The token is read from SILLAGE_GITHUB_TOKEN and goes only to api.github.com in the Authorization header. It is never logged and
never answered. What it needs: see service/README or `compose.yaml`.
"""

from __future__ import annotations

import time
from collections import OrderedDict

import anyio
import httpx

API = "https://api.github.com"
DEFAULT_REPO = "Synap-core/sillage-donnees"
LIVE = {"queued", "in_progress", "waiting", "requested", "pending"}
SAME_JOB_SECONDS = 90  # a started run takes a few seconds to appear in the list: our own start counts until then

# name -> (workflow file, what it does, how often it runs by itself)
TRAVAUX = {
    "contrats": ("contrats.yml", "Contrats publics : collecte, contrôles, publication, fichier des contrats et carte", "chaque dimanche soir"),
    "communes": ("communes.yml", "Comptes des communes", "le 12 de chaque mois"),
    "economie": ("economie.yml", "Économie : croissance, chômage, récessions", "deux fois par semaine"),
    "medias": ("medias.yml", "Médias : médias suivis, comptes par jour", "chaque jour"),
    "pages": ("pages.yml", "Votes, Radar de Bordeaux, aides à la presse", "chaque jour, chaque lundi, chaque mois"),
    "innovation": ("innovation.yml", "Innovation : mesures de progrès par domaine", "chaque lundi"),
    "maison": ("maison.yml", "La maison des données : tables reliées entre elles (les pistes sont seulement comptées)", "chaque lundi matin"),
}


class GitHubError(Exception):
    """GitHub refused or did not answer. `message` is for the visitor: never GitHub's own text."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message, self.status = message, status


def short(run: dict | None) -> dict | None:
    if not run:
        return None
    result = {"success": "reussi", "failure": "echec", "cancelled": "annule", "timed_out": "echec"}.get(run.get("conclusion") or "", run.get("conclusion"))
    return {"etat": "termine" if run.get("status") == "completed" else "en cours" if run.get("status") == "in_progress" else "en attente",
            "resultat": result, "debut": run.get("run_started_at") or run.get("created_at"), "fin": run.get("updated_at") if run.get("status") == "completed" else None,
            "declencheur": {"schedule": "planifie", "workflow_dispatch": "manuel"}.get(run.get("event"), run.get("event")),
            "adresse": run.get("html_url")}


class Travaux:
    def __init__(self, token: str = "", repo: str = DEFAULT_REPO, ref: str = "main", http: httpx.AsyncClient | None = None):
        self.token, self.repo, self.ref, self.http = token.strip(), repo.strip() or DEFAULT_REPO, ref.strip() or "main", http
        self.started: OrderedDict[str, float] = OrderedDict()
        self._listing: tuple[float, list] | None = None

    @property
    def ready(self) -> bool:
        return bool(self.token)

    def not_set(self) -> GitHubError:
        return GitHubError("Pas réglé : le jeton GitHub n'est pas donné au service (variable SILLAGE_GITHUB_TOKEN). "
                           "Les travaux ne peuvent être ni suivis ni lancés d'ici.", 503)

    async def call(self, method: str, path: str, **kw) -> httpx.Response:
        if not self.ready:
            raise self.not_set()
        if self.http is None:
            raise GitHubError("client not started")
        try:
            r = await self.http.request(method, f"{API}{path}", timeout=15, headers={
                "authorization": f"Bearer {self.token}", "accept": "application/vnd.github+json", "x-github-api-version": "2022-11-28"}, **kw)
        except httpx.HTTPError:
            raise GitHubError("GitHub ne répond pas.") from None
        if r.status_code in (401, 403):
            raise GitHubError("GitHub refuse le jeton : il est périmé, ou n'a pas les droits sur ce dépôt (droits : voir le README du paquet).", 502)
        if r.status_code == 404:
            raise GitHubError("GitHub ne trouve pas ce travail : le jeton n'a pas accès au dépôt, ou le fichier de travail n'existe plus.", 502)
        if r.status_code >= 400:
            raise GitHubError(f"GitHub a répondu {r.status_code}.")
        return r

    async def runs(self, name: str, count: int) -> list[dict]:
        r = await self.call("GET", f"/repos/{self.repo}/actions/workflows/{TRAVAUX[name][0]}/runs", params={"per_page": count})
        return r.json().get("workflow_runs", [])

    async def liste(self) -> dict:
        rows = [{"nom": n, "travail": what, "rythme": rhythm} for n, (_, what, rhythm) in TRAVAUX.items()]
        if not self.ready:
            return {"regle": False, "message": self.not_set().message, "travaux": [r | {"dernier_passage": None} for r in rows]}
        now = time.monotonic()
        if self._listing is None or now - self._listing[0] > 60:
            last: dict[str, list] = {}

            failed: list[GitHubError] = []

            async def one(name: str) -> None:
                try:
                    last[name] = await self.runs(name, 1)
                except GitHubError as exc:
                    failed.append(exc)

            async with anyio.create_task_group() as tg:
                for n in TRAVAUX:
                    tg.start_soon(one, n)
            if failed:
                raise failed[0]
            self._listing = (now, [short((last[n] or [None])[0]) for n in TRAVAUX])
        return {"regle": True, "travaux": [r | {"dernier_passage": run, "en_cours": bool(run and run["etat"] != "termine")}
                                          for r, run in zip(rows, self._listing[1])]}

    async def start(self, name: str, publish: bool) -> dict:
        """Start one job. Refused while the same one is running, or was started here a moment ago. Checks first, fails closed."""
        if not self.ready:
            raise self.not_set()
        file = TRAVAUX[name][0]
        ago = time.monotonic() - self.started.get(name, -1e9)
        if ago < SAME_JOB_SECONDS:
            raise GitHubError(f"Le travail « {name} » vient d'être lancé d'ici, il y a {int(ago)} secondes : attendez qu'il apparaisse.", 409)
        if any(run.get("status") in LIVE for run in await self.runs(name, 10)):
            raise GitHubError(f"Le travail « {name} » tourne déjà : un seul à la fois.", 409)
        await self.call("POST", f"/repos/{self.repo}/actions/workflows/{file}/dispatches",
                        json={"ref": self.ref, "inputs": {"dry_run": "false" if publish else "true"}})
        self.started[name] = time.monotonic()
        self._listing = None
        while len(self.started) > 32:
            self.started.popitem(last=False)
        return {"lance": True, "travail": name, "publie": publish,
                "message": (f"Le travail « {name} » est lancé" + (" et publiera ses résultats." if publish else
                            " à blanc : il collecte et contrôle, mais ne publie rien. Ajoutez publier=oui pour publier.")),
                "suivi": f"https://github.com/{self.repo}/actions/workflows/{file}"}
