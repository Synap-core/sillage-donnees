"""The daily counts kept in the published store: they only grow, and they hold no title, address or name."""

from __future__ import annotations

import datetime as dt
import json

from sillage import publish
from sillage.medias import flux, historique

NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)


PANEL = [{"id": n.lower(), "name": n, "access": "ouvert"} for n in ("Alpha", "Beta")]
BETA_OUT = [PANEL[0], PANEL[1] | {"access": "ecarte"}]


def art(outlet, day, section="politique", n=0, published=True):
    return {"outlet": outlet, "title": f"Titre inventé {outlet} {day} {n}", "url": f"https://{outlet}.example/{section}/{day}-{n}",
            "canonical_url": "", "published": f"{day}T08:00:00Z" if published else "", "section": section,
            "first_seen": f"{day}T09:00:00Z", "summary_hash": "", "summary": ""}


ARTICLES = [art("Alpha", "2026-12-25", n=i) for i in range(3)] + [art("Beta", "2026-12-25", "sport"),
            art("Alpha", "2026-12-26", "inconnue"), art("Beta", "2026-12-26", published=False)]


def test_counts_by_day_outlet_and_category():
    days = historique.count(ARTICLES)
    d = days["2026-12-25"]
    assert d["articles"] == 4 and d["byOutlet"] == {"Alpha": 3, "Beta": 1}
    assert d["byCategory"] == {"Politique": 3, "Sport": 1}
    assert days["2026-12-26"]["byCategory"] == {"Politique": 1, "Non classé": 1}  # an undated article counts the day it was seen


def test_a_smaller_count_never_replaces_a_published_day():
    old = [{"day": "2026-12-20", "articles": 9, "byCategory": {"Sport": 9}, "byOutlet": {"Alpha": 9}}]
    fresh = {"2026-12-20": {"day": "2026-12-20", "articles": 2, "byCategory": {"Sport": 2}, "byOutlet": {"Alpha": 2}},
             "2026-12-21": {"day": "2026-12-21", "articles": 1, "byCategory": {"Sport": 1}, "byOutlet": {"Alpha": 1}}}
    merged = historique.merge(old, fresh)
    assert [d["day"] for d in merged] == ["2026-12-20", "2026-12-21"] and merged[0]["articles"] == 9
    fresh["2026-12-20"]["articles"] = 11
    assert historique.merge(old, fresh)[0]["articles"] == 11


def build(previous=None, articles=ARTICLES):
    return historique.dump(historique.build(articles, previous, NOW))


def test_file_has_counts_only():
    body = build()
    assert all(ok for _, ok, _ in historique.verify(body, panel=PANEL))
    assert [n for n, ok, _ in historique.verify(body, panel=BETA_OUT) if not ok] == ["historique:acces"]
    text = body.decode()
    assert "Titre inventé" not in text and "https://" not in text and "summary" not in text
    assert json.loads(text)["coverage"] == {"days": 2, "articles": 6}


def test_verify_refuses_lost_days_and_wrong_totals():
    previous = json.loads(build())
    shorter = json.loads(build(articles=ARTICLES[:4]))
    shorter["days"] = shorter["days"][:1]
    res = dict((n, ok) for n, ok, _ in historique.verify(historique.dump(shorter), previous, PANEL))
    assert res["historique:rien-perdu"] is False
    broken = json.loads(build())
    broken["days"][0]["byOutlet"]["Alpha"] += 1
    assert dict((n, ok) for n, ok, _ in historique.verify(historique.dump(broken), panel=PANEL))["historique:comptes"] is False


def test_run_keeps_history_when_the_cache_is_lost(tmp_path):
    flux.append_articles(tmp_path / "store", ARTICLES, "20261226T000000Z")
    old = json.loads(build())
    lost_cache = [art("Alpha", "2026-12-27")]  # a store that holds only today
    flux.append_articles(tmp_path / "lost", lost_cache, "20261227T000000Z")
    results, warnings = historique.run(tmp_path / "lost", tmp_path / "out.json", previous=old, now=NOW, panel=PANEL)
    assert all(ok for _, ok, _ in results) and warnings  # the loss of the cache is said
    doc = json.loads((tmp_path / "out.json").read_text())
    assert [d["day"] for d in doc["days"]] == ["2026-12-25", "2026-12-26", "2026-12-27"]
    assert doc["coverage"]["articles"] == 7


def test_run_without_articles_writes_nothing(tmp_path):
    results, _ = historique.run(tmp_path / "empty", tmp_path / "out.json", previous=None, now=NOW)
    assert not results[0][1] and not (tmp_path / "out.json").exists()


def test_withdrawal_is_refused_then_accepted_once(tmp_path):
    """Beta is withdrawn: its counts leave the past, Alpha's may not drop, and the exception wears out by itself."""
    store, out = tmp_path / "store", tmp_path / "out.json"
    flux.append_articles(store, ARTICLES, "20261226T000000Z")
    live = json.loads(build())
    results, _ = historique.run(store, out, previous=live, now=NOW, panel=BETA_OUT)
    assert [n for n, ok, _ in results if not ok] == ["historique:retrait"] and "retrait=true" in results[0][2] and not out.exists()

    results, warnings = historique.run(store, out, previous=live, now=NOW, panel=BETA_OUT, retrait=True)
    assert all(ok for _, ok, _ in results) and "une seule fois" in warnings[0]
    doc = json.loads(out.read_text())
    assert "Beta" not in out.read_text()
    assert [(d["day"], d["articles"], d["byCategory"]) for d in doc["days"]] == [
        ("2026-12-25", 3, {"Politique": 3}), ("2026-12-26", 1, {"Non classé": 1})]
    assert historique.withdrawn(doc, BETA_OUT) == [] and historique.without_withdrawn(doc, BETA_OUT) is doc  # nothing left to except

    # The next day the flag changes nothing, and « rien perdu » holds again.
    results, warnings = historique.run(store, out, previous=doc, now=NOW, panel=BETA_OUT, retrait=True)
    assert all(ok for _, ok, _ in results) and not warnings
    less = historique.build(ARTICLES[:2], None, NOW)
    assert "historique:rien-perdu" in [n for n, ok, _ in historique.verify(historique.dump(less), doc, BETA_OUT) if not ok]


def test_withdrawal_keeps_an_open_outlets_past_when_the_cache_is_lost(tmp_path):
    flux.append_articles(tmp_path / "lost", [art("Alpha", "2026-12-27")], "20261227T000000Z")
    results, warnings = historique.run(tmp_path / "lost", tmp_path / "o.json", previous=json.loads(build()), now=NOW,
                                       panel=BETA_OUT, retrait=True)
    assert all(ok for _, ok, _ in results) and "sans rubrique" in warnings[0]
    days = json.loads((tmp_path / "o.json").read_text())["days"]
    assert [(d["day"], d["byOutlet"]) for d in days] == [("2026-12-25", {"Alpha": 3}), ("2026-12-26", {"Alpha": 1}), ("2026-12-27", {"Alpha": 1})]


def test_it_is_its_own_publish_group():
    assert "medias-historique" in publish.GROUPS and "medias-historique" in publish.PAGE_GROUPS
    assert publish.group_of("medias-historique.json") == "medias-historique"
    assert publish.PAGE_COUNTS["medias-historique"]
