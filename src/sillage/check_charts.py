"""`sillage check` for the chart catalogue (out/aggregates/charts/, contract/charts.ts).

The catalogue and its files agree; every chart is valid, cites a source, says what it does not show and reads
neutrally (the wording rule); ceilings carry their caveat; amounts of different aid natures are never plotted
together; and, given the warehouse, a fresh build gives the same bytes (deterministic, up to date).
tests/test_charts.py runs `chart_problems` on fixtures.
"""

from __future__ import annotations

import json

from . import models_charts as mc
from .aggregates import charts as agg
from .check import FORBIDDEN_WORDS, Result
from .config import AGGREGATES
from .refs import DEPARTEMENTS

FOLDER = AGGREGATES / "charts"
NOT_SAID = "Ce que ce graphique ne dit pas"


def sillage_texts(chart: mc.Chart) -> list[str]:
    """Text Sillage writes for a chart (not source content: buyer names, contract objects in the rows)."""
    p = chart.props
    texts = [chart.title, chart.reading, chart.coverage, chart.nLabel, chart.period.label, *chart.limits]
    texts += [c.label for c in chart.table.columns]
    texts += [x for x in (p.valueLabel, p.xLabel, p.groupLabel) if x]
    texts += [b.label for b in p.bands or []] + [m.label for m in p.markers or []] + [s.label for s in p.series or []]
    return texts


def _labels(chart: mc.Chart) -> list[str]:
    """What tells the drawn items apart (category, x, bin, leaf in its group, département code)."""
    d = chart.data
    if chart.cellKey in ("chart-bar", "chart-pie", "sillage-histogram"):
        return [x.label for x in d]
    if chart.cellKey in ("chart-line", "chart-area", "chart-composed"):
        return [x.x for x in d]
    if chart.cellKey == "sillage-treemap":
        return [f"{x.group}/{x.label}" for x in d]
    if chart.cellKey == "sillage-map-departements":
        return [x.code for x in d]
    return []


def chart_problems(chart: mc.Chart, ids: set[str]) -> list[str]:
    """Everything wrong with one chart (empty = fine). Its data already has its cellKey's shape (models_charts)."""
    out = []
    p, t = chart.props, chart.table
    keys = [c.key for c in t.columns]
    if not chart.title.endswith(" ?"):
        out.append("titre qui n'est pas une question")
    if not chart.reading.strip() or not chart.coverage.strip():
        out.append("lecture ou couverture vide")
    if not chart.sources or not chart.limits:
        out.append("sans source ou sans limite")
    if not any(lim.startswith(NOT_SAID) for lim in chart.limits):
        out.append(f"aucune limite « {NOT_SAID} »")
    if hits := [x for x in sillage_texts(chart) if FORBIDDEN_WORDS.search(x)]:
        out.append(f"mots interdits : {hits[:2]}")
    if chart.capturedAt != max(s.date for s in chart.sources):
        out.append("capturedAt n'est pas la date la plus récente des sources")
    if len(set(keys)) != len(keys):
        out.append("colonnes du tableau en double")
    if bad := [i for i, r in enumerate(t.rows) if set(r) != set(keys)]:
        out.append(f"lignes dont les clés diffèrent des colonnes : {bad[:3]}")
    if not t.rows or (isinstance(chart.data, list) and not chart.data):
        out.append("aucune ligne")
    labels = _labels(chart)
    if len(set(labels)) != len(labels):
        out.append("catégories en double")
    if chart.cellKey == "sillage-histogram":
        series = [x.key for x in p.series or []]
        if not series or any(set(b.values) != set(series) for b in chart.data):
            out.append("histogramme : valeurs et séries différentes")
        if bad := [m.bin for m in p.markers or [] if m.bin not in labels]:
            out.append(f"repères hors des classes : {bad}")
    if chart.cellKey == "sillage-table" and [c.key for c in p.columns or []] != keys:
        out.append("tableau : props.columns diffère de table.columns")
    if p.bands and chart.cellKey != "chart-bar":
        out.append("bandes de référence hors d'un graphique en barres")
    if p.apart and (bad := [a for a in p.apart if a not in labels]):
        out.append(f"parts à garder inconnues : {bad}")
    if chart.cellKey == "sillage-map-departements" and (bad := [c for c in labels if c not in DEPARTEMENTS]):
        out.append(f"codes de département inconnus : {bad[:3]}")
    if bad := [r for r in chart.related if r not in ids or r == chart.id]:
        out.append(f"graphiques liés inconnus : {bad}")
    if "accords-cadres" in chart.tags and agg.CEILING_CAVEAT not in chart.limits:
        out.append("plafonds sans l'avertissement « un plafond n'est pas de l'argent dépensé »")
    if "aides" in chart.tags and chart.unit == "eur":
        natures = {r.get("nature") for r in t.rows}
        if len(natures) != 1 or None in natures:
            out.append(f"montants de natures d'aide différentes tracés ensemble : {sorted(map(str, natures))}")
    return out


def check_charts(con=None, mans: dict | None = None) -> list[Result]:
    out: list[Result] = []
    p = FOLDER / "index.json"
    if not p.exists():
        return [Result("charts:index", False, "out/aggregates/charts/index.json absent : `sillage build`")]
    try:
        index = mc.ChartIndex.model_validate_json(p.read_text())
    except Exception as exc:  # noqa: BLE001
        return [Result("charts:index", False, str(exc)[:300])]
    ids = [c.id for c in index.charts]
    files = {f.stem for f in FOLDER.glob("*.json") if f.stem != "index"}
    out.append(Result("charts:index", index.version == mc.CHARTS_VERSION and len(set(ids)) == len(ids),
                      f"v{index.version} (attendu v{mc.CHARTS_VERSION}), {len(ids)} graphiques, identifiants uniques"
                      if len(set(ids)) == len(ids) else "identifiants en double"))
    out.append(Result("charts:fichiers", set(ids) == files,
                      f"{len(files)} fichiers = catalogue" if set(ids) == files else
                      f"sans fichier : {sorted(set(ids) - files)}, hors catalogue : {sorted(files - set(ids))}"))
    loaded, problems = {}, []
    for entry in index.charts:
        try:
            chart = mc.Chart.model_validate_json((FOLDER / f"{entry.id}.json").read_text())
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{entry.id}: {str(exc)[:120]}")
            continue
        loaded[entry.id] = chart
        same = all(getattr(entry, k) == getattr(chart, k) for k in mc.ChartIndexEntry.model_fields)
        problems += [f"{entry.id}: {p}" for p in chart_problems(chart, set(ids))]
        if not same:
            problems.append(f"{entry.id}: la fiche du catalogue diffère du fichier")
    out.append(Result("charts:contenu", not problems,
                      f"{len(loaded)} graphiques : question, lecture, sources, limites, vocabulaire, encodage"
                      if not problems else f"{len(problems)} problèmes : {problems[:4]}"))
    themes = {t.id for t in index.themes}
    out.append(Result("charts:themes", themes == {t for c in index.charts for t in c.tags},
                      f"{len(themes)} thèmes, chacun utilisé"))
    if con is not None and mans is not None:
        from .aggregates import public_spending

        spending = public_spending.build(con, mans["eurostat-cofog"][1])
        fresh = agg.build(con, mans, spending)
        same = [c.id for c in fresh] == ids and all(
            agg.dump(c) == (FOLDER / f"{c.id}.json").read_text() for c in fresh) and \
            agg.dump(agg.index_of(fresh)) == p.read_text()
        out.append(Result("charts:reconstruction", same,
                          "identique à une reconstruction depuis l'entrepôt (déterministe, à jour)" if same else
                          "diffère d'une reconstruction depuis l'entrepôt : reconstruire (`sillage aggregates`)"))
    return out


def summary() -> str:
    """One line per chart (id, type, n), for the gate log."""
    index = json.loads((FOLDER / "index.json").read_text())
    return "\n".join(f"{c['id']:34} {c['cellKey']:26} n={c['n']}" for c in index["charts"])
