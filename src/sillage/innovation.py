"""`sillage innovation`: measures of progress, year by year → out/pages/innovation-mesures.json (contract/innovation-mesures.ts).

For each domain of the Innovation tree, one to three measures answer three questions: is it moving, how fast, and where
is France. Each is a yearly series, its latest value, a speed over the last five years (computed here, never judged) and,
when the source has one, a reference series (the European Union). Texts that explain a measure ("what it means", "the
limit") are written once, here, by hand.

Sources (each a file or an API that stays put, a licence that allows reuse): Eurostat (JSON-stat API), Our World in Data
(CSV of the chart), ClinicalTrials.gov (API v2), OpenAlex (API), CORDIS (the two CSV archives). `fetch` asks them,
snapshots every answer under data/raw/innovation/<day>/ and `derive` builds the page from those snapshots only; with
`--offline` the newest snapshot is read and nothing is downloaded. No AI anywhere: a measure is a download and a sum.

The page is written only if every check passes (`verify`): the contract, eight domains, plausible ranges, no year
skipped, a latest year recent enough, no jump that looks like a broken read. A source that fails stops the run: a page
that quietly loses a measure is never written.
"""

from __future__ import annotations

import csv
import datetime as dt
import email.utils
import hashlib
import io
import json
import math
import re
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from . import models_innovation as m
from .check import FORBIDDEN_WORDS
from .collectors.eurostat import API as EUROSTAT_API
from .collectors.eurostat import jsonstat_rows
from .config import OUT, RAW
from .manifest import load_sources
from .snapshot import download, now_iso

FILE = OUT / "pages" / "innovation-mesures.json"
SNAP = RAW / "innovation"
MAX_BYTES = 1_500_000
MIN_POINTS = 4  # a measure with fewer yearly points shows no progress
FIVE = 5  # the speed is read over the last five years
AGENT = "sillage-collector"
Result = tuple[str, bool, str]

# The eight domains of the Innovation tree (site data/innovation.json), in its order.
DOMAINS = [
    ("alimentation-et-agriculture", "Alimentation et agriculture"),
    ("calcul-et-intelligence-artificielle", "Calcul et intelligence artificielle"),
    ("eau-climat-et-ressources", "Eau, climat et ressources"),
    ("habitat-et-construction", "Habitat et construction"),
    ("materiaux-et-chimie", "Matériaux et chimie"),
    ("mobilite-et-espace", "Mobilité et espace"),
    ("sante-et-vivant", "Santé et vivant"),
    ("energie", "Énergie"),
]
OVERALL = ("ensemble", "La recherche en France, tous domaines")
NO_MEASURE = "Nous n'avons pas encore trouvé de mesure sûre."
FLAGS = set("bcdefinprsuz")  # Eurostat's: a letter is kept as published

# ─── What is asked ─────────────────────────────────────────────────────────────

ES = "eurostat"
OWID = "https://ourworldindata.org/grapher/{}"
CORDIS = {"he": "https://cordis.europa.eu/data/cordis-HORIZONprojects-csv.zip",
          "h2020": "https://cordis.europa.eu/data/cordis-h2020projects-csv.zip"}
CTGOV = "https://clinicaltrials.gov/api/v2"
OPENALEX = "https://api.openalex.org/works"
EU = "EU27_2020"
GEO = ["FR", EU]
# raw key → Eurostat dataset and filters (a list repeats the parameter)
ESTAT = {
    "es-peh": ("nrg_bal_peh", {"geo": GEO, "unit": "GWH", "nrg_bal": "GEP", "siec": ["TOTAL", "N900H", "RA000", "RA130"]}),
    "es-chaleur": ("nrg_ind_ren", {"geo": GEO, "nrg_bal": "REN_HEAT_CL"}),
    "es-voitures": ("road_eqr_carpda", {"geo": GEO, "mot_nrg": ["TOTAL", "ELC"]}),
    "es-ia": ("isoc_eb_ai", {"geo": GEO, "size_emp": "GE10", "indic_is": "E_AI_TANY", "unit": "PC_ENT"}),
    "es-brevets": ("sdg_09_40", {"geo": GEO, "coop_ptn": "APPL", "unit": "P_MHAB"}),
    "es-bio": ("org_cropar", {"geo": GEO, "crops": "UAAXK0000", "unit": "PC_UAA", "agprdmet": "TOTAL"}),
    "es-ges": ("sdg_13_10", {"geo": "FR", "unit": "T_HAB", "src_crf": "TOTXMEMO"}),
    "es-cancer": ("hlth_cd_asdr2", {"geo": GEO, "sex": "T", "age": "TOTAL", "icd10": "C"}),
    "es-rd": ("rd_e_gerdtot", {"geo": GEO, "unit": "PC_GDP", "sectperf": "TOTAL"}),
    "es-circulaire": ("cei_srm030", {"geo": GEO}),
    "es-recyclage": ("cei_wm011", {"geo": GEO}),
}
OWID_SLUGS = {"owid-solaire": "solar-pv-prices", "owid-batterie": "price-of-lithium-ion-battery-cells",
              "owid-genome": "cost-of-sequencing-a-full-human-genome"}
COMPOSITE = ("ctgov", "openalex", "cordis")  # asked by several calls, kept as one small JSON of counts and sums
FIRST_TRIALS_YEAR = 2012
FIRST_PAPERS_YEAR = 2010
FIRST_CORDIS_YEAR = 2014


@dataclass(frozen=True)
class Fetched:
    body: bytes
    url: str
    date: str | None  # the source's own day, when it says one


Raw = dict[str, Fetched]


def _get(c: httpx.Client, url: str, params=None, tries: int = 4) -> httpx.Response:
    for n in range(tries):
        try:
            r = c.get(url, params=params)
            r.raise_for_status()
            return r
        except httpx.HTTPError:
            if n == tries - 1:
                raise
            time.sleep(5 * 2**n)
    raise AssertionError("unreachable")


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(120.0, connect=30.0), headers={"User-Agent": AGENT}, follow_redirects=True)


def fetch_eurostat(c: httpx.Client, dataset: str, params: dict) -> Fetched:
    r = _get(c, EUROSTAT_API.format(dataset=dataset), {"format": "JSON", "lang": "EN", **params})
    doc = r.json()
    if "error" in doc or not doc.get("value"):
        raise RuntimeError(f"Eurostat {dataset} : réponse sans donnée {str(doc.get('error'))[:200]}")
    return Fetched(r.content, str(r.url), (doc.get("updated") or "")[:10] or None)


def fetch_owid(c: httpx.Client, slug: str) -> Fetched:
    url = OWID.format(slug)
    body = _get(c, f"{url}.csv", {"v": "1", "csvType": "full", "useColumnShortNames": "true"}).content
    meta = _get(c, f"{url}.metadata.json").json()
    days = sorted(col["lastUpdated"] for col in meta["columns"].values() if col.get("lastUpdated"))
    return Fetched(body, f"{url}", days[-1][:10] if days else None)


def fetch_ctgov(c: httpx.Client, today: dt.date) -> Fetched:
    """Interventional trials that start each year: in the world, and with a site in France (counts only)."""
    out: dict[str, dict[str, int]] = {}
    for year in range(FIRST_TRIALS_YEAR, today.year):
        when = f"AREA[StartDate]RANGE[{year}-01-01,{year}-12-31] AND AREA[StudyType]INTERVENTIONAL"
        counts = {}
        for key, locn in (("monde", None), ("france", "SEARCH[Location](AREA[LocationCountry]France)")):
            p = {"filter.advanced": when, "countTotal": "true", "pageSize": "1", "fields": "NCTId"}
            if locn:
                p["query.locn"] = locn
            counts[key] = int(_get(c, f"{CTGOV}/studies", p).json()["totalCount"])
        out[str(year)] = counts
    stamp = _get(c, f"{CTGOV}/version").json()["dataTimestamp"][:10]
    return Fetched(json.dumps(out).encode(), f"{CTGOV}/studies", stamp)


def fetch_openalex(c: httpx.Client, today: dt.date) -> Fetched:
    """Works of the field Artificial intelligence by year of publication: in the world, and with an author in France."""
    base = f"primary_topic.subfield.id:1702,publication_year:{FIRST_PAPERS_YEAR}-{today.year - 1}"
    out = {}
    for key, extra in (("monde", ""), ("france", ",authorships.countries:FR")):
        groups = _get(c, OPENALEX, {"filter": base + extra, "group_by": "publication_year"}).json()["group_by"]
        out[key] = {g["key"]: g["count"] for g in groups}
    return Fetched(json.dumps(out).encode(), OPENALEX, today.isoformat())


def cordis_totals(zip_path: Path) -> dict[str, dict[str, float]]:
    """From one CORDIS archive: by year the project starts, the EU money (net contribution, euros) and the projects."""
    csv.field_size_limit(10**8)
    with zipfile.ZipFile(zip_path) as z:
        with z.open("project.csv") as fh:
            years = {r["id"]: r["startDate"][:4] for r in csv.DictReader(io.TextIOWrapper(fh, "utf-8-sig", newline=""), delimiter=";")
                     if r["startDate"][:4].isdigit()}
        out: dict[str, dict[str, float]] = {}
        seen: set[tuple[str, str]] = set()
        with z.open("organization.csv") as fh:
            for r in csv.DictReader(io.TextIOWrapper(fh, "utf-8-sig", newline=""), delimiter=";"):
                year = years.get(r["projectID"])
                if year is None:
                    continue
                try:
                    amount = float((r["netEcContribution"] or "0").replace(",", "."))
                except ValueError:
                    amount = 0.0
                row = out.setdefault(year, {"total": 0.0, "france": 0.0, "projects": 0, "projectsFrance": 0})
                row["total"] += amount
                if (r["projectID"], "all") not in seen:
                    seen.add((r["projectID"], "all"))
                    row["projects"] += 1
                if r["country"] == "FR":
                    row["france"] += amount
                    if (r["projectID"], "fr") not in seen:
                        seen.add((r["projectID"], "fr"))
                        row["projectsFrance"] += 1
    return {y: {k: round(v, 2) for k, v in row.items()} for y, row in sorted(out.items())}


def fetch_cordis(c: httpx.Client) -> Fetched:
    out, day = {}, None
    with tempfile.TemporaryDirectory(prefix="sillage-cordis-") as tmp:
        for name, url in CORDIS.items():
            dest = Path(tmp) / f"{name}.zip"
            download(url, dest)
            out[name] = cordis_totals(dest)
            dest.unlink()  # 40 to 55 MB each: one at a time
            modified = c.head(url).headers.get("last-modified")
            if modified:
                stamp = email.utils.parsedate_to_datetime(modified).date().isoformat()
                day = stamp if day is None else max(day, stamp)
    return Fetched(json.dumps(out).encode(), "https://cordis.europa.eu/data/", day)


def fetch(today: dt.date | None = None) -> Raw:
    today = today or dt.date.today()
    raw: Raw = {}
    with _client() as c:
        for key, (dataset, params) in ESTAT.items():
            print(f"  {key} ...", flush=True)
            raw[key] = fetch_eurostat(c, dataset, params)
        for key, slug in OWID_SLUGS.items():
            print(f"  {key} ...", flush=True)
            raw[key] = fetch_owid(c, slug)
        print("  ctgov ...", flush=True)
        raw["ctgov"] = fetch_ctgov(c, today)
        print("  openalex ...", flush=True)
        raw["openalex"] = fetch_openalex(c, today)
        print("  cordis ...", flush=True)
        raw["cordis"] = fetch_cordis(c)
    return raw


# ─── Snapshots ─────────────────────────────────────────────────────────────────

def save(raw: Raw, day: str | None = None, root: Path | None = None) -> Path:
    folder = (root or SNAP) / (day or dt.date.today().isoformat())
    folder.mkdir(parents=True, exist_ok=True)
    index = {}
    for key, f in raw.items():
        name = f"{key}.{'csv' if key.startswith('owid-') else 'json'}"
        (folder / name).write_bytes(f.body)
        index[key] = {"file": name, "url": f.url, "date": f.date, "sha256": hashlib.sha256(f.body).hexdigest(), "bytes": len(f.body)}
    (folder / "index.json").write_text(json.dumps({"fetchedAt": now_iso(), "items": index}, ensure_ascii=False, indent=1))
    return folder


def load(folder: Path) -> Raw:
    index = json.loads((folder / "index.json").read_text())["items"]
    return {k: Fetched((folder / v["file"]).read_bytes(), v["url"], v["date"]) for k, v in index.items()}


def newest(root: Path | None = None) -> Path:
    base = root or SNAP
    found = sorted((p for p in base.iterdir() if (p / "index.json").exists()), reverse=True) if base.exists() else []
    if not found:
        raise FileNotFoundError("aucun instantané : lancez `sillage innovation` sans --offline")
    return found[0]


# ─── Reading the answers ───────────────────────────────────────────────────────

Points = dict[int, tuple[float, str | None]]  # year → (value, flag)
Line = tuple[str, str, Points]  # id, label, points


def _year(t: str) -> int | None:
    return int(t) if re.fullmatch(r"\d{4}", t) else None


def es_rows(raw: Raw, key: str) -> list[dict]:
    return list(jsonstat_rows(json.loads(raw[key].body)))


def es_points(rows: list[dict], geo: str, **dims) -> Points:
    out: Points = {}
    for r in rows:
        y = _year(r["time"])
        if y is not None and r["geo"] == geo and all(r.get(k) == v for k, v in dims.items()) and r["value"] is not None:
            out[y] = (float(r["value"]), r["status"])
    return out


def es_lines(raw: Raw, key: str, **dims) -> list[Line]:
    rows = es_rows(raw, key)
    return [("france", "France", es_points(rows, "FR", **dims)), ("ue", "Union européenne", es_points(rows, EU, **dims))]


def owid_points(raw: Raw, key: str) -> Points:
    rows = list(csv.reader(io.StringIO(raw[key].body.decode("utf-8-sig"))))
    head = rows[0]
    if head[:3] != ["entity", "code", "year"] or len(head) != 4:
        raise ValueError(f"{key} : colonnes changées {head}")
    return {int(y): (float(v), None) for e, _, y, v in rows[1:] if e == "World" and v != ""}


def ratio(num: Points, den: Points, scale: float = 100.0) -> Points:
    out: Points = {}
    for y, (a, fa) in num.items():
        if y in den and den[y][0]:
            flag = fa or den[y][1]
            out[y] = (round(a / den[y][0] * scale, 3), flag)
    return out


def low_carbon(raw: Raw) -> list[Line]:
    rows, lines = es_rows(raw, "es-peh"), []
    for gid, label, geo in (("france", "France", "FR"), ("ue", "Union européenne", EU)):
        nuc, ren = es_points(rows, geo, siec="N900H"), es_points(rows, geo, siec="RA000")
        pump, tot = es_points(rows, geo, siec="RA130"), es_points(rows, geo, siec="TOTAL")
        clean = {y: (nuc[y][0] + ren[y][0] - pump.get(y, (0.0, None))[0], nuc[y][1] or ren[y][1]) for y in nuc if y in ren}
        lines.append((gid, label, ratio(clean, tot)))
    return lines


def electric_cars(raw: Raw) -> list[Line]:
    rows = es_rows(raw, "es-voitures")
    return [(gid, label, ratio(es_points(rows, geo, mot_nrg="ELC"), es_points(rows, geo, mot_nrg="TOTAL")))
            for gid, label, geo in (("france", "France", "FR"), ("ue", "Union européenne", EU))]


def trials(raw: Raw) -> list[Line]:
    doc = json.loads(raw["ctgov"].body)
    n = {int(y): c for y, c in doc.items()}
    return [("france", "France", {y: (round(100 * c["france"] / c["monde"], 3), None) for y, c in n.items() if c["monde"]})]


def papers(raw: Raw) -> list[Line]:
    doc = json.loads(raw["openalex"].body)
    world, fr = ({int(y): (float(n), None) for y, n in doc[k].items()} for k in ("monde", "france"))
    return [("france", "France", ratio(fr, world))]


def horizon(raw: Raw) -> list[Line]:
    doc = json.loads(raw["cordis"].body)
    total: dict[int, float] = {}
    france: dict[int, float] = {}
    for programme in doc.values():
        for y, row in programme.items():
            if int(y) >= FIRST_CORDIS_YEAR:
                total[int(y)] = total.get(int(y), 0.0) + row["total"]
                france[int(y)] = france.get(int(y), 0.0) + row["france"]
    return [("france", "France", ratio({y: (v, None) for y, v in france.items()}, {y: (v, None) for y, v in total.items()}))]


def world(key: str) -> Callable[[Raw], list[Line]]:
    return lambda raw: [("monde", "Monde", owid_points(raw, key))]


# ─── The measures ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Spec:
    id: str
    domain: str
    title: str
    question: str
    unit: str  # short, as written next to a number
    unit_label: str  # in words
    kind: str  # "niveau" (an amount: speed in % per year) or "part" (a share: speed in points per year)
    source: str  # key of sources.yaml
    page: tuple[str, str]  # label and address of the exact table
    keys: tuple[str, ...]  # raw keys read
    lines: Callable[[Raw], list[Line]]
    meaning: str
    limit: str
    lo: float  # plausible range of a value, declared here and checked on every run
    hi: float
    jump: float  # largest change between two points: a ratio for a "niveau", points for a "part"
    lag: int  # years between the latest year of the series and this year, beyond which the source is stalled
    from_year: int = 0
    skip_current: bool = False  # the current year is not complete (projects still being signed): left out
    scope: str = "france"  # "monde": the series is the world's, France has no series of its own
    tried: tuple[str, ...] = field(default=())


def _es(code: str) -> tuple[str, str]:
    return (f"Eurostat, {code}", f"https://ec.europa.eu/eurostat/databrowser/view/{code}/default/table")


SPECS: list[Spec] = [
    # Énergie
    Spec("solaire-prix", "energie", "Prix d'un panneau solaire", "Les panneaux solaires coûtent-ils moins cher qu'avant ?",
         "$/W", "dollars par watt (valeur de 2025)", "niveau", "innovation-owid",
         ("Our World in Data, prix des modules photovoltaïques", OWID.format("solar-pv-prices")), ("owid-solaire",),
         world("owid-solaire"),
         "Ce chiffre dit ce que coûte un panneau solaire, sans la pose. Quand il baisse, produire de l'électricité avec le soleil coûte moins cher.",
         "Prix mondial du panneau seul (sans la pose ni l'onduleur), pas un prix payé en France. La série colle quatre sources "
         "(Nemet, Farmer et Lafond, puis l'agence internationale des énergies renouvelables) dont la méthode change selon les années. "
         "Dollars corrigés de la hausse des prix.", 0.02, 300, 3.0, 2, scope="monde",
         tried=("Prix des systèmes complets (panneaux, pose, onduleur) : séries trouvées, mais sans fichier stable et libre de réutilisation.",)),
    Spec("batterie-prix", "energie", "Prix d'une cellule de batterie lithium-ion", "Stocker de l'électricité coûte-t-il moins cher qu'avant ?",
         "$/kWh", "dollars par kilowattheure (valeur de 2024)", "niveau", "innovation-owid",
         ("Our World in Data, prix des cellules de batterie lithium-ion", OWID.format("price-of-lithium-ion-battery-cells")), ("owid-batterie",),
         world("owid-batterie"),
         "Ce chiffre dit ce que coûte de quoi stocker un kilowattheure d'électricité. Quand il baisse, les voitures électriques et le stockage du courant coûtent moins cher.",
         "Prix mondial d'une cellule, pas du bloc de batterie complet ni de la voiture. Série reconstituée par un chercheur "
         "(Rupert Way, université d'Oxford) à partir de plusieurs études privées. Dollars corrigés de la hausse des prix.",
         5, 20000, 3.0, 3, scope="monde",
         tried=("Prix des blocs de batterie de BloombergNEF : réservé aux abonnés, non réutilisable.",)),
    Spec("electricite-bas-carbone", "energie", "Électricité produite sans énergie fossile", "Quelle part de l'électricité est produite sans brûler de charbon, de gaz ni de pétrole ?",
         "%", "% de l'électricité produite", "part", "innovation-eurostat", _es("nrg_bal_peh"), ("es-peh",), low_carbon,
         "Sur 100 kilowattheures d'électricité produits dans le pays, ce chiffre dit combien viennent du nucléaire ou des énergies renouvelables.",
         "Calcul de Sillage : nucléaire plus énergies renouvelables (bioénergies comprises, pompage des barrages exclu), divisés par toute la production "
         "d'électricité. Il ne dit rien de la consommation ni des échanges avec les pays voisins.", 5, 100, 8.0, 2, from_year=1990,
         tried=("Fichier annuel d'Ember : l'adresse a changé et l'ancien fichier n'est plus mis à jour ; Eurostat donne le même calcul.",)),
    # Santé et vivant
    Spec("genome-cout", "sante-et-vivant", "Coût de lecture d'un génome humain", "Lire tout l'ADN d'une personne coûte-t-il moins cher qu'avant ?",
         "$", "dollars de l'année", "niveau", "innovation-owid",
         ("Our World in Data, coût du séquençage d'un génome humain", OWID.format("cost-of-sequencing-a-full-human-genome")), ("owid-genome",),
         world("owid-genome"),
         "Ce chiffre dit ce que coûte la lecture de tout l'ADN d'une personne. Plus il baisse, plus la médecine fondée sur le génome peut s'ouvrir à beaucoup de monde.",
         "Coût mesuré dans des centres de recherche financés par l'institut américain du génome, pas le prix d'un examen pour un patient. "
         "L'institut a arrêté la série en 2022 : il n'y a pas de donnée plus récente. Dollars de chaque année, sans correction de la hausse des prix.",
         50, 2e8, 25.0, 6, scope="monde"),
    Spec("cancer-mortalite", "sante-et-vivant", "Décès par cancer", "Meurt-on moins du cancer qu'avant ?",
         "pour 100 000", "décès pour 100 000 habitants, à âge égal", "niveau", "innovation-eurostat", _es("hlth_cd_asdr2"), ("es-cancer",),
         lambda raw: es_lines(raw, "es-cancer"),
         "Ce chiffre dit combien de personnes meurent d'un cancer, pour 100 000 habitants, une fois l'effet de l'âge de la population retiré. "
         "Quand il baisse, moins de personnes en meurent, sans que le chiffre dise si c'est grâce à la prévention, au dépistage ou aux traitements.",
         "Tous les cancers ensemble. Les causes de décès sont publiées avec deux ou trois ans de retard. "
         "La crise du covid a pu retarder des diagnostics en 2020 et 2021.", 50, 600, 1.3, 4,
         tried=("Survie à cinq ans par cancer : pas de série annuelle européenne ouverte et à jour.",
                "Couverture vaccinale : stable et déjà haute en France, elle ne mesure pas une avancée.")),
    Spec("essais-cliniques", "sante-et-vivant", "Essais de médicaments qui démarrent en France", "La France compte-t-elle dans la recherche sur les nouveaux traitements ?",
         "%", "% des essais du monde ayant un site en France", "part", "innovation-ctgov",
         ("ClinicalTrials.gov, registre des essais cliniques", "https://clinicaltrials.gov/"), ("ctgov",), trials,
         "Parmi les essais de nouveaux traitements qui démarrent chaque année dans le monde, ce chiffre dit quelle part se déroule aussi dans au moins un hôpital français.",
         "Seuls les essais déclarés à ce registre américain sont comptés. Depuis 2023, l'Union européenne a son propre registre : "
         "des essais menés en France peuvent n'y figurer que là, ce qui fait baisser la part mesurée ici.", 0.5, 30, 6.0, 2),
    # Calcul et intelligence artificielle
    Spec("ia-entreprises", "calcul-et-intelligence-artificielle", "Entreprises qui utilisent l'intelligence artificielle", "Les entreprises se mettent-elles à l'intelligence artificielle ?",
         "%", "% des entreprises de 10 salariés ou plus", "part", "innovation-eurostat", _es("isoc_eb_ai"), ("es-ia",),
         lambda raw: es_lines(raw, "es-ia"),
         "Ce chiffre dit quelle part des entreprises utilisent au moins une technique d'intelligence artificielle (lire un texte, reconnaître une image, générer du texte...).",
         "Enquête auprès des entreprises, hors banques et assurances : toutes les années ne sont pas posées, la série a des trous. "
         "La question a changé en 2023 (lettre b, rupture de série).", 0.5, 80, 15.0, 2),
    Spec("ia-publications", "calcul-et-intelligence-artificielle", "Publications scientifiques sur l'intelligence artificielle", "La France publie-t-elle autant que les autres sur l'intelligence artificielle ?",
         "%", "% des publications du monde ayant un auteur en France", "part", "innovation-openalex",
         ("OpenAlex, travaux du domaine « Intelligence artificielle »", "https://openalex.org/subfields/1702"), ("openalex",), papers,
         "Parmi tous les articles scientifiques du monde classés « intelligence artificielle », ce chiffre dit quelle part compte au moins un auteur d'un laboratoire en France.",
         "Le classement des articles par sujet est fait automatiquement par OpenAlex et le nombre d'articles du monde augmente très vite : "
         "la part peut baisser même si la France publie plus. Les articles d'une année récente s'ajoutent encore pendant des mois.",
         0.2, 15, 2.0, 2, tried=("Puissance de calcul et nombre de modèles d'IA par pays : bases de recherche privées ou sans licence claire.",)),
    # Alimentation et agriculture
    Spec("bio-surface", "alimentation-et-agriculture", "Terres agricoles en bio", "L'agriculture biologique progresse-t-elle ?",
         "%", "% de la surface agricole", "part", "innovation-eurostat", _es("org_cropar"), ("es-bio",), lambda raw: es_lines(raw, "es-bio"),
         "Ce chiffre dit quelle part des terres agricoles est cultivée en bio ou en cours de conversion vers le bio.",
         "Une grande partie des chiffres sont des estimations (lettre e), et ceux de l'Union européenne ne couvrent pas toutes les années. "
         "La surface en bio n'est pas la quantité d'aliments bio vendus.", 0.5, 40, 3.0, 3,
         tried=("Ventes de pesticides en France (Eurostat, aei_fm_salpest09) : les achats sont avancés ou retardés selon les taxes, une année seule ne mesure pas l'usage.",
                "Émissions de gaz à effet de serre de l'agriculture (Eurostat, env_air_gge) : bonne série, non retenue pour cette première liste.")),
    # Eau, climat et ressources
    Spec("climat-emissions", "eau-climat-et-ressources", "Gaz à effet de serre par habitant", "La France émet-elle moins de gaz qui réchauffent le climat ?",
         "t/hab.", "tonnes d'équivalent dioxyde de carbone par habitant", "niveau", "innovation-eurostat", _es("sdg_13_10"), ("es-ges",),
         lambda raw: [("france", "France", es_points(es_rows(raw, "es-ges"), "FR", unit="T_HAB", src_crf="TOTXMEMO"))],
         "Ce chiffre dit combien de gaz à effet de serre sont rejetés en moyenne pour chaque habitant, en un an. Quand il baisse, chacun contribue moins au réchauffement.",
         "Émissions sur le sol français (sans les produits importés), forêts et sols compris. La dernière année est une estimation rapide qui sera corrigée.",
         0.5, 20, 1.3, 2, from_year=1990,
         tried=("Prélèvements d'eau et état des nappes : pas de série annuelle européenne comparable à jour trouvée.",)),
    Spec("recyclage-dechets", "eau-climat-et-ressources", "Déchets des ménages recyclés", "Recycle-t-on plus de déchets qu'avant ?",
         "%", "% des déchets des communes", "part", "innovation-eurostat", _es("cei_wm011"), ("es-recyclage",),
         lambda raw: es_lines(raw, "es-recyclage"),
         "Sur 100 kilos de déchets ramassés par les communes (ménages et petits commerces), ce chiffre dit combien sont recyclés ou compostés.",
         "Le mode de calcul a été modifié dans l'Union européenne : une rupture de série peut apparaître à la date indiquée par Eurostat.", 3, 80, 8.0, 3),
    # Habitat et construction
    Spec("chauffage-renouvelable", "habitat-et-construction", "Chauffage et climatisation à partir d'énergies renouvelables", "Chauffe-t-on les bâtiments avec moins d'énergies fossiles ?",
         "%", "% de l'énergie de chauffage et de climatisation", "part", "innovation-eurostat", _es("nrg_ind_ren"), ("es-chaleur",),
         lambda raw: es_lines(raw, "es-chaleur"),
         "Ce chiffre dit quelle part de la chaleur et du froid (bâtiments, industrie) vient du bois, des pompes à chaleur, du solaire ou de la géothermie.",
         "Il couvre les bâtiments et l'industrie, pas les seuls logements. Ce n'est pas une mesure de l'isolation ni de la consommation des bâtiments.", 3, 70, 6.0, 2,
         tried=("Étiquettes énergie des logements (diagnostics de l'Ademe) : l'échantillon dépend des ventes et des locations, il ne représente pas tous les logements.",)),
    # Matériaux et chimie
    Spec("matieres-circulaire", "materiaux-et-chimie", "Matières qui viennent du recyclage", "Réutilise-t-on plus de matières au lieu d'en extraire de nouvelles ?",
         "%", "% des matières utilisées", "part", "innovation-eurostat", _es("cei_srm030"), ("es-circulaire",),
         lambda raw: es_lines(raw, "es-circulaire"),
         "Sur 100 tonnes de matières utilisées par l'économie (métaux, minéraux, bois, plantes), ce chiffre dit combien viennent de matières déjà recyclées.",
         "Il ne dit rien des nouveaux matériaux ni de la chimie : c'est la seule mesure sûre trouvée pour ce domaine. La dernière année est provisoire.", 2, 40, 5.0, 2,
         tried=("Production de nouveaux matériaux (batteries solides, béton bas carbone...) : pas de série officielle ouverte.",)),
    # Mobilité et espace
    Spec("voitures-electriques", "mobilite-et-espace", "Voitures neuves électriques", "Les voitures électriques prennent-elles la place des autres ?",
         "%", "% des voitures neuves immatriculées", "part", "innovation-eurostat", _es("road_eqr_carpda"), ("es-voitures",), electric_cars,
         "Sur 100 voitures neuves mises en circulation dans l'année, ce chiffre dit combien sont entièrement électriques (hybrides rechargeables exclues).",
         "Calcul de Sillage : voitures neuves électriques divisées par toutes les voitures neuves. Il ne compte que les ventes de l'année, pas les voitures qui roulent.",
         0, 70, 10.0, 2,
         tried=("Objets français lancés dans l'espace : le registre des Nations unies est déclaratif et incomplet (environ 88 % des objets), la série n'est pas sûre.",)),
    # Dans l'ensemble
    Spec("recherche-depense", OVERALL[0], "Dépense de recherche et développement", "La France consacre-t-elle plus d'argent à la recherche ?",
         "% du PIB", "% de la richesse produite dans l'année", "part", "innovation-eurostat", _es("rd_e_gerdtot"), ("es-rd",),
         lambda raw: es_lines(raw, "es-rd"),
         "Ce chiffre dit quelle part de la richesse produite en un an est dépensée en recherche et développement, par les entreprises, l'État et les universités.",
         "C'est l'argent dépensé, pas ce que la recherche trouve. La dernière année est provisoire.", 0.3, 6, 1.4, 2),
    Spec("brevets-europe", OVERALL[0], "Brevets déposés à l'Office européen des brevets", "La France invente-t-elle autant que ses voisins ?",
         "par million", "demandes de brevet par million d'habitants", "niveau", "innovation-eurostat", _es("sdg_09_40"), ("es-brevets",),
         lambda raw: es_lines(raw, "es-brevets"),
         "Ce chiffre dit combien d'inventions sont protégées par une demande de brevet européen, pour un million d'habitants.",
         "Seuls les brevets demandés à l'Office européen sont comptés, pas ceux demandés ailleurs. Les dernières années sont provisoires.", 20, 600, 1.5, 2,
         tried=("Brevets par domaine technique (Eurostat) : la série s'arrête en 2013.",)),
    Spec("recherche-europe", OVERALL[0], "Argent européen de recherche reçu en France", "Les équipes françaises décrochent-elles des financements européens ?",
         "%", "% de l'argent distribué par l'Union européenne", "part", "innovation-cordis",
         ("CORDIS, projets Horizon Europe et Horizon 2020", "https://cordis.europa.eu/"), ("cordis",), horizon,
         "Parmi l'argent des programmes de recherche de l'Union européenne, ce chiffre dit quelle part va à des équipes situées en France.",
         "Comptée par année de démarrage des projets, pour les programmes Horizon 2020 (2014 à 2020) et Horizon Europe (depuis 2021). "
         "Ce sont les sommes prévues dans les contrats, pas des paiements. Une année récente peut être incomplète : des contrats sont encore signés.",
         2, 25, 6.0, 2, skip_current=True),
]
BY_ID = {s.id: s for s in SPECS}


# ─── Derivation ────────────────────────────────────────────────────────────────

def speed(kind: str, points: dict[int, float]) -> dict | None:
    """The change per year over the last five years of the series, or less when it starts later. Never a judgement."""
    years = sorted(points)
    if len(years) < 3:
        return None
    end = years[-1]
    start = next((y for y in years if y >= end - FIVE), years[0])
    if start == end or end - start < 2:
        return None
    a, b, n = points[start], points[end], end - start
    if kind == "part":
        return {"fromYear": start, "toYear": end, "kind": "points-par-an", "perYear": round((b - a) / n, 3)}
    if a <= 0 or b <= 0:
        return None
    return {"fromYear": start, "toYear": end, "kind": "pourcent-par-an", "perYear": round(((b / a) ** (1 / n) - 1) * 100, 2)}


def _source(spec: Spec, raw: Raw, fetched_at: str) -> dict:
    src = load_sources()[spec.source]
    days = [raw[k].date for k in spec.keys if raw[k].date]
    return {"id": spec.source, "label": spec.page[0], "publisher": src.publisher, "url": spec.page[1], "licence": src.licence,
            "cadence": src.cadence, "date": min(days) if days else None, "fetchedAt": fetched_at[:10]}


def build_measure(spec: Spec, raw: Raw, today: dt.date, fetched_at: str) -> dict:
    lines = spec.lines(raw)
    last_ok = today.year - (1 if spec.skip_current else 0)
    keep = lambda y: spec.from_year <= y <= last_ok  # noqa: E731
    first = [y for y in lines[0][2] if keep(y)]
    if not first:
        raise ValueError(f"{spec.id} : aucune année pour la série principale")
    every = [y for _, _, p in lines for y in p if keep(y)]
    years = list(range(min(every), max(first) + 1))  # ends with the main series: a reference never makes a later year
    series = [{"id": i, "label": label, "values": [p[y][0] if y in p else None for y in years],
               "flags": [p[y][1] if y in p else None for y in years]} for i, label, p in lines
              if any(y in p for y in years)]
    main = series[0]
    known = {y: v for y, v in zip(years, main["values"]) if v is not None}
    last = max(known)
    comparison = None
    if len(series) > 1 and spec.scope == "france":
        both = [y for y, a, b in zip(years, main["values"], series[1]["values"]) if a is not None and b is not None]
        if both:
            y = both[-1]
            comparison = {"year": y, "france": known[y], "reference": series[1]["values"][years.index(y)],
                          "referenceLabel": series[1]["label"]}
    return {"id": spec.id, "title": spec.title, "question": spec.question, "unit": spec.unit, "unitLabel": spec.unit_label,
            "kind": spec.kind, "scope": spec.scope, "years": years, "series": series,
            "latest": {"year": last, "value": known[last], "seriesId": main["id"]},
            "speed": speed(spec.kind, known), "comparison": comparison, "meaning": spec.meaning, "limit": spec.limit,
            "source": _source(spec, raw, fetched_at)}


def derive(raw: Raw, generated_at: str | None = None, today: dt.date | None = None, fetched_at: str | None = None) -> bytes:
    today = today or dt.date.today()
    stamp = generated_at or now_iso()
    fetched_at = fetched_at or stamp
    domains = []
    for slug, title in [*DOMAINS, OVERALL]:
        specs = [s for s in SPECS if s.domain == slug]
        measures = [build_measure(s, raw, today, fetched_at) for s in specs]
        tried = [t for s in specs for t in s.tried]
        domains.append({"slug": slug, "title": title, "measures": measures,
                        "missing": None if measures else NO_MEASURE, "tried": tried})
    allm = [x for d in domains for x in d["measures"]]
    doc = {
        "version": m.INNOVATION_MESURES_VERSION, "generatedAt": stamp, "domains": domains[:-1], "overall": domains[-1],
        "coverage": {"domains": len(DOMAINS), "domainsWithMeasure": sum(bool(d["measures"]) for d in domains[:-1]),
                     "measures": len(allm), "points": sum(v is not None for x in allm for s in x["series"] for v in s["values"])},
        "limits": [
            "Chaque mesure est une série d'un seul chiffre par an : elle montre une avancée, pas ses causes. Sillage ne dit pas si un chiffre est bon ou mauvais.",
            "La date de la donnée est celle de sa dernière année, pas celle de la mise à jour hebdomadaire : une source annuelle ne change qu'une fois par an.",
            "La vitesse est calculée par Sillage sur les cinq dernières années de chaque série (ou moins si elle est plus courte).",
        ],
    }
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


# ─── Checks ────────────────────────────────────────────────────────────────────

def verify(body: bytes, today: dt.date | None = None) -> list[Result]:
    today = today or dt.date.today()
    out: list[Result] = [("innovation:taille", len(body) <= MAX_BYTES, f"{len(body)} octets")]
    try:
        page = m.InnovationMesuresFile.model_validate(json.loads(body))
    except ValueError as exc:
        return [*out, ("innovation:contrat", False, str(exc)[:300])]
    out.append(("innovation:contrat", page.version == m.INNOVATION_MESURES_VERSION, f"contract/innovation-mesures.ts v{m.INNOVATION_MESURES_VERSION}"))
    slugs = [d.slug for d in page.domains]
    out.append(("innovation:domaines", slugs == [s for s, _ in DOMAINS] and page.overall.slug == OVERALL[0],
                f"{len(slugs)} domaines de l'arbre, dans l'ordre du site"))
    empty = [d.slug for d in [*page.domains, page.overall] if bool(d.measures) == bool(d.missing)]
    out.append(("innovation:sans mesure", not empty, "un domaine sans mesure le dit, un domaine avec mesure ne le dit pas" if not empty else f"{empty}"))
    measures = [x for d in [*page.domains, page.overall] for x in d.measures]
    ids = [x.id for x in measures]
    out.append(("innovation:mesures", ids == [s.id for d in [*DOMAINS, OVERALL] for s in SPECS if s.domain == d[0]],
                f"{len(ids)} mesures attendues, toutes là" if ids == [s.id for d in [*DOMAINS, OVERALL] for s in SPECS if s.domain == d[0]]
                else f"mesures présentes : {ids}"))
    texts = [*page.limits, *(t for d in [*page.domains, page.overall] for t in (d.title, d.missing or "", *d.tried)),
             *(t for x in measures for t in (x.title, x.question, x.meaning, x.limit, x.unitLabel))]
    bad = [t for t in texts if FORBIDDEN_WORDS.search(t)]
    out.append(("innovation:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    problems = {"forme": [], "plage": [], "saut": [], "fraîcheur": [], "dates": [], "licence": [], "vitesse": []}
    for x in measures:
        spec = BY_ID.get(x.id)
        n = len(x.years)
        if x.years != list(range(x.years[0], x.years[-1] + 1)) or any(len(s.values) != n or len(s.flags) != n for s in x.series) \
                or x.years[-1] > today.year or x.series[0].values[-1] is None:
            problems["forme"].append(x.id)
        known = [(y, v) for y, v in zip(x.years, x.series[0].values) if v is not None]
        if len(known) < MIN_POINTS or x.latest.year != known[-1][0] or x.latest.value != known[-1][1]:
            problems["forme"].append(f"{x.id} : moins de {MIN_POINTS} points ou dernière valeur fausse")
        if any(f and not set(f) <= FLAGS for s in x.series for f in s.flags):
            problems["forme"].append(f"{x.id} : drapeau inconnu")
        if spec is None:
            continue
        for s in x.series:
            vals = [(y, v) for y, v in zip(x.years, s.values) if v is not None]
            for y, v in vals:
                if not math.isfinite(v) or not spec.lo <= v <= spec.hi:
                    problems["plage"].append(f"{x.id} {s.id} {y} : {v}")
            for (y0, a), (y1, b) in zip(vals, vals[1:]):
                if y1 - y0 != 1:
                    continue
                move = max(b / a, a / b) if spec.kind == "niveau" and a > 0 and b > 0 else abs(b - a)
                if move > spec.jump:
                    problems["saut"].append(f"{x.id} {s.id} {y0}→{y1} : {a} → {b}")
        if today.year - x.latest.year > spec.lag:
            problems["fraîcheur"].append(f"{x.id} : dernière année {x.latest.year}")
        if not x.source.date or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", x.source.date) or not x.source.licence:
            problems["dates"].append(x.id)
        if x.speed and not (x.speed.toYear == x.latest.year and x.speed.fromYear < x.speed.toYear):
            problems["vitesse"].append(x.id)
    for name, label in (("forme", "séries entières, sans année sautée, 4 points au moins"), ("plage", "valeurs dans la plage déclarée"),
                        ("saut", "aucun saut d'une année à l'autre qui ressemble à une lecture cassée"),
                        ("fraîcheur", "dernière année assez récente pour la source"), ("dates", "chaque source a sa date et sa licence"),
                        ("vitesse", "vitesse calculée jusqu'à la dernière année")):
        out.append((f"innovation:{name}", not problems[name], label if not problems[name] else "; ".join(problems[name][:4])))
    c = page.coverage
    out.append(("innovation:couverture", c.measures == len(measures) and c.domains == len(DOMAINS)
                and c.points == sum(v is not None for x in measures for s in x.series for v in s.values)
                and c.domainsWithMeasure == sum(bool(d.measures) for d in page.domains), f"{c.measures} mesures, {c.points} points"))
    return out


# ─── Run ───────────────────────────────────────────────────────────────────────

def run(dest: Path | None = None, offline: bool = False, today: dt.date | None = None) -> list[Result]:
    """Ask the sources (or read the newest snapshot), derive, check, and write only if every check passes."""
    today = today or dt.date.today()
    try:
        if offline:
            folder = newest()
            raw = load(folder)
            fetched_at = json.loads((folder / "index.json").read_text())["fetchedAt"]
        else:
            raw = fetch(today)
            folder = save(raw, today.isoformat())
            fetched_at = json.loads((folder / "index.json").read_text())["fetchedAt"]
        body = derive(raw, today=today, fetched_at=fetched_at)
    except (OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError, zipfile.BadZipFile) as exc:
        return [("innovation:lecture", False, f"{type(exc).__name__} : {str(exc)[:300]}")]
    results = verify(body, today)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return results
