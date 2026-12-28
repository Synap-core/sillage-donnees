"""`sillage publish` against a local fake of the Blob API and of the public store."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from sillage import aides_presse, arbre, carte, check, cli, communes, economie, innovation, pages, pays, possede, propriete, publish, votes
from sillage.medias import historique

TOKEN = "vercel_blob_rw_fakestore_notasecret"


class Store(BaseHTTPRequestHandler):
    blobs: dict[str, bytes]
    uploaded: dict[str, str]
    puts: list[tuple[str, dict]]
    deleted: list[str]
    broken: set[str]  # "list" or "stale": what fails

    # One write per answer (headers and body together): two small writes on a socket wait for each other (Nagle and delayed
    # acknowledgement), tens of milliseconds for every request of every test.
    wbufsize = 1 << 16

    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes):
        self.send_response(code)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/public/{name}"

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/":  # list, two per page
            if "list" in self.broken:
                return self._send(403, b"{}")
            names = sorted(n for n in self.blobs if n.startswith(parse_qs(url.query)["prefix"][0]))
            start = int(parse_qs(url.query).get("cursor", ["0"])[0])
            page = [{"pathname": n, "url": self._url(n), "uploadedAt": self.uploaded[n]} for n in names[start:start + 2]]
            more = start + 2 < len(names)
            return self._send(200, json.dumps({"blobs": page, "hasMore": more, "cursor": str(start + 2)}).encode())
        if "stale" in self.broken and url.path.endswith("/current.json"):
            return self._send(404, b"")
        body = self.blobs.get(urlsplit(self.path).path.removeprefix("/public/"))
        self._send(200, body) if body is not None else self._send(404, b"")

    def do_POST(self):
        assert self.path == "/api/delete" and self.headers["authorization"] == f"Bearer {TOKEN}"
        for u in json.loads(self.rfile.read(int(self.headers["content-length"])))["urls"]:
            name = u.split("/public/")[1]
            self.deleted.append(name)
            del self.blobs[name]
        self._send(200, b"{}")

    def do_PUT(self):
        assert self.headers["authorization"] == f"Bearer {TOKEN}"
        name = parse_qs(urlsplit(self.path).query)["pathname"][0]
        self.blobs[name] = self.rfile.read(int(self.headers["content-length"]))
        self.puts.append((name, {k.lower(): v for k, v in self.headers.items()}))
        self.uploaded[name] = datetime.now(timezone.utc).isoformat()
        self._send(200, json.dumps({"url": self._url(name)}).encode())


@pytest.fixture
def store(monkeypatch, tmp_path):
    handler = type("H", (Store,), {"blobs": {}, "uploaded": {}, "puts": [], "deleted": [], "broken": set(), "sleeps": []})
    # The back-off of the client (1, 2, 4 s) and the read-back waits are real waits in production: here they are recorded, not slept.
    # `test_a_failing_store_is_retried_with_a_growing_pause` keeps the schedule itself under test.
    monkeypatch.setattr(publish.time, "sleep", handler.sleeps.append)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("VERCEL_BLOB_API_URL", f"{url}/api")
    monkeypatch.setenv("SILLAGE_DATA_URL", f"{url}/public/")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", TOKEN)
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(publish, "AGGREGATES", tmp_path / "aggregates")
    monkeypatch.setattr(economie, "FILE", tmp_path / "economie.json")
    monkeypatch.setattr(economie, "verify", lambda doc: [("economie:fake", "bad" not in doc, "")])
    monkeypatch.setattr(check, "run_checks", lambda: 0)
    monkeypatch.setattr(pages, "FILES", {g: tmp_path / f"{g}.json" for g in ("radar", "medias")})
    monkeypatch.setattr(pages, "verify", lambda name, body: [(f"pages:{name}", b"bad" not in body, "")])
    monkeypatch.setattr(pays, "FILE", tmp_path / "pays.json")
    monkeypatch.setattr(pays, "verify", lambda body: [("pays:fake", b"bad" not in body, "")])
    monkeypatch.setattr(votes, "DIR", tmp_path / "vpages")
    monkeypatch.setattr(votes, "FILE", tmp_path / "vpages" / "votes.json")
    monkeypatch.setattr(votes, "verify", lambda main, shards, previous=None: [("votes:fake", b"bad" not in main, "")])
    write_votes(tmp_path)
    monkeypatch.setattr(communes, "FILE", tmp_path / "cpages" / "communes.json")
    monkeypatch.setattr(communes, "verify", lambda main, shards: [("communes:fake", b"bad" not in main, "")])
    write_communes(tmp_path)
    monkeypatch.setattr(carte, "FILE", tmp_path / "kpages" / "carte.json")
    monkeypatch.setattr(carte, "verify", lambda main, shards, stats=None: [("carte:fake", b"bad" not in main, "")])
    write_carte(tmp_path)
    monkeypatch.setattr(aides_presse, "FILE", tmp_path / "aides-presse.json")
    monkeypatch.setattr(aides_presse, "verify", lambda body: [("aides-presse:fake", b"bad" not in body, "")])
    monkeypatch.setattr(innovation, "FILE", tmp_path / "innovation-mesures.json")
    monkeypatch.setattr(innovation, "verify", lambda body: [("innovation:fake", b"bad" not in body, "")])
    monkeypatch.setattr(arbre, "FILE", tmp_path / "arbre.json")
    monkeypatch.setattr(arbre, "verify", lambda body: [("arbre:fake", b"bad" not in body, "")])
    monkeypatch.setattr(propriete, "FILE", tmp_path / "propriete.json")
    monkeypatch.setattr(propriete, "verify", lambda body: [("propriete:fake", b"bad" not in body, "")])
    monkeypatch.setattr(possede, "FILE", tmp_path / "possede.json")
    monkeypatch.setattr(possede, "verify", lambda body: [("possede:fake", b"bad" not in body, "")])
    monkeypatch.setattr(historique, "FILE", tmp_path / "medias-historique.json")
    monkeypatch.setattr(historique, "verify", lambda body, previous=None: [("historique:fake", b"bad" not in body, "")])
    for group in publish.PAGE_GROUPS:
        write_page(tmp_path, group)
    monkeypatch.setattr(publish, "READ_BACK_WAITS", (0,))
    write(tmp_path, companies=40)
    yield handler
    server.shutdown()


def write(root, companies: int, economy: str = "{}"):
    agg = root / "aggregates"
    (agg / "charts").mkdir(parents=True, exist_ok=True)
    (agg / "companies").mkdir(exist_ok=True)
    for p in (agg / "companies").glob("*.json"):
        p.unlink()
    for name in [*publish.TOP_FILES, "charts/index.json", "charts/a.json"]:
        (agg / name).write_text(json.dumps({"name": name}))
    sirens = [f"{100000000 + i}" for i in range(companies)]
    for s in sirens:
        (agg / "companies" / f"{s}.json").write_text(json.dumps({"siren": s, "name": "é"}, ensure_ascii=False))
    (agg / "companies" / "index.json").write_text(json.dumps(sirens))
    (root / "economie.json").write_text(economy)


def write_page(root, name: str, n: int = 100, day: str = "2026-12-20", **extra):
    doc = {"generatedAt": f"{day}T00:00:00Z", "decisions": {"total": n}, "holdings": {"premises": 1000},
           "spread": {"articles": n}, "coverage": {"series": 60, "points": 75 * n, "days": n, "articles": 10 * n, "measures": 17, "tracked": n, "linked": n // 2,
                    "perimeter": {"frLinks": 10 * n, "frEntities": 10 * n}, "years": n // 10, "holdings": n, "references": n},
           "counts": {"titleRows": n, "groupRows": n}, "couverture": {"themesRemplis": 1, "points": n}} | extra
    (root / f"{name}.json").write_text(json.dumps(doc))


def write_carte(root, departments: int = 3, day: str = "2026-12-20", **extra):
    """carte.json and one file per département, in a folder of their own."""
    folder = root / "kpages"
    (folder / "carte").mkdir(parents=True, exist_ok=True)
    for old in (folder / "carte").glob("*.json"):
        old.unlink()
    codes = [f"{i + 1:02d}" for i in range(departments)]
    for code in codes:
        (folder / "carte" / f"{code}.json").write_text(json.dumps({"version": 1, "department": code, "buyers": [], "day": day}))
    doc = {"generatedAt": f"{day}T00:00:00Z", "departments": [{"code": c, "contracts": {"2025": [0, 0, 0, 1]}} for c in codes]} | extra
    (folder / "carte.json").write_text(json.dumps(doc))


def write_votes(root, n: int = 100, day: str = "2026-12-20", shards: int = 2, **extra):
    """votes.json and its shards, in a folder of their own (the group is replaced as a whole)."""
    folder = root / "vpages"
    (folder / "votes").mkdir(parents=True, exist_ok=True)
    for old in (folder / "votes").glob("*.json"):
        old.unlink()
    names = [f"votes/ballots-{i + 1:03d}.json" for i in range(shards)]
    for name in names:
        (folder / name).write_text(json.dumps({"ballots": [], "n": n, "day": day}))
    doc = {"generatedAt": f"{day}T00:00:00Z", "ballots": {"total": n, "shards": [{"file": f} for f in names]}} | extra
    (folder / "votes.json").write_text(json.dumps(doc))


def write_communes(root, n: int = 1000, day: str = "2026-12-20", **extra):
    folder = root / "cpages"
    (folder / "communes").mkdir(parents=True, exist_ok=True)
    for name in ("index", "33"):
        (folder / "communes" / f"{name}.json").write_text(json.dumps({"n": n, "day": day, "name": name}))
    doc = {"generatedAt": f"{day}T00:00:00Z", "index": "communes/index.json", "departments": [{"file": "communes/33.json"}],
           "coverage": {"communes": n, "values": n * 72}} | extra
    (folder / "communes.json").write_text(json.dumps(doc))


def current(store) -> dict:
    return json.loads(store.blobs["current.json"])


def test_full_publish(store, capsys):
    assert cli.main(["publish"]) == 0
    files = current(store)["files"]
    assert {"economie.json", "home.json", "charts/index.json", "charts/a.json", "companies/index.json"} <= set(files)
    shard = json.loads(store.blobs[files[publish.shard_of("100000003")]])
    assert shard["100000003"] == {"siren": "100000003", "name": "é"}
    assert not any(k.startswith("companies/1") for k in files)
    assert store.puts[-1][0] == "current.json"
    assert store.puts[-1][1]["x-cache-control-max-age"] == "60"
    assert store.puts[0][1]["x-vercel-blob-store-id"] == "fakestore"
    assert TOKEN not in "".join(capsys.readouterr())

    store.puts.clear()
    assert cli.main(["publish"]) == 0
    assert store.puts == []  # nothing changed


def test_partial_publish_keeps_the_rest(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    before = current(store)["files"]
    store.puts.clear()
    write(tmp_path, companies=0, economy='{"new":1}')  # out/aggregates is not read by --only economie
    assert cli.main(["publish", "--only", "economie"]) == 0
    after = current(store)["files"]
    assert [n for n, _ in store.puts] == [after["economie.json"], "current.json", "retired.json"]
    assert {k: v for k, v in after.items() if k != "economie.json"} == {k: v for k, v in before.items() if k != "economie.json"}
    assert "1 object(s) no longer referenced" in capsys.readouterr().out
    assert before["economie.json"] in store.blobs


def test_partial_first_publish_refused(store, capsys):
    assert cli.main(["publish", "--only", "economie"]) == 1
    assert store.puts == []


@pytest.mark.parametrize("companies", [37, 0])
def test_shrink_refused_unless_allowed(store, tmp_path, companies):
    assert cli.main(["publish"]) == 0
    store.puts.clear()
    write(tmp_path, companies=companies)
    assert cli.main(["publish"]) == 1
    assert store.puts == []
    assert cli.main(["publish", "--allow-shrink"]) == 0


def test_failed_checks_publish_nothing(store, tmp_path, monkeypatch):
    write(tmp_path, companies=40, economy='{"bad":1}')
    assert cli.main(["publish"]) == 1
    write(tmp_path, companies=40)
    monkeypatch.setattr(check, "run_checks", lambda: 1)
    assert cli.main(["publish", "--only", "aggregates"]) == 1
    assert store.puts == []


def test_oversize_object_refused(store, tmp_path, capsys):
    (tmp_path / "aggregates" / "home.json").write_text(" " * (publish.MAX_OBJECT_BYTES + 1))
    assert cli.main(["publish"]) == 1
    assert "home.json" in capsys.readouterr().err
    assert store.puts == []


def test_dry_run_and_wrong_store(store, monkeypatch, capsys):
    assert cli.main(["publish", "--dry-run"]) == 0
    assert store.puts == []
    monkeypatch.setenv("SILLAGE_DATA_URL", "http://127.0.0.1:%s/public/other" % urlsplit(
        publish.os.environ["VERCEL_BLOB_API_URL"]).port)
    assert cli.main(["publish"]) == 1
    assert "current.json" not in store.blobs
    assert TOKEN not in "".join(capsys.readouterr())


LONG_AGO = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()


def republish(tmp_path, n: int):
    write(tmp_path, companies=40, economy=json.dumps({"n": n}))
    assert cli.main(["publish", "--only", "economie"]) == 0


def age(store):
    """A month later: every upload and every retirement is old."""
    store.uploaded.update(dict.fromkeys(store.uploaded, LONG_AGO))
    if "retired.json" in store.blobs:
        store.blobs["retired.json"] = json.dumps(dict.fromkeys(json.loads(store.blobs["retired.json"]), LONG_AGO)).encode()


def test_prune_waits_seven_days_after_retirement(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    first = current(store)["files"]["economie.json"]
    store.blobs["other.json"] = store.blobs["objects/notes.txt"] = b"{}"
    store.uploaded |= dict.fromkeys(["other.json", "objects/notes.txt"], LONG_AGO)
    age(store)
    republish(tmp_path, 1)  # an old upload that has only just left current.json stays
    assert store.deleted == [] and first in store.blobs
    age(store)
    capsys.readouterr()
    assert cli.main(["publish", "--dry-run", "--only", "economie"]) == 0  # nothing to change: no prune
    write(tmp_path, companies=40, economy='{"n":2}')
    assert cli.main(["publish", "--dry-run", "--only", "economie"]) == 0
    assert f"would delete {first}" in capsys.readouterr().out and store.deleted == []
    republish(tmp_path, 2)
    assert store.deleted == [first]
    assert {"other.json", "objects/notes.txt", "current.json", "retired.json"} <= set(store.blobs)
    assert set(current(store)["files"].values()) <= set(store.blobs)


def test_prune_cap(store, tmp_path, monkeypatch, capsys):
    assert cli.main(["publish"]) == 0
    for n in (1, 2, 3):
        republish(tmp_path, n)
    age(store)
    monkeypatch.setattr(publish, "MAX_DELETIONS", 2)
    republish(tmp_path, 4)
    assert len(store.deleted) == 2
    assert "at most 2 per run" in capsys.readouterr().out


@pytest.mark.parametrize("broken", ["list", "stale"])
def test_no_deletion_without_listing_and_read_back(store, tmp_path, capsys, broken):
    assert cli.main(["publish"]) == 0
    republish(tmp_path, 1)
    age(store)
    store.broken.add(broken)
    capsys.readouterr()
    write(tmp_path, companies=40, economy='{"n":2}')
    # "stale": current.json reads as absent, so only a full publication goes through
    assert cli.main(["publish"] + ([] if broken == "stale" else ["--only", "economie"])) == 0
    assert store.deleted == []
    assert "prune not done" in capsys.readouterr().out


def test_older_than_live_refused(store, tmp_path, capsys):
    meta = tmp_path / "aggregates" / "meta.json"
    meta.write_text(json.dumps({"generatedAt": "2026-12-20T02:00:00Z"}))
    (tmp_path / "economie.json").write_text(json.dumps({"generatedAt": "2026-12-22T10:00:00Z"}))
    assert cli.main(["publish"]) == 0
    store.puts.clear()

    # a laptop's full publish: newer contracts, but an Économie older than the scheduled run's
    meta.write_text(json.dumps({"generatedAt": "2026-12-23T02:00:00Z"}))
    (tmp_path / "economie.json").write_text(json.dumps({"generatedAt": "2026-12-18T10:00:00Z"}))
    assert cli.main(["publish"]) == 1
    assert "economie.json" in capsys.readouterr().err and store.puts == []
    assert cli.main(["publish", "--only", "aggregates"]) == 0

    store.puts.clear()
    meta.write_text(json.dumps({"generatedAt": "2026-12-01T02:00:00Z"}))
    assert cli.main(["publish", "--only", "aggregates"]) == 1
    assert "meta.json" in capsys.readouterr().err and store.puts == []
    assert cli.main(["publish", "--only", "aggregates", "--allow-older"]) == 0


@pytest.mark.parametrize("sources", [[{"id": "decp", "rows": 1000}],  # eu-tam absent
                                     [{"id": "decp", "rows": 1000}, {"id": "eu-tam", "rows": 100}]])  # partial
def test_source_with_fewer_rows_refused(store, tmp_path, capsys, sources):
    meta = tmp_path / "aggregates" / "meta.json"
    meta.write_text(json.dumps({"sources": [{"id": "decp", "rows": 1000}, {"id": "eu-tam", "rows": 500}]}))
    assert cli.main(["publish"]) == 0
    store.puts.clear()
    meta.write_text(json.dumps({"sources": sources}))
    assert cli.main(["publish"]) == 1
    assert "eu-tam 500" in capsys.readouterr().err and store.puts == []
    assert cli.main(["publish", "--allow-shrink"]) == 0


@pytest.mark.parametrize("group", publish.PAGE_GROUPS)
def test_page_group_alone_keeps_the_rest(store, tmp_path, capsys, group):
    assert cli.main(["publish"]) == 0
    before = current(store)["files"]
    write_page(tmp_path, group, n=101, day="2026-12-21")
    write(tmp_path, companies=0)  # the other groups' files are not read
    assert cli.main(["publish", "--only", group]) == 0
    after = current(store)["files"]
    assert set(after) == set(before) and {k for k in after if after[k] != before[k]} == {f"{group}.json"}


@pytest.mark.parametrize("group", publish.PAGE_GROUPS)
def test_page_refusals(store, tmp_path, capsys, group):
    assert cli.main(["publish"]) == 0
    store.puts.clear()
    for kwargs, word in (({"n": 101, "day": "2026-12-19"}, "--allow-older"), ({"n": 10, "day": "2026-12-21"}, "shrink"),
                         ({"day": "2026-12-21", "note": "bad"}, "check(s) failed")):
        write_page(tmp_path, group, **kwargs)
        assert cli.main(["publish", "--only", group]) == 1
        assert word in capsys.readouterr().err and store.puts == []
    (tmp_path / f"{group}.json").unlink()
    assert cli.main(["publish", "--only", group]) == 1
    assert "missing" in capsys.readouterr().err


# ─── Outlets withdrawn from the Médias panel: one accepted drop ─────────────────

def write_medias(root, day, counts: dict[str, int]):
    write_page(root, "medias", day=day, spread={"articles": sum(counts.values())},
               panel={"coverage": {"known": sum(n > 0 for n in counts.values()), "total": len(counts)}},
               outlets=[{"slug": k, "articles": n} for k, n in counts.items()])


def test_withdrawn_outlets_pass_once_and_only_with_the_flag(store, tmp_path, capsys):
    write_medias(tmp_path, "2026-12-20", {"lexpress": 90, "slate": 30, "lemonde": 900, "lefigaro": 800})
    assert cli.main(["publish"]) == 0
    write_medias(tmp_path, "2026-12-21", {"lexpress": 85, "slate": 30, "lemonde": 0, "lefigaro": 0})
    assert cli.main(["publish", "--only", "medias"]) == 1
    assert "retrait=true" in capsys.readouterr().err  # the refusal gives the command
    write_medias(tmp_path, "2026-12-21", {"lexpress": 5, "slate": 0, "lemonde": 0, "lefigaro": 0})
    assert cli.main(["publish", "--only", "medias", "--retrait"]) == 1  # the open outlets are still protected
    write_medias(tmp_path, "2026-12-21", {"lexpress": 85, "slate": 30, "lemonde": 0, "lefigaro": 0})
    assert cli.main(["publish", "--only", "medias", "--retrait"]) == 0
    write_medias(tmp_path, "2026-12-22", {"lexpress": 5, "slate": 0, "lemonde": 0, "lefigaro": 0})
    capsys.readouterr()
    assert cli.main(["publish", "--only", "medias", "--retrait"]) == 1  # worn out: the flag excuses nothing any more
    assert "compared without" not in capsys.readouterr().out


def test_withdrawn_outlets_leave_the_daily_counts_once(store, tmp_path, capsys):
    def hist(day, *days):
        write_page(tmp_path, "medias-historique", day=day, days=[{"day": d, "articles": sum(o.values()), "byOutlet": o,
                   "byCategory": {}} for d, o in days], coverage={"days": len(days), "articles": sum(sum(o.values()) for _, o in days)})
    hist("2026-12-20", ("2026-12-18", {"Le Monde": 40}), ("2026-12-19", {"L'Express": 12, "Le Monde": 50}))
    assert cli.main(["publish"]) == 0
    hist("2026-12-21", ("2026-12-19", {"L'Express": 12}), ("2026-12-20", {"L'Express": 9}))
    assert cli.main(["publish", "--only", "medias-historique"]) == 1
    hist("2026-12-21", ("2026-12-19", {"L'Express": 11}))
    assert cli.main(["publish", "--only", "medias-historique", "--retrait"]) == 1
    hist("2026-12-21", ("2026-12-19", {"L'Express": 12}), ("2026-12-20", {"L'Express": 9}))
    assert cli.main(["publish", "--only", "medias-historique", "--retrait"]) == 0


# ─── The votes group: one main file and its shards, replaced together ──────────

def test_votes_group_is_published_with_its_shards(store):
    assert cli.main(["publish"]) == 0
    files = current(store)["files"]
    assert {"votes.json", "votes/ballots-001.json", "votes/ballots-002.json"} <= set(files)
    assert publish.group_of("votes/ballots-001.json") == publish.group_of("votes.json") == "votes"
    assert publish.group_of("radar.json") == "radar" and publish.group_of("home.json") == "aggregates"


def test_votes_alone_replaces_its_shards_and_keeps_the_rest(store, tmp_path):
    assert cli.main(["publish"]) == 0
    before = current(store)["files"]
    write_votes(tmp_path, n=101, day="2026-12-21", shards=2)
    write(tmp_path, companies=0)
    assert cli.main(["publish", "--only", "votes"]) == 0
    after = current(store)["files"]
    assert set(after) == set(before)
    assert {k for k in after if after[k] != before[k]} == {"votes.json", "votes/ballots-001.json", "votes/ballots-002.json"}


def test_votes_refusals(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    store.puts.clear()
    for kwargs, word in (({"n": 101, "day": "2026-12-19"}, "--allow-older"),  # older than the published file
                         ({"n": 99, "day": "2026-12-21"}, "shrink"),  # one ballot fewer than the last publication
                         ({"n": 101, "day": "2026-12-21", "shards": 1}, "disappear"),  # a shard would be dropped
                         ({"n": 101, "day": "2026-12-21", "note": "bad"}, "check(s) failed")):
        write_votes(tmp_path, **kwargs)
        assert cli.main(["publish", "--only", "votes"]) == 1
        assert word in capsys.readouterr().err and store.puts == []
    write_votes(tmp_path, n=99, day="2026-12-21")
    assert cli.main(["publish", "--only", "votes", "--allow-shrink"]) == 0


def test_votes_missing_or_missing_shard_is_refused(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    (tmp_path / "vpages" / "votes" / "ballots-002.json").unlink()
    assert cli.main(["publish", "--only", "votes"]) == 1
    assert "votes cannot be read" in capsys.readouterr().err
    (tmp_path / "vpages" / "votes.json").unlink()
    assert cli.main(["publish", "--only", "votes"]) == 1
    assert "sillage votes" in capsys.readouterr().err


def test_votes_dry_run_writes_nothing(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    store.puts.clear()
    write_votes(tmp_path, n=101, day="2026-12-21")
    assert cli.main(["publish", "--only", "votes", "--dry-run"]) == 0
    assert store.puts == [] and "dry run" in capsys.readouterr().out


def test_votes_object_over_the_site_cache_limit_is_refused(store, tmp_path, capsys):
    write_votes(tmp_path, pad="x" * (publish.MAX_OBJECT_BYTES + 1))
    assert cli.main(["publish", "--only", "votes", "--dry-run"]) == 1
    assert "votes.json" in capsys.readouterr().err


def test_publishing_needs_no_optional_group():
    """The workflows install `--no-dev` only: importing the command must not need numpy or the sentence model."""
    import subprocess
    import sys

    code = ("import sys; [sys.modules.__setitem__(m, None) for m in ('numpy', 'onnxruntime', 'tokenizers')]; "
            "import sillage.cli, sillage.publish, sillage.pages, sillage.probe")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-600:]


# ─── The communes group: the same shape as votes ───────────────────────────────

def test_communes_alone_replaces_its_files_and_keeps_the_rest(store, tmp_path):
    assert cli.main(["publish"]) == 0
    before = current(store)["files"]
    assert {"communes.json", "communes/index.json", "communes/33.json"} <= set(before)
    write_communes(tmp_path, n=1001, day="2026-12-21")
    assert cli.main(["publish", "--only", "communes"]) == 0
    after = current(store)["files"]
    assert {k for k in after if after[k] != before.get(k)} == {"communes.json", "communes/index.json", "communes/33.json"}
    assert set(after) == set(before)


def test_communes_refusals(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    for kwargs, said in (({"n": 900, "day": "2026-12-21"}, "would shrink"), ({"day": "2026-12-19"}, "was generated"),
                         ({"day": "2026-12-21", "note": "bad"}, "check(s) failed")):
        write_communes(tmp_path, **kwargs)
        assert cli.main(["publish", "--only", "communes"]) == 1
        assert said in capsys.readouterr().err
    (tmp_path / "cpages" / "communes" / "33.json").unlink()
    assert cli.main(["publish", "--only", "communes"]) == 1
    assert "communes cannot be read" in capsys.readouterr().err


# ─── The carte group: a page and one file per département ──────────────────────

def test_carte_alone_replaces_its_files_and_keeps_the_rest(store, tmp_path):
    assert cli.main(["publish"]) == 0
    before = current(store)["files"]
    assert {"carte.json", "carte/01.json", "carte/03.json"} <= set(before)
    write_carte(tmp_path, day="2026-12-21")
    assert cli.main(["publish", "--only", "carte"]) == 0
    after = current(store)["files"]
    assert {k for k in after if after[k] != before.get(k)} == {"carte.json", "carte/01.json", "carte/02.json", "carte/03.json"}
    assert set(after) == set(before)


def test_carte_refusals(store, tmp_path, capsys):
    assert cli.main(["publish"]) == 0
    for kwargs, said in (({"departments": 2, "day": "2026-12-21"}, "would disappear"), ({"day": "2026-12-19"}, "was generated"),
                         ({"day": "2026-12-21", "note": "bad"}, "check(s) failed")):
        write_carte(tmp_path, **kwargs)
        assert cli.main(["publish", "--only", "carte"]) == 1
        assert said in capsys.readouterr().err
    write_carte(tmp_path, day="2026-12-21")
    (tmp_path / "kpages" / "carte" / "02.json").unlink()
    assert cli.main(["publish", "--only", "carte"]) == 1
    assert "carte cannot be read" in capsys.readouterr().err


def test_a_failing_store_is_retried_with_a_growing_pause(monkeypatch):
    """The waits are not slept in the tests above; this one proves what they would be."""
    import httpx

    sleeps: list[float] = []
    monkeypatch.setattr(publish.time, "sleep", sleeps.append)
    answers = iter([503, 503, 503, 200])
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(next(answers))))
    assert publish._request(client, "GET", "http://store.test/x").status_code == 200
    assert sleeps == [1, 2, 4]
    # a server that asks for a pause is obeyed (at most 60 s), then the usual one
    sleeps.clear()
    answers = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200)])
    client = httpx.Client(transport=httpx.MockTransport(lambda request: next(answers)))
    assert publish._request(client, "GET", "http://store.test/x").status_code == 200
    assert sleeps == [7, 1]
    # it gives up after four tries and says what the store answered
    sleeps.clear()
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert publish._request(client, "GET", "http://store.test/x").status_code == 500
    assert sleeps == [1, 2, 4]
    # and the read-back waits are the ones declared
    assert publish.READ_BACK_WAITS == (0, 5, 15, 30, 30)


def test_the_retired_fact_checks_leave_the_published_file_once_and_only_with_the_flag(store, tmp_path, capsys):
    """The Médias file used to carry the fact-check lists: losing them is refused, accepted once with --retrait, then the flag excuses nothing."""
    write_page(tmp_path, "medias", day="2026-12-20", factChecks={"total": 79}, outlets=[{"slug": "lexpress", "articles": 90}])
    assert cli.main(["publish"]) == 0
    write_page(tmp_path, "medias", day="2026-12-21", outlets=[{"slug": "lexpress", "articles": 90}])
    assert cli.main(["publish", "--only", "medias"]) == 1
    assert "factChecks.total 79 -> absent" in capsys.readouterr().err
    assert cli.main(["publish", "--only", "medias", "--retrait"]) == 0
    write_page(tmp_path, "medias", day="2026-12-22", spread={"articles": 5}, outlets=[{"slug": "lexpress", "articles": 5}])
    assert cli.main(["publish", "--only", "medias", "--retrait"]) == 1  # worn out: the open outlets are protected again
