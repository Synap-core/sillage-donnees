"""`sillage fraicheur`: the watcher reads the published store and fails, in plain French, on a late file."""

from __future__ import annotations

import datetime as dt
import json

from sillage import cli, fraicheur, publish

NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)


def docs(**age_days):
    """One document per group, `age_days` before NOW (default: this morning)."""
    out = {}
    for group in fraicheur.RULES:
        when = NOW - dt.timedelta(days=age_days.get(group.replace("-", "_"), 0.1))
        out[group] = {"generatedAt": when.strftime("%Y-%m-%dT%H:%M:%SZ")}
    return out


def test_every_published_group_has_one_rule():
    assert set(fraicheur.RULES) == set(publish.GROUPS)  # a new group cannot be published unwatched
    assert all(r.max_days > 0 and r.rhythm and r.file.endswith(".json") for r in fraicheur.RULES.values())


def test_everything_fresh():
    rows = fraicheur.judge(docs(), NOW)
    assert {r["status"] for r in rows} == {"a-jour"}


def test_late_file_says_which_and_since_when():
    rows = {r["group"]: r for r in fraicheur.judge(docs(radar=20), NOW)}
    assert rows["radar"]["status"] == "en-retard"
    assert "20 jours" in rows["radar"]["message"] and "radar.json" in rows["radar"]["message"]
    assert "9 jours" in rows["radar"]["message"]  # the declared limit
    assert rows["votes"]["status"] == "a-jour"


def test_each_limit_is_exclusive_of_its_day():
    rule = fraicheur.RULES["pays"]
    at, past = (fraicheur.judge(docs(pays=d), NOW)[1] for d in (rule.max_days, rule.max_days + 0.5))
    assert at["group"] == "pays" and at["status"] == "a-jour" and past["status"] == "en-retard"


def test_absent_or_undated_file_is_not_fresh():
    d = docs()
    d["economie"], d["votes"] = None, {"version": 1}
    by = {r["group"]: r["status"] for r in fraicheur.judge(d, NOW)}
    assert by["economie"] == "absent" and by["votes"] == "sans-date"


def test_table_is_publishable(tmp_path):
    rows, late = fraicheur.run(tmp_path / "f.json", NOW, docs(medias=5))
    assert late == 1
    doc = json.loads((tmp_path / "f.json").read_text())
    assert doc["version"] == 1 and doc["generatedAt"] == "2026-12-27T12:00:00Z"
    assert [g["group"] for g in doc["groups"]] == list(fraicheur.RULES)
    medias = next(g for g in doc["groups"] if g["group"] == "medias")
    assert set(medias) == {"group", "label", "lastUpdate", "ageDays", "rhythm", "source", "maxDays", "status"}
    assert medias["status"] == "en-retard" and medias["maxDays"] == 3
    assert "message" not in medias


def test_cli_fails_on_late_file_and_succeeds_when_fresh(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fraicheur, "FILE", tmp_path / "f.json")
    monkeypatch.setattr(fraicheur.dt, "datetime", type("D", (dt.datetime,), {"now": classmethod(lambda cls, tz=None: NOW)}))
    for late, code in (({}, 0), ({"communes": 90}, 1)):
        monkeypatch.setattr(fraicheur, "read", lambda base, client, late=late: docs(**late))
        monkeypatch.setenv("SILLAGE_DATA_URL", "http://127.0.0.1:9")
        assert cli.main(["fraicheur"]) == code
    out = capsys.readouterr().out
    assert "n'a pas été mis à jour depuis 90 jours" in out and "tous les groupes sont à jour" in out


def test_cli_unreadable_store_is_an_error(monkeypatch, capsys):
    monkeypatch.delenv("SILLAGE_DATA_URL", raising=False)
    assert cli.main(["fraicheur"]) == 1
    assert "SILLAGE_DATA_URL" in capsys.readouterr().err


def test_summary_is_one_plain_sentence():
    assert fraicheur.summary(fraicheur.judge(docs(), NOW)) == "Tout est à jour : les 14 groupes de données respectent leur délai."
    late = fraicheur.summary(fraicheur.judge(docs(medias=5, radar=30), NOW))
    assert late.startswith("2 groupes sur 14 en retard : ") and "5 jours sans mise à jour, maximum 3 jours" in late and late.endswith(".")
    many = fraicheur.summary(fraicheur.judge(docs(medias=5, radar=30, votes=9, economie=20, communes=99), NOW))
    assert "5 groupes sur 14" in many and "et 2 autres" in many
    d = docs()
    d["economie"] = None
    assert "fichier absent" in fraicheur.summary(fraicheur.judge(d, NOW))


def test_the_module_imports_without_the_rest_of_the_package():
    """The contracts service carries fraicheur.py, config.py and __init__.py only (service/Dockerfile)."""
    import subprocess
    import sys

    code = "import sillage.fraicheur, sys; assert 'sillage.publish' not in sys.modules"
    root = __import__("pathlib").Path(__file__).resolve().parents[1] / "src"
    assert subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(root)!r}); {code}"]).returncode == 0
