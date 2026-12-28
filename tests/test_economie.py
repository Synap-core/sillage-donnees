"""Sillage Économie: the derivation reproduces, record for record, what was loaded by hand in the pod."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from sillage import economie as eco
from sillage import runlog
from sillage.collectors.eurostat import jsonstat_rows

FIX = Path(__file__).parent / "fixtures" / "economie"


def rows(name: str) -> list[dict]:
    return list(jsonstat_rows(json.loads((FIX / f"{name}.json").read_text())))


@pytest.fixture(scope="module")
def doc() -> dict:
    return eco.derive(rows("namq_10_gdp"), rows("nasa_10_nf_tr"))


@pytest.fixture(scope="module")
def pod() -> dict:
    return json.loads((FIX / "pod-baseline.json").read_text())


def by_title(items: list[dict]) -> dict[str, dict]:
    return {x["title"]: x for x in items if x["country"] == "FR"}


def test_flows_are_the_pods_flows(doc, pod):
    got = by_title(doc["flows"])
    assert got.keys() == pod["flows"].keys()
    names = {"amount": "amount", "operation-code": "operationCode", "allocation": "allocation",
             "flow-family": "family", "value-status": "valueStatus", "source-ref": "sourceRef"}
    for title, want in pod["flows"].items():
        assert {k: got[title][names[k]] for k in want} == want, title


def test_series_are_the_pods_series(doc, pod):
    got = by_title(doc["series"])
    assert got.keys() == pod["series"].keys()
    for title, want in pod["series"].items():
        s = got[title]
        assert (s["sourceCode"], s["unit"], s["direction"], s["lastPeriod"]) == (
            want["source-code"], want["unit"], want["direction"], want["last-period"]), title
        if s["key"].endswith(":RESIDU"):
            continue  # its own test below
        assert s["observations"] == want["observations"], title


def test_the_residual_adds_up_and_stays_within_rounding_of_the_pods(doc, pod):
    """Growth − components, all as published. The hand load rounded in another order: 0.01 off in some quarters."""
    series = {s["key"].rsplit(":", 1)[1]: s for s in doc["series"] if s["country"] == "FR" and s["source"] == eco.QUARTERLY}
    residual = series.pop("RESIDU")
    growth = series.pop("B1GQ")["observations"]
    for t, x in residual["observations"].items():
        assert x == pytest.approx(growth[t] - sum(s["observations"][t] for s in series.values()), abs=1e-9), t
    want = pod["series"][residual["title"]]["observations"]
    assert residual["observations"] == pytest.approx(want, abs=0.0201)


def test_episodes_and_verdicts_are_the_pods(doc, pod):
    got = by_title(doc["episodes"])
    assert got.keys() == pod["episodes"].keys()
    for title, want in pod["episodes"].items():
        e = got[title]
        assert (e["startPeriod"], e["endPeriod"], e["gdpChange"]) == (want["start-period"], want["end-period"], want["gdp-change"])
        assert (e["startDate"], e["endDate"]) == (want["start-date"][:10], want["end-date"][:10])
        assert e["contributions"] == want["contributions"], title
        assert e["content"] == want["content"], title
    checks = by_title(doc["checks"])
    assert {t: (c["period"], c["verdict"], c["method"]) for t, c in checks.items()} == {
        t: (c["period"], c["verdict"], c["method"]) for t, c in pod["checks"].items()}


def test_every_country_uses_the_same_rule(doc):
    assert [c["code"] for c in doc["countries"]] == ["FR", "DE", "IT", "ES", "NL"]
    growth = {s["country"]: s["observations"] for s in doc["series"] if s["key"].endswith(":namq_10_gdp:B1GQ")}
    for e in doc["episodes"]:
        span = eco._quarters(e["startPeriod"], e["endPeriod"])
        assert len(span) >= 2
        assert all(growth[e["country"]][t] <= 0 for t in span), e["title"]
        assert e["ongoing"] == (e["endPeriod"] == max(growth[e["country"]])), e["title"]
        c = e["contributions"]
        assert c["commerce extérieur net"] == pytest.approx(c["exportations"] + c["importations"], abs=0.011)


def test_verify_passes_and_catches_a_lost_recession_and_a_broken_circuit(doc):
    assert [n for n, ok, _ in eco.verify(doc) if not ok] == []
    lost = {**doc, "episodes": [e for e in doc["episodes"] if e["key"] != "FR:2012-Q1"]}
    assert [n for n, ok, _ in eco.verify(lost) if not ok] == ["economie:recession:2012-Q1"]
    broken = copy.deepcopy(doc)
    next(f for f in broken["flows"] if f["operationCode"] == "P6")["amount"] += 50
    assert [n for n, ok, _ in eco.verify(broken) if not ok] == ["economie:circuit:2025"]


def quarterly(gdp: list[float]) -> list[dict]:
    quarters = eco._quarters("2020-Q1", "2030-Q4")
    return [{"geo": "FR", "na_item": i, "time": t, "value": v if i == "B1GQ" else 10.0}
            for t, v in zip(quarters, gdp) for i in ["B1GQ", *(x for _, x, _ in eco.COMPONENTS)]]


def test_one_falling_quarter_is_not_a_recession_and_two_are():
    g = eco.Growth(quarterly([100, 99, 101, 100, 98, 102, 101, 100]), "FR")
    assert g.recessions() == [("2020-Q4", "2021-Q1"), ("2021-Q3", "2021-Q4")]
    assert [e["ongoing"] for e in eco.episodes(g)] == [False, True]


def test_a_hole_in_the_quarters_is_refused():
    data = [r for r in quarterly([100, 99, 98, 97]) if not (r["time"] == "2020-Q3" and r["na_item"] == "P6")]
    with pytest.raises(ValueError, match="2020-Q3"):
        eco.Growth(data, "FR")


@pytest.mark.parametrize("investment, net, verdict", [
    (-2.0, -1.0, "conforme aux données"), (-0.6, -0.9, "partiellement conforme"), (-0.2, -0.9, "contredit par les données"),
    (0.3, 0.5, "contredit par les données")])
def test_investment_rule(investment, net, verdict):
    ep = {"key": "FR:x", "country": "FR", "title": "t", "startPeriod": "a", "endPeriod": "b", "gdpChange": -1.0,
          "contributions": {"consommation des ménages": 0.4, "investissement (FBCF)": investment, "commerce extérieur net": net}}
    assert eco.investment_test(ep)["verdict"] == verdict


def test_two_runs_in_the_same_second_keep_both_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(runlog, "RUNS", tmp_path)
    a, b = runlog.RunLog("collect a"), runlog.RunLog("collect b")
    b.startedAt = a.startedAt
    paths = [a.write(), b.write()]
    assert len(set(paths)) == 2
    assert [json.loads(Path(p).read_text())["command"] for p in paths] == ["collect a", "collect b"]
