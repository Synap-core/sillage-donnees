"""`sillage medias-reperes`: outlet ownership + published fact-checks → out/pod/medias-reperes.json.

One generic format for the shared pod sync: {methodVersion, generatedAt, sources, records[]}. Each source is fetched on
its own (a dead one is reported and the rest go on, using its last snapshot when there is one); then everything is
derived from the latest snapshots and checked. A run that fails a check writes nothing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from ..config import OUT
from ..manifest import load_sources
from ..snapshot import latest, now_iso
from . import ownership as own
from . import verifs

METHOD_VERSION = 1
FILE = OUT / "pod" / "medias-reperes.json"
PERSONS_FILE = OUT / "pod" / "medias-personnes-a-decider.json"
KIND = "medias-reperes"
MEDIA_TYPES = {"pqn", "pqr", "magazine", "pure-player", "agence", "tv", "radio", "fact-checker", "site-non-presse"}
Result = tuple[str, bool, str]


def source_ids() -> dict[str, list[str]]:
    ids = [k for k, v in load_sources().items() if v.fetch["kind"] == KIND]
    return {"ownership": [i for i in ids if i in (own.MDIPLO, own.CPPAP)],
            "feeds": [i for i in ids if i not in (own.MDIPLO, own.CPPAP)]}


def collect(get: Callable[[str], bytes] = own.Get) -> list[Result]:
    """Fetch every source independently; a failure is a result, never an exception."""
    src, out = load_sources(), []
    for sid in [*source_ids()["ownership"], *source_ids()["feeds"]]:
        f = src[sid].fetch
        try:
            if sid == own.MDIPLO:
                m = own.fetch_mdiplo(get=get, base=f["base"])
            elif sid == own.CPPAP:
                m = own.fetch_cppap(f["url"], get=get)
            else:
                m = verifs.fetch_feed(sid, f["url"], get=get)
            out.append((f"collect:{sid}", True, f"{m.rows} lignes, sha256 {m.sha256[:12]}"))
        except Exception as exc:  # noqa: BLE001 - one dead source must not stop the others
            snap = "dernier instantané conservé" if latest(sid) else "aucun instantané"
            out.append((f"collect:{sid}", False, f"{type(exc).__name__}: {str(exc)[:120]} ({snap})"))
    return out


def derive() -> tuple[dict, list[Result], list[dict]]:
    """(document, schema results, persons) from the latest snapshots. A source without snapshot is skipped."""
    src, results, recs, used = load_sources(), [], [], {}

    def snap(sid: str):
        found = latest(sid)
        if found is None:
            results.append((f"source:{sid}", True, "aucun instantané : source absente de cette sortie"))
        return found

    people: list[dict] = []
    m_found, c_found = snap(own.MDIPLO), snap(own.CPPAP)
    if m_found:
        try:
            raw = src[own.MDIPLO].raw
            tables = own.load_tables(json.loads(m_found[0].read_text()), raw["expected_tables"])
            cppap = None
            if c_found:
                cppap = own.cppap_rows(c_found[0].read_bytes(), src[own.CPPAP].expected_columns)
                used[own.CPPAP] = c_found[1]
            recs += own.records(tables, cppap)
            people = own.persons(tables)
            used[own.MDIPLO] = m_found[1]
            results.append(("schema:ownership", True, "colonnes attendues présentes"))
        except (ValueError, KeyError) as exc:
            results.append(("schema:ownership", False, str(exc)))
    for sid in source_ids()["feeds"]:
        if found := snap(sid):
            try:
                items = json.loads(found[0].read_text())
                if not items or any(set(i) != {"title", "url", "date"} for i in items):
                    raise ValueError("instantané sans titre/url/date")
                seen = {r["externalId"] for r in recs}  # the same URL in two feeds is one fact-check (first desk wins)
                recs += [r for r in verifs.records(items, src[sid].raw["reviewer"]) if r["externalId"] not in seen]
                used[sid] = found[1]
            except (ValueError, KeyError) as exc:
                results.append((f"schema:{sid}", False, str(exc)))
    recs.sort(key=lambda r: r["externalId"])
    doc = {"methodVersion": METHOD_VERSION, "generatedAt": now_iso(),
           "sources": {sid: {"sha256": m.sha256, "lastUpdated": m.lastUpdated, "fetchedAt": m.fetchedAt}
                       for sid, m in sorted(used.items())},
           "records": recs}
    return doc, results, people


def verify(doc: dict, people: list[dict]) -> list[Result]:
    recs = doc["records"]
    ids = [r["externalId"] for r in recs]
    by_id = {r["externalId"]: r for r in recs}
    rec = load_sources()[own.MDIPLO].reconciliation
    out: list[Result] = []
    media = [r for r in recs if r["profileSlug"] == "media-outlet"]
    out.append(("medias:ids-uniques", len(ids) == len(set(ids)), f"{len(ids)} enregistrements"))
    out.append(("medias:ids-formes", all(re.fullmatch(r"(sillage-media|sillage-owner|sillage-factcheck):[a-z0-9-]+|insee-siren:\d{9}", i)
                                        for i in ids), "sillage-media:<slug>, sillage-factcheck:<hash>, insee-siren:<siren>"))
    if own.MDIPLO in doc["sources"]:
        out.append(("medias:nombre", rec["min_media"] <= len(media) <= rec["max_media"],
                    f"{len(media)} médias (attendu {rec['min_media']}-{rec['max_media']})"))
    out.append(("medias:types", all(r["properties"]["mediatype"] in MEDIA_TYPES for r in media), "mediatype dans la liste du pod"))
    dangling = [(r["externalId"], t) for r in recs for v in r["links"].values()
                for t in (v if isinstance(v, list) else [v]) if t not in by_id]
    out.append(("medias:liens-resolus", not dangling, f"{len(dangling)} lien(s) sans cible {dangling[:3]}"))
    names = {p["person"] for p in people}
    out.append(("medias:aucune-personne", not any(r["title"] in names for r in recs if r["profileSlug"] == "company"),
                "aucun propriétaire personne physique dans le fichier"))
    checks = [r for r in recs if r["profileSlug"] == "fact-check"]
    out.append(("verifs:metadonnees-seules", all(set(r["properties"]) == {"reviewer", "url", "reviewdate"} for r in checks),
                "reviewer, url, reviewdate (jamais de verdict ni de texte)"))
    out.append(("verifs:dates-urls", all(re.fullmatch(r"\d{4}-\d\d-\d\d", r["properties"]["reviewdate"])
                                         and r["properties"]["url"].startswith("https://") for r in checks), f"{len(checks)} vérifications"))
    return out


def run(dest: Path = FILE, persons_dest: Path = PERSONS_FILE, offline: bool = False,
        get: Callable[[str], bytes] = own.Get) -> list[Result]:
    results = [] if offline else collect(get)
    doc, schema, people = derive()
    results += schema
    results += verify(doc, people)
    checks = [r for r in results if not r[0].startswith("collect:")]  # a dead source is reported, not fatal
    if all(ok for _, ok, _ in checks) and doc["records"]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
        persons_dest.write_text(json.dumps({"note": "Personnes physiques publiées comme propriétaires : décision humaine requise, "
                                            "non écrites dans le pod.", "rows": people}, ensure_ascii=False, indent=1))
    else:
        results.append(("write", False, "rien n'a été écrit"))
    return results
