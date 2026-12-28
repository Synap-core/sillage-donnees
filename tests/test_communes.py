"""`sillage communes`: the contract mirror, the derivation on seven real communes, every check that fails the run."""

from __future__ import annotations

import json
import re

import duckdb
import pytest
from test_contract import _compare, _fields, _strip_comments

from sillage import communes as c
from sillage import models_communes as m
from sillage.collectors import fetch_ods
from sillage.config import ROOT
from sillage.manifest import load_sources

FIX = ROOT / "tests" / "fixtures" / "communes" / "ofgl.parquet"  # rows of the real export, 2026-12-25


def _interfaces():
    ts = _strip_comments((ROOT / "contract" / "communes.ts").read_text())
    return {hit[1]: _fields(hit[2]) for hit in re.finditer(r"export interface (\w+) \{(.*?)\n\}", ts, re.S)}


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_communes_interface_mirrored(name):
    errors: list[str] = []
    _compare(name, _interfaces()[name], getattr(m, name), errors)
    assert not errors, "\n".join(errors)


def test_contract_version():
    assert f"COMMUNES_VERSION = {m.COMMUNES_VERSION};" in (ROOT / "contract" / "communes.ts").read_text()
    assert {x for x in dir(m) if isinstance(getattr(m, x), type) and issubclass(getattr(m, x), m.Model)
            and x != "Model"} == set(_interfaces())


@pytest.fixture(scope="module")
def read():
    return c.read(FIX)


@pytest.fixture
def built(read, monkeypatch):
    monkeypatch.setattr(c, "MIN_COMMUNES", 5)
    monkeypatch.setattr(c, "MAX_YEARLY_MOVE", 0.5)  # Paris alone moves the total of seven communes in 2019
    main, files = c.derive(*read, "2026-07-28", "2026-12-25T00:00:00Z")
    return json.loads(main), {k: json.loads(v) for k, v in files.items()}


def failed(main, files) -> set[str]:
    return {n.split(":", 1)[1] for n, ok, _ in c.verify(c.dump(main), {k: c.dump(v) for k, v in files.items()}) if not ok}


def test_the_real_communes_pass(built):
    assert failed(*built) == set()


def test_amounts_are_the_source_s(built):
    main, files = built
    bordeaux = files["communes/33.json"]["communes"]["33063"]
    assert bordeaux["values"]["depenses"][-1] == 504977609 and bordeaux["values"]["dette"][-1] == 412980520
    assert bordeaux["population"][-1] == 268822 and bordeaux["group"]["name"] == "Bordeaux Métropole"
    assert bordeaux["mergedYears"] == []


def test_a_merged_commune_adds_the_former_ones(built):
    merged = built[1]["communes/25.json"]["communes"]["25390"]
    con = duckdb.connect()
    parts, total = con.execute(f"SELECT count(*), round(sum(montant)) FROM '{FIX}' WHERE com_code = '25390' "
                               "AND year(exer) = 2024 AND agregat = 'Encours de dette'").fetchall()[0]
    assert parts == 5 and merged["values"]["dette"][6] == total
    assert merged["mergedYears"] == list(range(2018, 2025))


def test_a_year_without_an_account_is_null_never_zero(built):
    brunet = built[1]["communes/04.json"]["communes"]["04035"]
    assert brunet["population"][-1] is None and {s[-1] for s in brunet["values"].values()} == {None}
    assert brunet["values"]["depenses"][-2] > 0


def test_a_village_without_inhabitants_is_out_of_the_medians(built):
    main, files = built
    assert files["communes/55.json"]["communes"]["55039"]["population"][-1] == 0
    assert next(s for s in main["strata"] if s["code"] == "0")["communes"] == 0


def test_codes_of_corsica_and_overseas(built):
    assert "2A004" in built[1]["communes/2A.json"]["communes"]
    assert ["97105", "Basse-Terre", "971"] in built[1]["communes/index.json"]


def _drop_commune(main, files):
    del files["communes/33.json"]["communes"]["33063"]


def _change_amount(main, files):
    files["communes/33.json"]["communes"]["33063"]["values"]["depenses"][-1] += 1_000_000


def _one_amount_missing(main, files):
    files["communes/33.json"]["communes"]["33063"]["values"]["dette"][0] = None


def _short_series(main, files):
    files["communes/33.json"]["communes"]["33063"]["values"]["dette"].pop()


def _wrong_size(main, files):
    files["communes/33.json"]["communes"]["33063"]["stratum"] = "1"


def _jump(main, files):
    main["national"]["dette"][-1] *= 2


def _part_over_total(main, files):
    main["national"]["personnel"] = [v * 9 for v in main["national"]["personnel"]]


def _few(main, files):
    main["coverage"]["byYear"][-1] = 2


def _word(main, files):
    main["limits"][0] = "Une fraude."


def _bad_code(main, files):
    files["communes/33.json"]["communes"]["33063"]["siren"] = "12"


@pytest.mark.parametrize("break_it, name", [
    (_drop_commune, "liste"), (_change_amount, "total national"), (_one_amount_missing, "années entières"),
    (_wrong_size, "tailles"), (_jump, "évolution"), (_part_over_total, "parties et total"), (_few, "couverture"),
    (_word, "vocabulaire"), (_bad_code, "codes")])
def test_each_check_stops_the_run(built, break_it, name):
    break_it(*built)
    assert name in failed(*built)


def test_a_missing_file_stops_the_run(built):
    del built[1]["communes/33.json"]
    assert "contrat" in failed(*built)


def test_nothing_is_written_when_a_check_fails(read, tmp_path, monkeypatch):
    monkeypatch.setattr(c, "require", lambda sid: (FIX, type("M", (), {"lastUpdated": "2026-07-28", "fetchedAt": ""})))
    assert not all(ok for _, ok, _ in c.run(tmp_path))  # seven communes are not a year of accounts
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(c, "MIN_COMMUNES", 5)
    monkeypatch.setattr(c, "MAX_YEARLY_MOVE", 0.5)  # Paris alone moves the total of seven communes in 2019
    assert all(ok for _, ok, _ in c.run(tmp_path))
    main, files = c.read_files(tmp_path)
    assert all(ok for _, ok, _ in c.verify(main, files))


def test_changed_columns_and_double_rows_are_refused(tmp_path):
    con = duckdb.connect()
    con.execute(f"COPY (SELECT * EXCLUDE (ptot) FROM '{FIX}') TO '{tmp_path}/a.parquet'")
    con.execute(f"COPY (SELECT * FROM '{FIX}' UNION ALL (SELECT * FROM '{FIX}' LIMIT 1)) TO '{tmp_path}/b.parquet'")
    with pytest.raises(ValueError, match="colonnes changées"):
        c.read(tmp_path / "a.parquet")
    with pytest.raises(ValueError, match="deux fois"):
        c.read(tmp_path / "b.parquet")


def test_the_source_asks_for_the_amounts_shown():
    src = load_sources()[c.SRC]
    asked = {a.replace("''", "'") for a in re.findall(r'"([^"]+)"', src.fetch["where"])}
    assert asked == {s for *_, s in c.INDICATORS}
    assert src.fetch["select"].split(",") == src.expected_columns


@pytest.mark.parametrize("told, years", [(None, 8), (8, 8), (None, 9)])
def test_the_table_is_asked_year_by_year_and_counted(monkeypatch, tmp_path, told, years):
    from sillage import collectors

    fetch = load_sources()[c.SRC].fetch
    per_year = duckdb.execute(f"SELECT year(exer), count(*) FROM '{FIX}' GROUP BY 1 ORDER BY 1").fetchall()
    rows = sum(n for _, n in per_year)

    class Answer:
        def __init__(self, doc): self.doc = doc
        def raise_for_status(self): return self
        def json(self): return self.doc

    class Client:
        def __enter__(self): return self
        def __exit__(self, *a): return None
        def get(self, url, params=None):
            if not url.endswith("/records"):
                return Answer({"metas": {"default": {"records_count": 13_540_257, "modified": "2026-07-28T07:16:30+00:00"}}})
            assert params["where"] == fetch["where"]
            if "group_by" in params:
                return Answer({"total_count": years, "results": [
                    {"exer": f"{y}-01-01T00:00:00+00:00", "n": n} for y, n in per_year]})
            return Answer({"total_count": told or rows})

    def download(url, dest, params):
        assert params["select"] == fetch["select"] and params["where"].startswith(f"({fetch['where']}) and exer = date'")
        day = params["where"][-11:-1]
        duckdb.connect().execute(f"COPY (SELECT * FROM '{FIX}' WHERE exer = DATE '{day}') TO '{dest}' (FORMAT parquet)")

    monkeypatch.setattr(collectors, "client", Client)
    monkeypatch.setattr(collectors, "download", download)
    if told or years == 9:
        with pytest.raises(RuntimeError, match="catalog says 8|9 in the table"):
            fetch_ods(load_sources()[c.SRC], tmp_path)
        return
    man = fetch_ods(load_sources()[c.SRC], tmp_path)
    assert man.rows == rows and [p.name for p in tmp_path.iterdir()] == [man.file]  # the yearly pieces are gone
    assert c.read(tmp_path / man.file) == c.read(FIX)


@pytest.mark.parametrize("cut, broken", [(1, "bytes"), (1, "rows"), (9, "bytes")])
def test_an_incomplete_year_is_asked_again_then_refused(monkeypatch, tmp_path, cut, broken):
    from sillage import collectors

    asked = []

    class Client:
        def __enter__(self): return self
        def __exit__(self, *a): return None
        def get(self, url, params=None):
            body = {"total_count": 1, "results": [{"exer": "2025-01-01T00:00:00+00:00", "n": 5}]}
            return type("R", (), {"raise_for_status": lambda s: s, "json": lambda s: body})()

    def download(url, dest, params):
        asked.append(url)
        n = 3 if len(asked) <= cut and broken == "rows" else 5
        duckdb.connect().execute(f"COPY (SELECT * FROM '{FIX}' LIMIT {n}) TO '{dest}' (FORMAT parquet)")
        if len(asked) <= cut and broken == "bytes":
            dest.write_bytes(dest.read_bytes()[:-50])

    monkeypatch.setattr(collectors, "client", Client)
    monkeypatch.setattr(collectors, "download", download)
    monkeypatch.setattr(collectors, "PIECE_WAIT", 0)
    out = tmp_path / "t.parquet"
    ask = lambda: collectors.download_split("b", "u", out, {"select": "s", "where": "w"}, "exer")  # noqa: E731
    if cut == 9:
        with pytest.raises(RuntimeError, match="5 in the table, 4 tries"):
            ask()
        assert len(asked) == 4 and not out.exists()
    else:
        ask()
        assert len(asked) == 2 and collectors.count_rows(out, "parquet") == 5
