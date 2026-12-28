"""Médias flux: metadata-only collection of RSS/Atom feeds (synthetic fixtures, invented titles) and story grouping."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from sillage import cli
from sillage.medias import flux, sujets
from sillage.runlog import RunLog

FIX = Path(__file__).parent / "fixtures" / "medias"
NOW = "2026-12-14T12:00:00Z"


def outlet(id_, name, feed, optout=False):
    return {"id": id_, "name": name, "site": f"https://{id_}.example", "feeds": [feed], "access": "ouvert",
            "tdm": {"optout": optout, "signals": [], "checked": "2026-12-23"}}


PANEL = [outlet("alpha", "Alpha Info", "https://alpha.example/feed.xml"),
         outlet("beta", "Beta Journal", "https://beta.example/feed.xml"),
         outlet("gamma", "Gamma", "https://gamma.example/feed.xml", optout=True),
         outlet("dead", "Dead Gazette", "https://dead.example/feed.xml")]


def server(hits: list, *, dead=True):
    files = {"alpha.example": "alpha.xml", "beta.example": "beta.xml", "gamma.example": "gamma.xml"}

    def handler(req: httpx.Request) -> httpx.Response:
        hits.append((req.url.host, req.url.path, req.headers.get("user-agent"), req.headers.get("if-none-match")))
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.host in files:
            etag = '"v1"'
            if req.headers.get("if-none-match") == etag:
                return httpx.Response(304)
            return httpx.Response(200, content=(FIX / files[req.url.host]).read_bytes(), headers={"ETag": etag})
        if req.url.host == "dead.example":
            return httpx.Response(503)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": flux.USER_AGENT})


def run(tmp_path, hits=None, panel=PANEL):
    hits = [] if hits is None else hits
    log = RunLog("test")
    res = flux.collect(log, panel, tmp_path, server(hits), delay=0, now=NOW)
    return res, log, hits


def test_dedup_on_canonical_url(tmp_path):
    res, _, _ = run(tmp_path)
    rows = flux.read_articles(tmp_path)
    urls = [r["canonical_url"] for r in rows]
    assert len(urls) == len(set(urls)) == res["new"] == 4  # the Beta duplicate of Alpha's festival is dropped
    assert "https://alpha.example/societe/pont-vaucelles-ferme" in urls  # utm_*, fragment removed
    assert "https://alpha.example/culture/festival-quimperlay" in urls  # http → https, trailing slash removed


def test_second_run_is_identical(tmp_path):
    run(tmp_path)
    before = sorted(p.name for p in (tmp_path / "articles").glob("*"))
    rows_before = flux.read_articles(tmp_path)
    res, log, hits = run(tmp_path)
    assert res["new"] == 0
    assert sorted(p.name for p in (tmp_path / "articles").glob("*")) == before
    assert flux.read_articles(tmp_path) == rows_before
    assert any(h[3] == '"v1"' for h in hits)  # conditional GET sent the ETag
    assert [e["http"] for e in log.entries if e["status"] == "ok"] == [304, 304, 304]


def test_metadata_only_and_optout_respected(tmp_path):
    run(tmp_path)
    rows = {r["outlet"]: r for r in flux.read_articles(tmp_path)}
    alpha = next(r for r in flux.read_articles(tmp_path) if "pont" in r["title"] and r["outlet"] == "Alpha Info")
    assert 0 < len(alpha["summary"]) <= flux.SUMMARY_MAX and "<" not in alpha["summary"] and alpha["summary_hash"]
    assert alpha["section"] == "Société" and alpha["published"] == "2026-12-14T07:00:00Z" and alpha["first_seen"] == NOW
    gamma = rows["Gamma"]
    assert gamma["summary"] == "" and gamma["summary_hash"] == ""  # opt-out: nothing from the summary
    blob = json.dumps(flux.read_articles(tmp_path), ensure_ascii=False)
    assert "Inventé" not in blob and "jamais être conservé" not in blob  # no author, no opted-out text
    assert set(rows[next(iter(rows))]) == set(flux.SCHEMA.names)


def test_one_dead_feed_is_recorded_and_stops_nothing(tmp_path):
    res, log, hits = run(tmp_path)
    assert [f["outlet"] for f in res["failed"]] == ["dead"] and "503" in res["failed"][0]["error"]
    assert res["feeds"] == 3 and res["new"] == 4
    assert log.status == "error" and any(e["source"] == "dead" and e["status"] == "error" for e in log.entries)
    assert all(h[2] == flux.USER_AGENT for h in hits)
    assert "dead" not in {r["outlet"] for r in flux.read_articles(tmp_path)}


def test_xml_with_entities_is_refused(tmp_path):
    with pytest.raises(ValueError):
        flux.parse_feed((FIX / "xxe.xml").read_bytes())
    assert len(flux.parse_feed((FIX / "alpha.xml").read_bytes())) == 2


def test_robots_disallow_skips_feed(tmp_path):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /feed.xml\n")
        return httpx.Response(200, content=(FIX / "alpha.xml").read_bytes())

    c = httpx.Client(transport=httpx.MockTransport(handler))
    res = flux.collect(RunLog("t"), PANEL[:1], tmp_path, c, delay=0, now=NOW)
    assert res["new"] == 0 and "robots.txt" in res["failed"][0]["error"]


# ─── Only the open outlets ───────────────────────────────────────────────────

def test_only_an_explicit_ouvert_is_read(tmp_path):
    panel = [{**PANEL[0], "access": "ecarte"}, {**PANEL[1], "access": "a-demander"},
             {k: v for k, v in PANEL[2].items() if k != "access"}, {**PANEL[2], "id": "delta", "name": "Delta"}]
    assert [flux.is_open(o) for o in panel] == [False, False, False, True]  # no value is a no
    res, _, hits = run(tmp_path, panel=panel)
    assert {h[0] for h in hits} == {"gamma.example"} and res["outlets"] == 1  # not even robots.txt of the others
    assert {r["outlet"] for r in flux.read_articles(tmp_path)} == {"Delta"}


def test_first_run_purges_what_was_kept(tmp_path):
    run(tmp_path)
    before = flux.read_articles(tmp_path)
    assert {r["outlet"] for r in before} == {"Alpha Info", "Beta Journal", "Gamma"}
    closed = [PANEL[0], {**PANEL[1], "access": "ecarte"}, {**PANEL[2], "access": "a-demander"}]
    assert {r["outlet"] for r in flux.open_articles(tmp_path, closed)} == {"Alpha Info"}  # the analysis skips them even before the purge
    res, _, _ = run(tmp_path, panel=closed)
    after = flux.read_articles(tmp_path)
    assert after == [r for r in before if r["outlet"] == "Alpha Info"] and res["purged"] == len(before) - len(after) > 0
    assert set(flux._load_state(tmp_path)) == {"https://alpha.example/feed.xml"}
    assert not list((tmp_path / "articles").glob("*.tmp"))
    assert flux.purge(tmp_path, closed) == 0  # once done, nothing more


def test_a_reservation_that_appears_stops_the_feed(tmp_path):
    def handler(req):
        return httpx.Response(200, content=(FIX / "alpha.xml").read_bytes(), headers={"tdm-reservation": "1"}) \
            if req.url.path != "/robots.txt" else httpx.Response(404)
    res = flux.collect(RunLog("t"), PANEL[:1], tmp_path, httpx.Client(transport=httpx.MockTransport(handler)), delay=0, now=NOW)
    assert res["new"] == 0 and "reserves" in res["failed"][0]["error"]


def test_the_analysis_never_reads_the_raw_store():
    """Every analysis goes through `open_articles`: `read_articles` is for the store's own upkeep."""
    src = Path(flux.__file__).parents[1]
    users = {p.name for p in src.rglob("*.py") if "read_articles(" in p.read_text(encoding="utf-8")}
    assert users == {"flux.py"}


def test_panel_access_is_decided_dated_and_explained():
    panel = flux.load_panel()
    assert {o["id"] for o in panel if flux.is_open(o)} == {"lexpress", "mediapart", "publicsenat", "slate"}
    for o in panel:
        assert o["access"] in {"ouvert", "ecarte", "a-demander", "sans-archive"} and o["accessWhy"] and o["accessChecked"], o["id"]
    assert not sujets.enough(panel)
    archives = Path(flux.__file__).with_name("archives.yaml")  # the archives' own list, when it is there, must agree
    if archives.exists():
        theirs = {o["id"]: o["access"] for o in yaml.safe_load(archives.read_text(encoding="utf-8"))["outlets"]}
        assert {o["id"]: o["access"] for o in panel if o["id"] in theirs and theirs[o["id"]] != o["access"]} == {}


def test_panel_is_coherent():
    panel = flux.load_panel()
    assert len(panel) >= 25 and len({o["id"] for o in panel}) == len(panel)
    for o in panel:
        assert o["feeds"] and all(f.startswith("https://") for f in o["feeds"]) and o["tdm"]["checked"]
        assert o["tdm"]["optout"] == bool(o["tdm"]["signals"])


# ─── Grouping ────────────────────────────────────────────────────────────────

def art(outlet_, title, hour, day=14):
    t = f"2026-12-{day:02d}T{hour:02d}:00:00Z"
    return {"outlet": outlet_, "title": title, "url": f"https://{outlet_}.example/{abs(hash(title))}",
            "canonical_url": f"https://{outlet_}.example/{abs(hash(title))}", "published": t, "section": "",
            "first_seen": t, "summary_hash": "", "summary": ""}


NAMES = ["A", "B", "C", "D", "E"]


def test_grouping_true_case():
    arts = [art("A", "Crue de la Sorne : le pont de Vaucelles fermé", 7), art("B", "Le pont de Vaucelles interdit après la crue", 9),
            art("C", "Vaucelles : la crue de la Sorne coupe le pont", 20),
            art("D", "Le festival de Quimperlay annonce sa programmation", 8)] + [
        art("E", f"Sujet isolé numéro {n} sans rapport zebra{n}", 5) for n in range(30)]
    stories = sujets.group(arts, NAMES)
    assert len(stories) == 1
    s = stories[0]
    assert s["outletCount"] == 3 and sorted(s["articles"]) == ["A", "B", "C"] and s["notCovered"] == ["D", "E"]
    assert {"vaucelles", "sorne"} <= set(s["keywords"])


def test_grouping_false_cases():
    two_outlets = [art("A", "Crue de la Sorne : le pont de Vaucelles fermé", 7), art("B", "Le pont de Vaucelles interdit après la crue", 9)]
    assert sujets.group(two_outlets, NAMES) == []  # only 2 outlets
    too_late = two_outlets + [art("C", "Vaucelles : la crue de la Sorne coupe le pont", 8, day=17)]
    assert sujets.group(too_late, NAMES) == []  # third article 3 days later
    one_word = two_outlets + [art("C", "Vaucelles accueille un marché de Noël", 10)]
    assert sujets.group(one_word, NAMES) == []  # one shared word is not enough
    same_outlet = two_outlets + [art("B", "Pont de Vaucelles : la crue de la Sorne continue", 10)]
    assert sujets.group(same_outlet, NAMES) == []  # a second article of the same outlet is not a third outlet


def test_cli_writes_sujets_and_is_deterministic(tmp_path, monkeypatch):
    run(tmp_path)
    dest = tmp_path / "sujets.json"
    d1 = sujets.run(dest, store=tmp_path, panel=PANEL)
    assert d1["articlesRead"] == 4 and d1["method"]["minOutlets"] == 3
    # Alpha, Beta, Gamma all cover the flood: one story, the dead outlet listed as not covering it
    assert [s["outletCount"] for s in d1["stories"]] == [3]
    assert d1["stories"][0]["notCovered"] == ["Dead Gazette"]
    d2 = sujets.run(dest, store=tmp_path, panel=PANEL)
    assert {**d1, "generatedAt": ""} == {**d2, "generatedAt": ""}
    assert json.loads(dest.read_text())["stories"][0]["articles"]["Gamma"][0]["url"] == "https://gamma.example/a/123"


def test_cli_registered():
    with pytest.raises(SystemExit):
        cli.main(["medias-flux", "--bogus"])


def test_dates_are_not_topics_and_chains_are_cut():
    assert sujets.words("Le 23 décembre 2026, la grève du lundi") == {"greve"}
    # two real stories bridged by one article sharing 2 words with each: the bridge is cut away from the story
    a = [art(o, "Incendie à l'usine Verrier de Lombrac : cinq blessés", 8) for o in "ABC"]
    b = [art(o, "Tempête sur la presqu'île de Kerlouan : routes coupées", 9) for o in "DEF"]
    bridge = [art("G", "Incendie, tempête : usine Verrier, Kerlouan routes", 9)]
    stories = sujets.group(a + b + bridge, list("ABCDEFG"))
    assert sorted(list(s["articles"]) for s in stories) == [["A", "B", "C"], ["D", "E", "F"]]
