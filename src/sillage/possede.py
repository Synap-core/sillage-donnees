"""`sillage possede`: la vue d'ensemble de « Qui possède la France ? » → out/pages/possede.json (contract/possede.ts).

Quatre jeux d'Eurostat (API ouverte, CC BY 4.0), lus tels que servis et gardés sous data/raw/possede/<jour>/ :
- `nasa_10_f_bs`, les bilans financiers de la France par secteur : qui a émis des actions et des parts de fonds (passif de
  toute l'économie, S1), qui en détient (actif de chaque secteur), et la part détenue par l'étranger (actif du « reste du
  monde », S2 : les créances des non-résidents sur la France) ;
- `nasa_10_nf_tr`, les revenus distribués des sociétés (D42) : versés, reçus, vers et depuis l'étranger ;
- `fats_ctrl`, les entreprises sous contrôle étranger : nombre, emplois, valeur ajoutée, chiffre d'affaires, par pays.
- `fats_out_part`, l'inverse : les filiales que les groupes français contrôlent à l'étranger (nombre, emplois, chiffre d'affaires,
  investissements), par pays où elles sont établies.
S'y ajoutent les chiffres lus à la main de curated/possede-references.yaml (Banque de France, Insee), avec leur page.

Ce que veulent dire les mots : le PASSIF de toute l'économie (S1) est tout ce que les sociétés résidentes ont émis ; l'ACTIF du
reste du monde (S2) est la part de ces titres que des non-résidents détiennent ; le PASSIF du reste du monde est ce que les
résidents détiennent comme titres de sociétés étrangères. Les comptes ne disent pas qui détient quelle société : l'actif de
chaque secteur résident mêle titres français et étrangers.

La page n'est écrite que si tous les contrôles passent (`verify`) : les détenteurs font le total, les dividendes bouclent, la
forme des jeux est celle attendue. Aucune IA : un chiffre est une lecture ou une somme.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from pathlib import Path

import httpx
import yaml

from . import models_possede as m
from .check import FORBIDDEN_WORDS
from .collectors.eurostat import jsonstat_rows
from .config import OUT, RAW, ROOT
from .innovation import Fetched, Raw, _client, fetch_eurostat, load, newest, save
from .snapshot import now_iso

FILE = OUT / "pages" / "possede.json"
SNAP = RAW / "possede"
CURATED = ROOT / "curated" / "possede-references.yaml"
MAX_BYTES = 1_500_000
FIRST_YEAR = 2015
Result = tuple[str, bool, str]

ABROAD_NACE = "B-S_X_O"  # the one activity breakdown asked of fats_out_part: all of it, except public administration
ASKED = {
    "es-bilans": ("nasa_10_f_bs", {
        "geo": "FR", "unit": "MIO_EUR", "co_nco": "NCO", "sinceTimePeriod": str(FIRST_YEAR),
        "sector": ["S1", "S11", "S12", "S13", "S14_S15", "S2", "S121_S122_S123", "S124", "S125_S126_S127", "S128_S129"],
        "na_item": ["F5", "F511", "F512", "F519", "F52"]}),
    "es-dividendes": ("nasa_10_nf_tr", {
        "geo": "FR", "unit": "CP_MEUR", "na_item": "D42", "direct": ["PAID", "RECV"], "sinceTimePeriod": str(FIRST_YEAR),
        "sector": ["S1", "S11", "S12", "S13", "S14", "S2"]}),
    "es-controle": ("fats_ctrl", {"geo": "FR", "indic_sbs": ["ENT_NR", "EMP_NR", "AV_MEUR", "NETTUR_MEUR"]}),
    "es-ailleurs": ("fats_out_part", {"geo": "FR", "nace_r2": ABROAD_NACE, "indic_sbs": ["ENT_NR", "EMP_NR", "NETTUR_MEUR", "GRSINV_TNCA_MEUR"]}),
}
SOURCES = {
    "es-bilans": ("Eurostat, bilans financiers (nasa_10_f_bs) : actions et parts de fonds, par secteur", "https://ec.europa.eu/eurostat/databrowser/view/nasa_10_f_bs"),
    "es-dividendes": ("Eurostat, comptes non financiers (nasa_10_nf_tr) : revenus distribués des sociétés (D42)", "https://ec.europa.eu/eurostat/databrowser/view/nasa_10_nf_tr"),
    "es-controle": ("Eurostat, entreprises sous contrôle étranger (fats_ctrl)", "https://ec.europa.eu/eurostat/databrowser/view/fats_ctrl"),
    "es-ailleurs": ("Eurostat, filiales étrangères des groupes de l'Union européenne (fats_out_part) : celles des groupes français", "https://ec.europa.eu/eurostat/databrowser/view/fats_out_part"),
}
SECTORS = {
    "S11": "Sociétés non financières", "S12": "Sociétés financières", "S121_S122_S123": "Banques et fonds monétaires",
    "S124": "Fonds d'investissement", "S125_S126_S127": "Autres institutions financières", "S128_S129": "Assurances et fonds de pension",
    "S13": "Administrations publiques", "S14_S15": "Ménages et associations", "S2": "Reste du monde",
}
RESIDENTS = ["S11", "S12", "S13", "S14_S15"]  # the four sectors that make the residents, in the order of the page
FINANCE_PARTS = ["S121_S122_S123", "S124", "S125_S126_S127", "S128_S129"]
ITEMS = {"total": "F5", "listed": "F511", "unlisted": "F512", "otherEquity": "F519", "fundUnits": "F52"}
INDICATORS = {"enterprises": "ENT_NR", "employed": "EMP_NR", "valueAdded": "AV_MEUR", "turnover": "NETTUR_MEUR"}
# Countries that control firms in France or where French groups have subsidiaries, in plain French. A top country missing from this list stops the run: its name
# must be written, not guessed.
COUNTRIES = {
    "US": "États-Unis", "DE": "Allemagne", "CH": "Suisse", "NL": "Pays-Bas", "UK": "Royaume-Uni", "LU": "Luxembourg", "IT": "Italie",
    "BE": "Belgique", "ES": "Espagne", "JP": "Japon", "CN_X_HK": "Chine (hors Hong Kong)", "CA": "Canada", "SE": "Suède",
    "DK": "Danemark", "IE": "Irlande", "AT": "Autriche", "NO": "Norvège", "FI": "Finlande", "PT": "Portugal", "PL": "Pologne",
    "KR": "Corée du Sud", "IN": "Inde", "HK": "Hong Kong", "SG": "Singapour", "AE": "Émirats arabes unis", "TR": "Turquie",
    "BR": "Brésil", "AU": "Australie", "IL": "Israël", "MC": "Monaco", "CY": "Chypre", "MT": "Malte", "EL": "Grèce",
    "CZ": "Tchéquie", "HU": "Hongrie", "RO": "Roumanie", "RU": "Russie", "LI": "Liechtenstein", "MA": "Maroc", "TN": "Tunisie",
    "ZA": "Afrique du Sud", "MX": "Mexique", "SA": "Arabie saoudite", "QA": "Qatar", "TW": "Taïwan", "JE": "Jersey", "GG": "Guernesey",
    "VG": "Îles Vierges britanniques", "KY": "Îles Caïmans", "BM": "Bermudes", "PA": "Panama", "LB": "Liban", "MU": "Maurice",
    "CO": "Colombie", "PH": "Philippines", "CL": "Chili", "EG": "Égypte", "TH": "Thaïlande", "UA": "Ukraine", "DZ": "Algérie",
    "SN": "Sénégal", "CI": "Côte d'Ivoire", "VN": "Viêt Nam", "ID": "Indonésie", "MY": "Malaisie", "AR": "Argentine", "PE": "Pérou",
    "SK": "Slovaquie", "BG": "Bulgarie", "HR": "Croatie", "RS": "Serbie", "SI": "Slovénie", "EE": "Estonie", "LT": "Lituanie",
    "LV": "Lettonie", "NZ": "Nouvelle-Zélande", "NG": "Nigeria", "GH": "Ghana", "KE": "Kenya", "CM": "Cameroun", "GA": "Gabon",
    "AO": "Angola", "PK": "Pakistan", "KZ": "Kazakhstan", "IS": "Islande", "CR": "Costa Rica", "UY": "Uruguay", "EC": "Équateur",
    "DO": "République dominicaine", "IQ": "Irak", "KW": "Koweït", "OM": "Oman", "BH": "Bahreïn", "JO": "Jordanie",
}
TOP_COUNTRIES = 12
TOP_ABROAD = 15  # the countries where French groups have the most jobs, added to those that control the most jobs in France
ABROAD_INDICATORS = {"enterprises": "ENT_NR", "employed": "EMP_NR", "turnover": "NETTUR_MEUR", "investment": "GRSINV_TNCA_MEUR"}
MIN_ABROAD_YEARS = 3
MAX_ABROAD_DROP = 0.25  # a year-on-year fall of the world total above this share is a broken read, not an economy
LAG = {"bilans": 2, "dividendes": 2, "controle": 4, "ailleurs": 4}  # years between today and the latest year each source may have
MIN_CONTROL_SHARE, MAX_CONTROL_SHARE = 2.0, 40.0  # percent of jobs under foreign control: outside this a read is broken
IDENTITY_TOLERANCE = 0.002  # sums of sectors differ from totals only by the rounding of the sources

METHODS = [
    "Les actions et parts de fonds émises sont celles de toutes les sociétés résidentes en France (le passif de toute l'économie dans les comptes nationaux). La part détenue par l'étranger est ce que les non-résidents en possèdent (l'actif du « reste du monde » vis-à-vis de la France). Le rapport des deux est calculé par Sillage.",
    "Les actions cotées sont évaluées au prix de marché. Les actions non cotées n'ont pas de prix : les statisticiens les estiment, en général à partir de la valeur comptable ou de celle de sociétés comparables.",
    "Le total « actions et parts de fonds » additionne les actions cotées, les actions non cotées, les autres participations (par exemple les parts de sociétés qui ne sont pas des actions) et les parts de fonds d'investissement.",
    "Les revenus distribués sont les dividendes et les prélèvements des entrepreneurs sur le revenu de leur société (poste D42 des comptes nationaux).",
    "Les filiales françaises à l'étranger sont les entreprises établies hors de France que contrôle, en dernier, un groupe dont le siège est en France. On compte leur nombre, leurs emplois, leur chiffre d'affaires et leurs investissements, par pays d'établissement ; le total est la somme des filiales de l'Union européenne et de celles hors Union.",
    "Une entreprise est « sous contrôle étranger » quand l'unité qui la contrôle en dernier est établie hors de France. C'est du contrôle, pas une part de capital : le seuil habituel est plus de la moitié des droits de vote.",
]
LIMITS = [
    "Les comptes nationaux ne disent pas qui possède quelle société. Ce que détient chaque secteur (ménages, banques, assurances...) mêle des titres de sociétés françaises et étrangères : on ne peut pas en tirer « les ménages possèdent tant de la France ».",
    "Les participations croisées comptent deux fois : une société détenue par une autre société résidente figure comme émettrice et comme détentrice. Les sociétés non financières détiennent à elles seules la plus grande part des actions non cotées.",
    "Les titres détenus par des fonds établis à l'étranger comptent comme détenus par des non-résidents, même quand une partie des épargnants du fonds est française.",
    "La valeur des sociétés non cotées est estimée, pas observée. Les dernières années sont provisoires et se révisent.",
    "La part détenue par l'étranger selon Eurostat (toutes les actions cotées émises par des résidents) n'est pas celle de la Banque de France (sociétés cotées françaises, ou CAC 40) : les champs ne sont pas les mêmes.",
    "Le contrôle étranger d'Eurostat couvre l'industrie, la construction et les services marchands ; celui de l'Insee exclut aussi l'agriculture et la finance. Les pourcentages des deux ne se comparent pas à la décimale.",
    "La part des actions cotées détenue par l'étranger saute entre 2024 et 2025 (année provisoire). La Banque de France écrit (bulletin 267/4, annexe 2) qu'une amélioration de la collecte des titres relèverait de plusieurs points la part des non-résidents : le saut peut venir en partie de la mesure, pas seulement de ventes.",
    "Ce que la France contrôle à l'étranger (filiales de groupes français, jeu `fats_out_part`) et ce que l'étranger contrôle en France (`fats_ctrl`) viennent de deux enquêtes qui ne couvrent pas exactement les mêmes secteurs. Selon les notes d'Eurostat, la première compte les entreprises marchandes des sections B à N et P à S de la nomenclature d'activités ; la seconde, celles des sections B à N et P à R et des divisions S95 et S96, donc sans les organisations d'adhérents (division S94). Ni l'une ni l'autre n'écarte la finance ; les deux retirent les administrations publiques et la sécurité sociale. L'écart est faible, mais les totaux ne se comparent pas à l'unité près.",
    "Les filiales à l'étranger sont comptées là où elles sont établies, pour les groupes dont le dernier contrôleur est en France. Un pays ou une région absents d'une ligne peuvent être un secret statistique : la case reste vide, ce n'est pas zéro. Les pays n'additionnent donc pas tout à fait au total mondial. Les chiffres d'affaires et les investissements de plusieurs pays ne sont pas publiés.",
    "Le nombre total d'entreprises du contrôle étranger augmente fortement entre 2021 et 2022 : la méthode de comptage a changé. Les parts d'emplois et de valeur ajoutée sont les plus sûres.",
]


# ─── What is asked ─────────────────────────────────────────────────────────────

def fetch() -> Raw:
    raw: Raw = {}
    with _client() as c:
        for key, (dataset, params) in ASKED.items():
            print(f"  {key} ...", flush=True)
            raw[key] = fetch_eurostat(c, dataset, params)
    return raw


# ─── Reading the answers ───────────────────────────────────────────────────────

def _rows(raw: Raw, key: str) -> list[dict]:
    return list(jsonstat_rows(json.loads(raw[key].body)))


def _num(v) -> float | None:
    return None if v is None else float(v)


def _pct(a: float | None, b: float | None) -> float | None:
    return None if a is None or not b else round(a / b * 100, 2)


def _years(rows: list[dict]) -> list[int]:
    return sorted({int(r["time"]) for r in rows if re.fullmatch(r"\d{4}", r["time"])})


def _need(label: str, value, year: int):
    """A figure the page cannot do without: a missing one is a changed source, and the run stops."""
    if value is None:
        raise RuntimeError(f"{label} : valeur absente en {year} : la forme du jeu a changé")
    return value


def balance_sheet(raw: Raw) -> dict:
    t: dict[tuple[str, str, str, int], tuple[float, str | None]] = {}
    for r in _rows(raw, "es-bilans"):
        if r["value"] is not None:
            t[(r["sector"], r["finpos"], r["na_item"], int(r["time"]))] = (float(r["value"]), r["status"])
    years = sorted({y for (s, f, i, y) in t if s == "S1" and f == "LIAB" and i == "F5"})
    if len(years) < 5:
        raise RuntimeError(f"nasa_10_f_bs : {len(years)} années seulement pour le total des titres émis")

    def amounts(sector: str, finpos: str, year: int) -> dict:
        return {k: (t[(sector, finpos, code, year)][0] if (sector, finpos, code, year) in t else None) for k, code in ITEMS.items()}

    issued, holdings, issuers = [], [], []
    for y in years:
        iss, abroad, foreign = amounts("S1", "LIAB", y), amounts("S2", "ASS", y), amounts("S2", "LIAB", y)
        for label, a in (("S1 passif", iss), ("S2 actif", abroad), ("S2 passif", foreign)):
            _need(f"nasa_10_f_bs {label} F5", a["total"], y)
        issued.append({"year": y, "provisional": t[("S1", "LIAB", "F5", y)][1] == "p", "issued": iss, "heldAbroad": abroad,
                       "issuedAbroad": foreign, "shareAbroad": {k: _pct(abroad[k], iss[k]) for k in ITEMS}})
        for sector in [*RESIDENTS, *FINANCE_PARTS, "S2"]:
            holdings.append({"year": y, "sector": sector, "label": SECTORS[sector], "amounts": amounts(sector, "ASS", y)})
        for sector in ("S11", "S12", "S13"):
            issuers.append({"year": y, "sector": sector, "label": SECTORS[sector], "amounts": amounts(sector, "LIAB", y)})
    return {"issued": issued, "holdings": holdings, "issuers": issuers}


def dividends(raw: Raw) -> list[dict]:
    t: dict[tuple[str, str, int], tuple[float, str | None]] = {}
    for r in _rows(raw, "es-dividendes"):
        if r["value"] is not None and r["na_item"] == "D42":
            t[(r["sector"], r["direct"], int(r["time"]))] = (float(r["value"]), r["status"])
    years = sorted({y for (s, d, y) in t if s == "S1" and d == "PAID"})
    if len(years) < 5:
        raise RuntimeError(f"nasa_10_nf_tr : {len(years)} années seulement de dividendes versés")
    out = []
    for y in years:
        g = lambda s, d: t[(s, d, y)][0] if (s, d, y) in t else None  # noqa: E731
        paid, abroad = _need("D42 versés S1", g("S1", "PAID"), y), _need("D42 reçus S2", g("S2", "RECV"), y)
        got = _need("D42 payés par S2", g("S2", "PAID"), y)
        out.append({"year": y, "provisional": t[("S1", "PAID", y)][1] == "p", "paidByResidents": paid, "receivedByResidents": g("S1", "RECV"),
                    "paidAbroad": abroad, "receivedFromAbroad": got, "households": g("S14", "RECV"), "nonFinancial": g("S11", "RECV"),
                    "financial": g("S12", "RECV"), "government": g("S13", "RECV"), "shareAbroad": _pct(abroad, paid), "net": round(got - abroad, 2)})
    return out


def _group(t: dict, code: str, label: str, year: int) -> dict:
    return {"code": code, "label": label, **{k: _num(t.get((i, code, year))) for k, i in INDICATORS.items()}}


def control(raw: Raw) -> dict:
    t: dict[tuple[str, str, int], float] = {}
    for r in _rows(raw, "es-controle"):
        if r["value"] is not None:
            t[(r["indic_sbs"], r["c_ctrl"], int(r["time"]))] = float(r["value"])
    years = sorted({y for (i, c, y) in t if i == "EMP_NR" and c == "WORLD"})
    if len(years) < 3:
        raise RuntimeError(f"fats_ctrl : {len(years)} années seulement pour le total mondial")
    out = []
    for y in years:
        grp = lambda code, label: _group(t, code, label, y)  # noqa: E731
        world, dom = grp("WORLD", "Toutes les entreprises"), grp("DOM", "Contrôle français")
        intra, extra = grp("INT_EU27_2020", "Contrôle d'un pays de l'Union européenne"), grp("EXT_EU27_2020", "Contrôle d'un pays hors Union européenne")
        for k in INDICATORS:
            _need(f"fats_ctrl {k}", world[k], y)
        foreign = {"code": "FOREIGN", "label": "Contrôle étranger",
                   **{k: (None if intra[k] is None or extra[k] is None else round(intra[k] + extra[k], 2)) for k in INDICATORS}}
        out.append({"year": y, "world": world, "domestic": dom, "foreign": foreign, "intraEu": intra, "extraEu": extra,
                    "shareEnterprises": _pct(foreign["enterprises"], world["enterprises"]), "shareEmployed": _pct(foreign["employed"], world["employed"]),
                    "shareValueAdded": _pct(foreign["valueAdded"], world["valueAdded"]), "shareTurnover": _pct(foreign["turnover"], world["turnover"])})
    last = years[-1]
    codes = {c for (i, c, y) in t if i == "EMP_NR" and y == last and re.fullmatch(r"[A-Z]{2}|CN_X_HK", c) and c != "FR"}
    ranked = sorted(codes, key=lambda c: (-t[("EMP_NR", c, last)], c))[:TOP_COUNTRIES]
    unknown = [c for c in ranked if c not in COUNTRIES]
    if unknown:
        raise RuntimeError(f"fats_ctrl : pays sans nom en français : {unknown}")
    return {"years": out, "countries": [_group(t, c, COUNTRIES[c], last) for c in ranked], "countriesYear": last}


def _abroad_group(t: dict, code: str, label: str, year: int) -> dict:
    return {"code": code, "label": label, **{k: _num(t.get((i, code, year))) for k, i in ABROAD_INDICATORS.items()}}


def control_abroad(raw: Raw, control_countries: list[str], until: int) -> dict:
    """What the groups headquartered in France control abroad (fats_out_part). A secret value is absent from the answer: it stays null.
    This survey comes out a few weeks before the other one: a year `control` does not have yet waits (`until`), the page goes on."""
    t: dict[tuple[str, str, int], float] = {}
    for r in _rows(raw, "es-ailleurs"):
        if r["nace_r2"] != ABROAD_NACE:
            raise RuntimeError(f"fats_out_part : secteur {r['nace_r2']} au lieu de {ABROAD_NACE} : la forme du jeu a changé")
        if r["value"] is not None:
            t[(r["indic_sbs"], r["partner"], int(r["time"]))] = float(r["value"])
    years = sorted({y for (i, c, y) in t if i == "EMP_NR" and c == "WRL_REST" and y <= until})
    if len(years) < MIN_ABROAD_YEARS:
        raise RuntimeError(f"fats_out_part : {len(years)} années seulement pour le total mondial")
    out = []
    for y in years:
        grp = lambda code, label: _abroad_group(t, code, label, y)  # noqa: E731
        world, intra, extra = (grp("WRL_REST", "Toutes les filiales à l'étranger"), grp("INT_EU27_2020", "Filiales dans l'Union européenne"),
                               grp("EXT_EU27_2020", "Filiales hors Union européenne"))
        for k in ("enterprises", "employed"):
            _need(f"fats_out_part {k}", world[k], y)
        out.append({"year": y, "world": world, "intraEu": intra, "extraEu": extra})
    last = years[-1]
    # real countries only: two letters (or China without Hong Kong); regions, offshore centres and totals are left out
    codes = {c for (i, c, y) in t if i == "EMP_NR" and y == last and re.fullmatch(r"[A-Z]{2}|CN_X_HK", c) and c != "FR"}
    top = sorted(codes, key=lambda c: (-t[("EMP_NR", c, last)], c))[:TOP_ABROAD]
    chosen = list(dict.fromkeys([*control_countries, *top]))
    unknown = [c for c in chosen if c not in COUNTRIES]
    if unknown:
        raise RuntimeError(f"fats_out_part : pays sans nom en français : {unknown}")
    rows = [_abroad_group(t, c, COUNTRIES[c], last) for c in chosen]
    rows.sort(key=lambda g: (g["employed"] is None, -(g["employed"] or 0), g["code"]))
    return {"years": out, "countries": rows, "countriesYear": last}


# ─── The hand-read figures ─────────────────────────────────────────────────────

REF_KEYS = ["id", "label", "value", "unit", "period", "publisher", "document", "url", "page", "published", "licence", "note"]


def read_curated(path: Path | None = None) -> dict:
    doc = yaml.safe_load((path or CURATED).read_text())
    refs = []
    for r in doc["references"]:
        if set(r) != set(REF_KEYS):
            raise ValueError(f"référence {r.get('id')} : champs {sorted(set(r) ^ set(REF_KEYS))} en trop ou manquants")
        refs.append({**r, "value": float(r["value"]), "published": str(r["published"]), "period": str(r["period"])})
    series = [{"year": int(y), "value": float(v)} for y, v in sorted(doc["serie_cac40"]["valeurs"].items())]
    return {"references": refs, "cac40Series": series, "missing": [{"id": x["id"], "label": x["label"], "reason": x["raison"]} for x in doc["manques"]],
            "cac40Source": doc["serie_cac40"]["source"]}


# ─── The page ──────────────────────────────────────────────────────────────────

def derive(raw: Raw, curated: dict | None = None, generated_at: str | None = None, fetched_at: str | None = None) -> bytes:
    stamp = generated_at or now_iso()
    fetched = (fetched_at or stamp)[:10]
    curated = curated or read_curated()
    bs = balance_sheet(raw)
    ctrl = control(raw)
    abroad = control_abroad(raw, [c["code"] for c in ctrl["countries"]], ctrl["years"][-1]["year"])
    divs = dividends(raw)
    sources = [{"id": f"possede-{k}", "label": SOURCES[k][0], "publisher": "Eurostat", "url": SOURCES[k][1], "licence": "CC BY 4.0",
                "date": raw[k].date, "fetchedAt": fetched} for k in ASKED]
    for r in curated["references"]:
        if not any(s["url"] == r["url"] for s in sources):
            sources.append({"id": f"possede-{r['publisher'].lower().replace(' ', '-')}-{len(sources)}", "label": r["document"],
                            "publisher": r["publisher"], "url": r["url"], "licence": r["licence"], "date": r["published"], "fetchedAt": curated_day()})
    doc = {
        "version": m.POSSEDE_VERSION, "generatedAt": stamp, "sources": sources, **bs, "dividends": divs, "control": ctrl, "controlAbroad": abroad,
        "references": curated["references"], "cac40Series": curated["cac40Series"], "missing": curated["missing"],
        "coverage": {"sources": len(sources), "years": len(bs["issued"]), "holdings": len(bs["holdings"]),
                     "references": len(curated["references"]), "missing": len(curated["missing"])},
        "methods": METHODS, "limits": LIMITS,
    }
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()


def curated_day() -> str:
    return str(yaml.safe_load(CURATED.read_text())["lu_le"])


# ─── Checks ────────────────────────────────────────────────────────────────────

def _close(a: float | None, b: float | None, tol: float = IDENTITY_TOLERANCE) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol * max(abs(a), abs(b), 1.0)


def ps_name(code: str) -> str:
    return COUNTRIES.get(code, "")


def verify(body: bytes, today: dt.date | None = None) -> list[Result]:
    today = today or dt.date.today()
    out: list[Result] = [("possede:taille", len(body) <= MAX_BYTES, f"{len(body)} octets")]
    try:
        page = m.PossedeFile.model_validate(json.loads(body))
    except ValueError as exc:
        return [*out, ("possede:contrat", False, str(exc)[:300])]
    out.append(("possede:contrat", page.version == m.POSSEDE_VERSION, f"contract/possede.ts v{m.POSSEDE_VERSION}"))
    p: dict[str, list[str]] = {k: [] for k in ("années", "plage", "somme", "détenteurs", "dividendes", "contrôle", "ailleurs", "fraîcheur", "références")}
    # years: complete, one by one
    for name, ys in (("titres", [r.year for r in page.issued]), ("dividendes", [r.year for r in page.dividends]),
                     ("contrôle", [r.year for r in page.control.years])):
        if ys != list(range(ys[0], ys[-1] + 1)):
            p["années"].append(name)
    for name, last, lag in (("titres", page.issued[-1].year, LAG["bilans"]), ("dividendes", page.dividends[-1].year, LAG["dividendes"]),
                            ("contrôle", page.control.years[-1].year, LAG["controle"])):
        if today.year - last > lag:
            p["fraîcheur"].append(f"{name} : dernière année {last}")
    by_year: dict[int, dict[str, m.PossedeHolding]] = {}
    for h in page.holdings:
        by_year.setdefault(h.year, {})[h.sector] = h
    for r in page.issued:
        a = r.issued
        for label, ins in (("émis", r.issued), ("détenu par l'étranger", r.heldAbroad), ("émis à l'étranger", r.issuedAbroad)):
            parts = [ins.listed, ins.unlisted, ins.otherEquity, ins.fundUnits]
            if ins.total is None or any(v is None for v in parts) or not _close(ins.total, sum(parts)):
                p["somme"].append(f"{r.year} {label} : {ins.total} ≠ {sum(v or 0 for v in parts)}")
            for k in ITEMS:
                v = getattr(ins, k)
                if v is not None and v < 0:
                    p["plage"].append(f"{r.year} {label} {k} : {v}")
        for k in ITEMS:
            s, i, h = getattr(r.shareAbroad, k), getattr(a, k), getattr(r.heldAbroad, k)
            if s is not None and not 0 <= s <= 100:
                p["plage"].append(f"{r.year} part détenue par l'étranger {k} : {s}")
            if h is not None and i and h > i * 1.0001:
                p["plage"].append(f"{r.year} {k} : l'étranger détient plus que ce qui est émis")
        sec = by_year.get(r.year, {})
        # who holds: the four resident sectors and the rest of the world hold all that exists, French and foreign
        total_held = sum(sec[s].amounts.total or 0 for s in RESIDENTS) + (sec["S2"].amounts.total or 0)
        total_exist = a.total + (r.issuedAbroad.total or 0)
        if not _close(total_held, total_exist):
            p["détenteurs"].append(f"{r.year} : détenteurs {total_held:.0f} ≠ titres existants {total_exist:.0f}")
        if not _close(sec["S12"].amounts.total, sum(sec[s].amounts.total or 0 for s in FINANCE_PARTS)):
            p["détenteurs"].append(f"{r.year} : les parts du secteur financier ne font pas son total")
        if not _close(sec["S2"].amounts.total, r.heldAbroad.total):
            p["détenteurs"].append(f"{r.year} : actif du reste du monde ≠ part détenue par l'étranger")
    for d in page.dividends:
        if d.receivedByResidents is None or not _close(d.receivedByResidents, d.paidByResidents - d.paidAbroad + d.receivedFromAbroad):
            p["dividendes"].append(f"{d.year} : reçus {d.receivedByResidents} ≠ versés − sortis + entrés")
        parts = [d.households, d.nonFinancial, d.financial, d.government]
        if None not in parts and not _close(sum(parts), d.receivedByResidents):
            p["dividendes"].append(f"{d.year} : les secteurs ne font pas le total reçu")
        if d.shareAbroad is None or not 0 <= d.shareAbroad <= 100 or d.paidAbroad > d.paidByResidents:
            p["plage"].append(f"{d.year} dividendes vers l'étranger hors plage")
    for y in page.control.years:
        for k in ("enterprises", "employed", "valueAdded", "turnover"):
            w, d, f = (getattr(g, k) for g in (y.world, y.domestic, y.foreign))
            if None in (w, d, f) or not _close(w, d + f, 0.005):
                p["contrôle"].append(f"{y.year} {k} : monde {w} ≠ français {d} + étranger {f}")
        if y.shareEmployed is None or not MIN_CONTROL_SHARE <= y.shareEmployed <= MAX_CONTROL_SHARE:
            p["plage"].append(f"{y.year} emplois sous contrôle étranger : {y.shareEmployed} %")
    if len(page.control.countries) != TOP_COUNTRIES or [c.employed for c in page.control.countries] != sorted((c.employed or 0 for c in page.control.countries), reverse=True) \
            or page.control.countriesYear != page.control.years[-1].year:
        p["contrôle"].append("pays : douze, du plus au moins d'emplois, pour la dernière année")
    ab = page.controlAbroad  # optional: the file published before this field existed has none
    if ab is not None:
        ys = [y.year for y in ab.years]
        if len(ys) < MIN_ABROAD_YEARS or ys != list(range(ys[0], ys[-1] + 1)):
            p["années"].append("filiales à l'étranger")
        if not 0 <= page.control.years[-1].year - ys[-1] <= 1 or ab.countriesYear != ys[-1]:
            p["ailleurs"].append(f"dernière année {ys[-1]} ≠ celle du contrôle étranger {page.control.years[-1].year}")
        if today.year - ys[-1] > LAG["ailleurs"]:
            p["fraîcheur"].append(f"filiales à l'étranger : dernière année {ys[-1]}")
        for y in ab.years:
            for k in ABROAD_INDICATORS:
                w, i, e = (getattr(g, k) for g in (y.world, y.intraEu, y.extraEu))
                if k in ("enterprises", "employed") and w is None:
                    p["ailleurs"].append(f"{y.year} {k} : total absent")
                elif None in (w, i, e):
                    if w is not None and i is None and e is None:
                        p["ailleurs"].append(f"{y.year} {k} : ni l'Union ni le hors Union")
                elif not _close(w, i + e, 0.005):
                    p["ailleurs"].append(f"{y.year} {k} : total {w} ≠ Union {i} + hors Union {e}")
                if any(v is not None and v < 0 for v in (w, i, e)):
                    p["plage"].append(f"{y.year} filiales à l'étranger {k} négatif")
        for a, b in zip(ab.years, ab.years[1:]):
            for k in ("enterprises", "employed"):
                x, z = getattr(a.world, k), getattr(b.world, k)
                if x and z is not None and z < x * (1 - MAX_ABROAD_DROP):
                    p["ailleurs"].append(f"{b.year} {k} : chute de {x:.0f} à {z:.0f}")
        emp = [c.employed for c in ab.countries]
        codes = [c.code for c in ab.countries]
        if len(set(codes)) != len(codes) or not set(c.code for c in page.control.countries) <= set(codes) or len(codes) < TOP_ABROAD \
                or [e is None for e in emp] != sorted(e is None for e in emp) or [e for e in emp if e is not None] != sorted((e for e in emp if e is not None), reverse=True):
            p["ailleurs"].append("pays : ceux du contrôle étranger et les quinze premiers, du plus au moins d'emplois, sans doublon")
        if any(not re.fullmatch(r"[A-Z]{2}|CN_X_HK", c) or c == "FR" for c in codes) or any(c.label != ps_name(c.code) for c in ab.countries):
            p["ailleurs"].append("pays : un regroupement (région, centres offshore) ou un nom différent de celui du contrôle")
        if sum(e or 0 for e in emp) > (ab.years[-1].world.employed or 0) * 1.001:
            p["ailleurs"].append("pays : plus d'emplois que le total")
        for c in ab.countries:
            if any(v is not None and v < 0 for v in (c.enterprises, c.employed, c.turnover, c.investment)):
                p["plage"].append(f"{c.code} filiales négatif")
    ref = {r.id: r for r in page.references}
    for r in page.references:
        if not (r.url.startswith("https://") and r.page and r.licence and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", r.published) and math.isfinite(r.value)):
            p["références"].append(r.id)
    cac = {pt.year: pt.value for pt in page.cac40Series}
    if "cac40-non-residents" not in ref or cac.get(2025) != ref["cac40-non-residents"].value or sorted(cac) != list(range(min(cac), max(cac) + 1)):
        p["références"].append("série du CAC 40 ≠ chiffre publié")
    texts = [*page.methods, *page.limits, *(r.label for r in page.references), *(r.note for r in page.references),
             *(g.label for y in page.control.years for g in (y.world, y.domestic, y.foreign)),
             *((g.label for y in ab.years for g in (y.world, y.intraEu, y.extraEu)) if ab else ()), *((c.label for c in ab.countries) if ab else ()), *(x.reason for x in page.missing)]
    bad = [t for t in texts if FORBIDDEN_WORDS.search(t)]
    for name, label in (("années", "séries entières, sans année sautée"), ("plage", "valeurs dans la plage possible"),
                        ("somme", "les genres de titres font le total"), ("détenteurs", "les détenteurs font le total des titres existants"),
                        ("dividendes", "les dividendes bouclent : reçus = versés − sortis + entrés"), ("contrôle", "monde = français + étranger"),
                        ("ailleurs", "filiales à l'étranger : total = Union + hors Union, même année que le contrôle étranger, sans chute brutale"),
                        ("fraîcheur", "dernière année assez récente"), ("références", "chaque chiffre lu à la main a sa source, sa page et sa date")):
        out.append((f"possede:{name}", not p[name], label if not p[name] else "; ".join(p[name][:4])))
    out.append(("possede:vocabulaire", not bad, "vocabulaire factuel" if not bad else f"mot interdit : {bad[:2]}"))
    c = page.coverage
    out.append(("possede:couverture", c.sources == len(page.sources) and c.years == len(page.issued) and c.holdings == len(page.holdings)
                and c.references == len(page.references) and c.missing == len(page.missing), f"{c.years} années, {c.references} chiffres lus à la main"))
    return out


# ─── Run ───────────────────────────────────────────────────────────────────────

def run(dest: Path | None = None, offline: bool = False, today: dt.date | None = None) -> list[Result]:
    """Ask the sources (or read the newest snapshot), derive, check, and write only if every check passes."""
    today = today or dt.date.today()
    try:
        if offline:
            folder = newest(SNAP)
        else:
            folder = save(fetch(), today.isoformat(), SNAP)
        raw = load(folder)
        fetched_at = json.loads((folder / "index.json").read_text())["fetchedAt"]
        body = derive(raw, fetched_at=fetched_at)
    except (OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError, yaml.YAMLError) as exc:
        return [("possede:lecture", False, f"{type(exc).__name__} : {str(exc)[:300]}")]
    results = verify(body, today)
    if all(ok for _, ok, _ in results):
        path = dest or FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return results
