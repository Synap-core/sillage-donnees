"""`sillage mesures`: curated public measures and dated shocks around each French recession → out/pod/economie-mesures.json.

Input: curated/economie-mesures.yaml, written by hand from official pages that were opened and read (the file says which
figure each page carries). Output: the common record format of out/pod/*.json, read by a private tool that writes to a pod:

    {"methodVersion", "generatedAt", "sources", "records": [{externalId, profileSlug, title, properties, links, space, provenance}]}

Rules that keep it a record of facts, not of causes:

- a measure is its lever (the pod's `policy-measure` list), its values before and after, its dates, its legal reference
  and an official source. No left/right label, no causal verb: verify() scans the wording;
- a shock is an `economic-episode` of the pod, typed with the pod's own `episode-type` values. A shock that fits no value
  goes under `sans_type` in the YAML: no kind is invented;
- an unknown value stays empty. Every source has an https URL on an official host and the figure it was read to carry;
- the link measure → episode has no field in the pod: it is written in `provenance.episode`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

import yaml

from .config import OUT, ROOT
from .snapshot import now_iso

METHOD_VERSION = 1
SRC = ROOT / "curated" / "economie-mesures.yaml"
FILE = OUT / "pod" / "economie-mesures.json"

# Keys of the episodes derived in economie.py (the four recessions loaded in the pod).
EPISODES = {"FR:2008-Q2", "FR:2012-Q1", "FR:2019-Q4", "FR:2026-Q1"}
PER_EPISODE = (3, 6)  # measures per recession

# Allowed values and fields, as approved in the pod (kinds `policy-measure` and `economic-episode`, 23 Dec 2026).
LEVERS = {"taux d'impôt", "assiette fiscale", "dépense publique", "transfert social", "cotisations", "réglementation",
          "politique monétaire", "commerce", "autre"}
EPISODE_TYPES = {"récession", "stagnation", "crise financière", "choc d'inflation", "choc externe", "reprise", "expansion"}
FIELDS = {"policy-measure": {"lever", "instrument", "value-before", "value-after", "adopted-date", "effective-date",
                             "end-date", "estimated-impact", "government-position", "legal-ref"},
          "economic-episode": {"episode-type", "start-period", "end-period", "gdp-change", "dating-source"},
          "country": set()}
SCOPES = {"FR", "UE"}
OFFICIAL = {"ecb.europa.eu", "senat.fr", "assemblee-nationale.fr", "conseil-constitutionnel.fr", "insee.fr", "ccomptes.fr",
            "bofip.impots.gouv.fr", "legifrance.gouv.fr", "economie.gouv.fr", "budget.gouv.fr", "banque-france.fr",
            "consilium.europa.eu", "data.consilium.europa.eu", "commission.europa.eu", "eur-lex.europa.eu", "eurostat.eu",
            "ec.europa.eu", "vie-publique.fr"}
MEASURE_KEYS = {"id", "episode", "portee", "title", "lever", "instrument", "value_before", "value_after", "adopted",
                "effective", "end", "estimated_impact", "legal_ref", "sources", "notes"}
SHOCK_KEYS = {"id", "episode", "genre", "episode_type", "title", "period", "source_date", "sources", "notes"}
GENRES = {"financier", "sanitaire", "énergétique", "commercial"}

# Wording: what happened, never why. Checked on our own words, not on the quotations in `figure`.
BANNED = re.compile(r"provoqu|caus[ea]|entra[iî]n|engendr|d[ée]clench|a conduit|à cause|grâce|suite à|consécutiv"
                    r"|\b(?:gauche|droite|left|right)\b", re.I)

ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def country_id(code: str = "FR") -> str:
    return f"sillage-country:{code}"


def load(path: Path = SRC) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _d(v) -> str | None:
    return v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else v


def _src(sources: list[dict]) -> str:
    return " ; ".join(f"{s['publisher']}, {s['url']}" for s in sources)


# ─── Records ───────────────────────────────────────────────────────────────────

def measure_record(m: dict, pays: str) -> dict:
    props = {
        "lever": m["lever"], "instrument": m["instrument"],
        "value-before": m.get("value_before"), "value-after": m["value_after"],
        "adopted-date": _d(m.get("adopted")), "effective-date": _d(m.get("effective")), "end-date": _d(m.get("end")),
        "estimated-impact": m.get("estimated_impact"),
        "legal-ref": f"{m['legal_ref']} | sources : {_src(m['sources'])}",
    }
    return {
        "externalId": f"sillage-mesure:{pays}:{m['id']}", "profileSlug": "policy-measure", "title": m["title"],
        "properties": {k: v for k, v in props.items() if v is not None},
        "links": {"country": country_id(pays)}, "space": "economie",
        "provenance": {"source": "curated/economie-mesures.yaml", "episode": m["episode"], "scope": m["portee"],
                       "urls": [s["url"] for s in m["sources"]]},
    }


def shock_record(c: dict, pays: str) -> dict:
    first = c["sources"][0]
    props = {
        "episode-type": c["episode_type"], "start-period": c["period"],
        "dating-source": f"{first['publisher']}, {_d(c['source_date'])} : {first['url']}"
                         + "".join(f" ; {s['publisher']}, {s['url']}" for s in c["sources"][1:]),
    }
    return {
        "externalId": f"sillage-choc:{pays}:{c['id']}", "profileSlug": "economic-episode", "title": c["title"],
        "properties": props, "links": {"country": country_id(pays)}, "space": "economie",
        "provenance": {"source": "curated/economie-mesures.yaml", "episode": c["episode"], "genre": c["genre"],
                       "urls": [s["url"] for s in c["sources"]]},
    }


def records(doc: dict) -> list[dict]:
    pays = doc["pays"]
    out = [{"externalId": country_id(pays), "profileSlug": "country", "title": "France", "properties": {}, "links": {},
            "space": "economie", "provenance": {"source": "pays", "episode": None}}]
    out += [measure_record(m, pays) for m in doc["mesures"]]
    out += [shock_record(c, pays) for c in doc["chocs"] if c["episode_type"] in EPISODE_TYPES]
    return sorted(out, key=lambda r: r["externalId"])


# ─── Gate ──────────────────────────────────────────────────────────────────────

def _bad_sources(items: list[dict]) -> list[str]:
    bad = []
    for it in items:
        srcs = it.get("sources") or []
        if not srcs:
            bad.append(f"{it['id']}: aucune source")
        for s in srcs:
            host = (urlparse(s.get("url", "")).hostname or "").removeprefix("www.")
            if not s.get("url", "").startswith("https://"):
                bad.append(f"{it['id']}: url non https {s.get('url')}")
            elif not any(host == h or host.endswith("." + h) for h in OFFICIAL):
                bad.append(f"{it['id']}: hôte non officiel {host}")
            if not s.get("publisher") or not s.get("figure"):
                bad.append(f"{it['id']}: éditeur ou chiffre relu manquant")
    return bad


def _words(it: dict) -> str:
    keys = ("title", "instrument", "value_before", "value_after", "legal_ref", "notes", "genre")
    return " ".join(str(it[k]) for k in keys if it.get(k))


def verify(doc: dict, recs: list[dict] | None = None) -> list[tuple[str, bool, str]]:
    """(name, ok, detail): a run that fails one of these writes nothing."""
    ms, cs = doc.get("mesures", []), doc.get("chocs", [])
    recs = recs if recs is not None else records(doc)
    out: list[tuple[str, bool, str]] = []

    def check(name: str, bad: list, ok_detail: str) -> None:
        out.append((f"mesures:{name}", not bad, ok_detail if not bad else f"{bad[:3]}"))

    ctrl = _d(doc.get("controle"))
    check("controle", [] if ctrl and ISO.fullmatch(ctrl) else [ctrl], f"sources relues le {ctrl}")
    check("pays", [] if doc.get("pays") == "FR" else [doc.get("pays")], "France")
    unknown = [(x.get("id"), k) for x in [*ms] for k in x if k not in MEASURE_KEYS] + \
              [(x.get("id"), k) for x in [*cs] for k in x if k not in SHOCK_KEYS]
    check("cles", unknown, "uniquement les clés prévues")
    for what, items in (("mesure", ms), ("choc", cs)):
        ids = [x["id"] for x in items]
        dup = [i for i, n in Counter(ids).items() if n > 1]
        check(f"{what}:id-unique", dup, f"{len(ids)} {what}s")
    check("episode", [x["id"] for x in [*ms, *cs] if x["episode"] not in EPISODES], "chaque ligne dit sa récession")
    per = Counter(m["episode"] for m in ms)
    lo, hi = PER_EPISODE
    check("effectif", [(e, per[e]) for e in sorted(EPISODES) if not lo <= per[e] <= hi],
          "mesures par récession : " + ", ".join(f"{e} {per[e]}" for e in sorted(EPISODES)))
    shocks = Counter(c["episode"] for c in cs)
    check("chocs", [e for e in sorted(EPISODES) if not shocks[e]], "au moins un choc daté par récession")
    check("levier", [m["id"] for m in ms if m.get("lever") not in LEVERS], "levier dans la liste du pod")
    check("portee", [m["id"] for m in ms if m.get("portee") not in SCOPES], "portée FR ou UE")
    check("valeur-apres", [m["id"] for m in ms if not m.get("value_after")], "chaque mesure dit sa valeur après")
    check("legal", [m["id"] for m in ms if not m.get("legal_ref")], "chaque mesure dit sa référence légale")
    dates = [(x["id"], k) for x in ms for k in ("adopted", "effective", "end")
             if x.get(k) is not None and not ISO.fullmatch(str(_d(x[k])))]
    dates += [(c["id"], "source_date") for c in cs if not ISO.fullmatch(str(_d(c.get("source_date"))))]
    check("dates", dates, "dates ISO")
    # An effective date may precede the adoption (activité partielle: requests from 1 March, decree of 25 March).
    order = [m["id"] for m in ms if m.get("end") and m.get("effective") and _d(m["end"]) < _d(m["effective"])]
    check("ordre-des-dates", order, "fin après entrée en vigueur")
    check("periode-choc", [c["id"] for c in cs if not re.fullmatch(r"\d{4}-Q[1-4]", str(c.get("period")))], "périodes 2008-Q3")
    check("type-choc", [c["id"] for c in cs if c.get("episode_type") not in EPISODE_TYPES
                        and c["id"] not in {s.get("id") for s in doc.get("sans_type", [])}],
          "chaque choc a un type du pod ou va sous sans_type")
    check("genre-choc", [c["id"] for c in cs if c.get("genre") not in GENRES], "financier, sanitaire, énergétique ou commercial")
    check("sources", _bad_sources([*ms, *cs]), "https, hôte officiel, chiffre relu pour chaque source")
    check("neutralite", [(x["id"], m.group(0)) for x in [*ms, *cs] if (m := BANNED.search(_words(x)))],
          "aucun verbe de causalité, aucune étiquette gauche/droite")
    ids = [r["externalId"] for r in recs]
    check("externalId-unique", [i for i, n in Counter(ids).items() if n > 1], f"{len(ids)} enregistrements")
    titles = [r["title"] for r in recs]
    check("titre-unique", [t for t, n in Counter(titles).items() if n > 1], "titres uniques")
    known = set(ids)
    check("liens", [(r["externalId"], t) for r in recs for t in r["links"].values() if t not in known], "toutes les cibles existent")
    check("champs", [(r["externalId"], k) for r in recs for k in r["properties"] if k not in FIELDS[r["profileSlug"]]],
          "uniquement les champs du pod")
    check("espace", [r["externalId"] for r in recs if r["space"] != "economie"], "espace economie")
    return out


def run(src: Path = SRC, dest: Path = FILE) -> list[tuple[str, bool, str]]:
    """Validate the curated file and write `dest`, only if every check passes."""
    doc = load(src)
    recs = records(doc)
    results = verify(doc, recs)
    if all(ok for _, ok, _ in results):
        env = {"methodVersion": METHOD_VERSION, "generatedAt": now_iso(),
               "sources": {"curated/economie-mesures.yaml": {"controle": _d(doc["controle"])}}, "records": recs}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(env, ensure_ascii=False, indent=1))
    return results
