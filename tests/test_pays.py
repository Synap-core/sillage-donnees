"""`sillage pays`: the contract mirror, the derivation on real (frozen) Eurostat answers, every check that fails the run,
and, marked real, three values per indicator read again from the API."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import time
from types import SimpleNamespace

import httpx
import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import models_pays as m
from sillage import pays
from sillage.collectors.eurostat import API, jsonstat_rows
from sillage.config import ROOT
from sillage.manifest import load_sources

FIX = ROOT / "tests" / "fixtures" / "pays"
TODAY = dt.date(2026, 12, 24)  # the day the fixtures were collected: freshness is judged from it


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "pays.ts").read_text())
    out = {}
    for hit in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = hit.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[hit.group(1)] = _fields(ts[hit.end():i - 1])
    return out


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_pays_interface_mirrored(name):
    model = getattr(m, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"PAYS_VERSION = {m.PAYS_VERSION};" in (ROOT / "contract" / "pays.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
            and x != "Model"} == set(_interfaces())


@pytest.fixture(scope="module")
def inputs():
    rows, mans = {}, {}
    for spec in pays.INDICATORS:
        doc = json.loads((FIX / f"{spec.source}.json").read_text())
        rows[spec.source] = list(jsonstat_rows(doc))
        mans[spec.source] = SimpleNamespace(lastUpdated=doc["updated"][:10], fetchedAt=f"{TODAY}T00:00:00Z",
                                            extra={"updated": doc["updated"]})
    return rows, mans


@pytest.fixture(scope="module")
def doc(inputs):
    return pays.derive(*inputs)


def checks(doc, today=TODAY):
    return {n: (ok, d) for n, ok, d in pays.verify(pays.dump(doc), today)}


def failed(results):
    return sorted(n for n, (ok, _) in results.items() if not ok)


def test_the_ten_indicators_pass_every_check(doc):
    results = checks(doc)
    assert failed(results) == [], {n: d for n, (ok, d) in results.items() if not ok}
    assert [i["id"] for i in doc["indicators"]] == ["croissance", "chomage", "emploi", "inflation", "revenu", "logement",
                                                    "dette", "deficit", "pauvrete", "compte-courant"]
    assert list(doc["indicators"][0]["series"]) == ["FR", "DE", "IT", "ES", "NL", "EU27_2020"]
    assert len(pays.dump(doc)) < 1_500_000 and doc["coverage"]["series"] == 60


def test_same_inputs_same_bytes(inputs, doc):
    assert pays.dump(pays.derive(*inputs)) == pays.dump(doc)
    assert doc["generatedAt"] == "2026-12-23T10:00:00Z"  # the newest dataset update, in UTC


def test_values_are_the_published_ones(doc):
    """Spot values read in the API on 24/12/2026: nothing rounded, flags kept, nothing judged."""
    by = {i["id"]: i for i in doc["indicators"]}
    assert by["emploi"]["latest"]["FR"] == {"period": "2025", "value": 75.4, "flag": "d"}
    assert by["chomage"]["latest"]["FR"]["period"] == "2026-10"
    assert by["dette"]["latest"]["FR"] == {"period": "2026-Q2", "value": 119.1, "flag": "p"}
    assert by["deficit"]["latest"]["FR"]["value"] == -5.1 and by["deficit"]["previousYear"]["FR"]["period"] == "2024"
    assert by["compte-courant"]["source"]["dataset"] == "tipsbp20"
    assert all(i["goodDirection"] is None for i in doc["indicators"])
    assert next(p for p in by["inflation"]["series"]["FR"] if p[0] == "2000-01")[2] == "e"


def test_the_eu_current_account_is_the_extra_eu_balance(inputs):
    rows, _ = inputs
    spec = next(s for s in pays.INDICATORS if s.id == "compte-courant")
    assert {r["partner"] for r in rows[spec.source] if r["geo"] == "EU27_2020"} == {"EXT_EU27_2020"}
    assert any(r["geo"] == "FR" and r["partner"] == "WRL_REST" for r in rows[spec.source])
    assert any("hors UE" in t for t in next(i for i in pays.derive(*inputs)["indicators"] if i["id"] == spec.id)["limits"])


def test_a_missing_value_stays_missing(inputs):
    rows, mans = inputs
    spec = next(s for s in pays.INDICATORS if s.id == "dette")
    cut = {**rows, spec.source: [r for r in rows[spec.source] if not (r["geo"] == "DE" and r["time"] == "2010-Q2")]}
    ind = next(i for i in pays.derive(cut, mans)["indicators"] if i["id"] == "dette")
    assert ["2010-Q2", None, None] in ind["series"]["DE"]
    assert [p[0] for p in ind["series"]["DE"]] == pays.periods("2000-Q1", "2026-Q2")  # the period is still listed


def test_two_values_for_a_period_are_refused(inputs):
    rows, mans = inputs
    spec = next(s for s in pays.INDICATORS if s.id == "dette")
    twice = {**rows, spec.source: rows[spec.source] + [dict(rows[spec.source][0], na_item="GD")]}
    twice[spec.source][0]["value"] += 1  # the same cell twice
    with pytest.raises(ValueError, match="two values"):
        pays.derive(twice, mans)


# ─── Each check fails the run ──────────────────────────────────────────────────

def mutate(doc, fn, ind="chomage"):
    d = copy.deepcopy(doc)
    fn(next(i for i in d["indicators"] if i["id"] == ind))
    return d


def test_value_out_of_range(doc):
    bad = mutate(doc, lambda i: i["series"]["FR"].__setitem__(-1, ["2026-10", 83.0, None]))
    assert failed(checks(bad)) == ["pays:chomage:plage"]


def test_latest_too_old_for_its_frequency(doc):
    late = checks(doc, TODAY + dt.timedelta(days=200))
    assert failed(late) == [f"pays:{i}:fraicheur" for i in ("chomage", "dette", "inflation", "logement")]
    assert late["pays:emploi:fraicheur"][0]  # a year-long lag is normal for an annual series


def test_france_must_be_present(doc):
    bad = mutate(doc, lambda i: i["series"].update({"FR": []}))
    assert "pays:chomage:pays" in failed(checks(bad))
    assert "pays:chomage:pays" in failed(checks(mutate(doc, lambda i: i["series"].pop("FR"))))


def test_no_silent_gap(doc):
    assert failed(checks(mutate(doc, lambda i: i["series"]["FR"].pop(100)))) == ["pays:chomage:trous"]
    assert failed(checks(mutate(doc, lambda i: i["series"]["FR"].__setitem__(100, [i["series"]["FR"][100][0], None, None])))) \
        == ["pays:chomage:trous"]  # a hole in France's series is refused, however explicit
    ok = mutate(doc, lambda i: i["series"]["DE"].__setitem__(100, [i["series"]["DE"][100][0], None, None]))
    assert failed(checks(ok)) == []  # elsewhere it is shown as missing


def test_unknown_flag_wrong_unit_of_time_and_judgement(doc):
    assert failed(checks(mutate(doc, lambda i: i["series"]["FR"].__setitem__(-1, ["2026-10", 8.3, "x"])))) == ["pays:chomage:drapeaux"]
    assert failed(checks(mutate(doc, lambda i: i.update(goodDirection="down")))) == ["pays:contrat"]  # the contract says null


def test_vocabulary_and_size(doc):
    assert failed(checks(mutate(doc, lambda i: i.update(definition="Un signe de corruption")))) == ["pays:vocabulaire"]
    big = copy.deepcopy(doc)
    big["indicators"][0]["limits"] = ["x" * 1_500_000]
    assert "pays:taille" in failed(checks(big))


# ─── Periods ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("period, before, end", [("2025", "2024", dt.date(2025, 12, 31)),
                                                 ("2026-Q1", "2025-Q1", dt.date(2026, 3, 31)),
                                                 ("2026-02", "2025-02", dt.date(2026, 2, 28)),
                                                 ("2026-12", "2025-12", dt.date(2026, 12, 31))])
def test_periods(period, before, end):
    assert pays.a_year_before(period) == before and pays.end_of(period) == end


def test_shift_crosses_years():
    assert pays.shift("2025-Q4", 1) == "2026-Q1" and pays.shift("2026-01", -1) == "2025-12"
    assert pays.periods("2025-11", "2026-02") == ["2025-11", "2025-12", "2026-01", "2026-02"]


# ─── Real: three values per indicator read again from the API ──────────────────

PUBLISHED = ROOT / "out" / "pays" / "pays.json"


def _picks(ind: dict) -> list[tuple[str, str]]:
    """France and the EU at their latest period, Germany halfway through its history: (country, period)."""
    mid = [p for p, v, _ in ind["series"]["DE"] if v is not None]
    return [("FR", ind["latest"]["FR"]["period"]), ("EU27_2020", ind["latest"]["EU27_2020"]["period"]),
            ("DE", mid[len(mid) // 2])]


def _ask(c: httpx.Client, dataset: str, params: dict) -> dict:
    """One request, again after a pause if Eurostat answers with a server error (it does, now and then)."""
    for attempt in range(4):
        time.sleep(1 + 2 * attempt)
        r = c.get(API.format(dataset=dataset), params={"format": "JSON", **params})
        if r.status_code == 200 and "error" not in r.json():
            return r.json()
    raise AssertionError(f"{dataset} {params}: HTTP {r.status_code} {r.text[:150]}")


@pytest.mark.real
@pytest.mark.skipif(not PUBLISHED.exists(), reason="no out/pays/pays.json: run `sillage collect pays` then `sillage pays`")
def test_three_values_per_indicator_against_the_api():
    """One request at a time, built from the indicator specs (not from sources.yaml): the file says what the API says."""
    page = json.loads(PUBLISHED.read_bytes())
    wrong = []
    with httpx.Client(timeout=60, headers={"user-agent": "Sillage-collectors-tests"}) as c:
        for ind in page["indicators"]:
            spec = next(s for s in pays.INDICATORS if s.id == ind["id"])
            for geo, period in _picks(ind):
                dims = spec.dims | spec.by_geo.get(geo, {})
                answer = _ask(c, ind["source"]["dataset"], {"geo": geo, "time": period, **dims})
                got = [x for x in jsonstat_rows(answer) if x["time"] == period and x["geo"] == geo]
                point = next(p for p in ind["series"][geo] if p[0] == period)
                if len(got) != 1 or (got[0]["value"], got[0]["status"]) != (point[1], point[2]):
                    wrong.append((ind["id"], geo, period, point[1:], [(x["value"], x["status"]) for x in got]))
    assert not wrong, wrong


def test_the_specs_agree_with_sources_yaml():
    for spec in pays.INDICATORS:
        raw = load_sources()[spec.source].raw
        assert raw["fetch"]["dataset"]
        for dim, value in spec.dims.items():
            codes = raw["expected_codes"].get(dim)
            assert codes is None or value in codes, (spec.id, dim, value)
