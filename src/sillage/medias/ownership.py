"""Who owns each outlet: « Médias français, qui possède quoi » (Le Monde diplomatique / Acrimed, ODC-By 1.0) and the
CPPAP list of recognised press titles (ministère de la Culture, Licence Ouverte), as records for the pod.

Pure functions over bytes/rows; fetching is in `fetch_*` and goes through an injectable `get`.

- one `media-outlet` record per outlet still published (`Disparu` empty), id `sillage-media:<slug>`;
- its direct owners that are organisations become `company` records, `sillage-owner:<slug>` (the source gives no SIREN);
- the CPPAP identity (number, IPG, publisher's SIREN) is attached only when exactly ONE registered title has the same
  normalised name; the publisher is then `insee-siren:<siren>` from the SIRET the Ministry publishes;
- natural persons (families included) are never records: `persons()` lists them for a human decision.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import unicodedata
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx

from ..snapshot import Manifest, client, now_iso, sha256_file, snapshot_dir

MDIPLO, CPPAP = "mdiplo-medias-francais", "cppap-presse"
FILES = ["medias.tsv", "organisations.tsv", "organisation-media.tsv", "personnes.tsv", "personne-media.tsv",
         "personne-organisation.tsv", "organisation-organisation.tsv"]
RAW_BASE = "https://raw.githubusercontent.com/mdiplo/Medias_francais/master/"
IPG_CATEGORY = "Information générale et politique"


def slug(text: str) -> str:
    s = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def norm(text: str) -> str:
    return slug(text).replace("-", "")


def Get(url: str) -> bytes:  # noqa: N802 - the default transport
    # a busy server (503) or a cut connection is asked again; a real refusal (4xx) is not
    for wait in (5, 20, 60, None):
        try:
            with client() as c:
                return c.get(url).raise_for_status().content
        except httpx.HTTPError as exc:
            refused = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500 and exc.response.status_code != 429
            if wait is None or refused:
                raise
            time.sleep(wait)
    raise AssertionError("unreachable")


# ─── Snapshots ─────────────────────────────────────────────────────────────────

def fetch_mdiplo(files: list[str] | None = None, get: Callable[[str], bytes] = Get, base: str = RAW_BASE) -> Manifest:
    """The seven tables of the repository, bundled in one JSON file (small: ~60 kB)."""
    bundle = {name: get(base + name).decode("utf-8") for name in files or FILES}
    folder = snapshot_dir(MDIPLO)
    dest = folder / "bundle.json"
    dest.write_text(json.dumps({"files": bundle}, ensure_ascii=False, sort_keys=True, indent=1))
    m = Manifest(source=MDIPLO, url=base, file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
                 bytes=dest.stat().st_size, rows=sum(t.count("\n") for t in bundle.values()), lastUpdated=None,
                 extra={"files": sorted(bundle)})
    m.write(folder)
    return m


def fetch_cppap(url: str, get: Callable[[str], bytes] = Get) -> Manifest:
    data = get(url)
    folder = snapshot_dir(CPPAP)
    dest = folder / "liste-des-publications-de-presse-inscrites.csv"
    dest.write_bytes(data)
    m = Manifest(source=CPPAP, url=url, file=dest.name, fetchedAt=now_iso(), sha256=sha256_file(dest),
                 bytes=len(data), rows=data.count(b"\n") - 1)
    m.write(folder)
    return m


# ─── Parsing ───────────────────────────────────────────────────────────────────

def tsv(text: str, expected: list[str], name: str) -> list[dict]:
    """Rows of a table, or ValueError when an expected column is missing (a column change must be seen)."""
    rows = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t")
    missing = [c for c in expected if c not in (rows.fieldnames or [])]
    if missing:
        raise ValueError(f"{name}: colonnes manquantes {missing}")
    return [r for r in rows if any((v or "").strip() for v in r.values())]


def cppap_rows(data: bytes, expected: list[str]) -> list[dict]:
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=";")
    missing = [c for c in expected if c not in (rows.fieldnames or [])]
    if missing:
        raise ValueError(f"cppap: colonnes manquantes {missing}")
    return list(rows)


def load_tables(bundle: dict, expected: dict[str, list[str]]) -> dict[str, list[dict]]:
    return {name: tsv(bundle["files"][name], cols, name) for name, cols in expected.items()}


# ─── Derivation ────────────────────────────────────────────────────────────────

def mediatype(row: dict) -> str | None:
    kind, scale = row["Type"].strip(), row["Echelle"].strip()
    if kind == "Télévision":
        return "tv"
    if kind == "Radio":
        return "radio"
    if kind == "Site":
        return "pure-player"
    if kind.startswith("Presse"):
        return "pqn" if scale == "National" and row["Periodicite"].strip() == "Quotidien" else (
            "pqr" if scale == "Régional" else "magazine")
    return None


def cppap_index(rows: list[dict]) -> dict[str, list[dict]]:
    idx: dict[str, list[dict]] = {}
    for r in rows:
        if r["statut_inscription"] == "Inscrit":
            idx.setdefault(norm(r["nom_du_titre_de_presse"]), []).append(r)
    return idx


def _siren(siret: str) -> str | None:
    s = re.sub(r"\s", "", siret or "")
    return s[:9] if re.fullmatch(r"\d{14}", s) else None


def person_names(tables: dict[str, list[dict]]) -> set[str]:
    return {r["Nom"] for r in tables["personnes.tsv"]}


def records(tables: dict[str, list[dict]], cppap: list[dict] | None) -> list[dict]:
    index = cppap_index(cppap or [])
    persons = person_names(tables)
    owners_of: dict[str, list[str]] = {}
    for r in tables["organisation-media.tsv"]:
        if r["origine"] not in persons:
            owners_of.setdefault(r["cible"], []).append(r["origine"])
    out: dict[str, dict] = {}

    def add(rec: dict) -> None:
        out.setdefault(rec["externalId"], rec)

    for row in tables["medias.tsv"]:
        name = row["Nom"].strip()
        if not name or row["Disparu"].strip() or (kind := mediatype(row)) is None:
            continue
        props: dict = {"mediatype": kind}
        links: dict = {}
        hits = index.get(norm(name), []) if kind not in ("tv", "radio") else []
        if len(hits) == 1:
            h = hits[0]
            props["cppap"] = h["numero_cppap"]
            props["ipg"] = "IPG" in h["qualification"].split("/") or h["categorie_publication"] == IPG_CATEGORY
            if h["url_spel"] and (host := urlsplit(h["url_spel"]).hostname):
                props["domain"] = host.removeprefix("www.")
            if siren := _siren(h["siret"]):
                links["publisher"] = f"insee-siren:{siren}"
                add({"externalId": links["publisher"], "profileSlug": "company", "title": h["editeur"].strip(),
                     "properties": {}, "links": {}, "space": "medias"})
        owners = sorted(dict.fromkeys(owners_of.get(name, [])))
        for o in owners:
            add({"externalId": f"sillage-owner:{slug(o)}", "profileSlug": "company", "title": o,
                 "properties": {}, "links": {}, "space": "medias"})
        if owners:
            links["owners"] = [f"sillage-owner:{slug(o)}" for o in owners]
        add({"externalId": f"sillage-media:{slug(name)}", "profileSlug": "media-outlet", "title": name,
             "properties": props, "links": links, "space": "medias"})
    return list(out.values())


def persons(tables: dict[str, list[dict]]) -> list[dict]:
    """Natural persons (and families) the source publishes as owners: for a human decision, never written to the pod."""
    names = person_names(tables)
    rows = []
    for table in ("personne-media.tsv", "personne-organisation.tsv"):
        for r in tables[table]:
            rows.append({"person": r["origine"], "relation": r["qualificatif"], "share": r["valeur"],
                         "target": r["cible"], "targetKind": "media" if table == "personne-media.tsv" else "organisation"})
    unknown = sorted({r["person"] for r in rows} - names)
    if unknown:
        raise ValueError(f"personnes absentes de personnes.tsv : {unknown}")
    return sorted(rows, key=lambda r: (r["person"], r["target"]))
