"""`sillage avis`: link a public contract (DECP) to the official award notice that announces it.

The raw DECP file carries no notice URL and no notice id (0 of 2.16 M rows). The notices come from the BOAMP open data
(`boamp-datadila.opendatasoft.com`, dataset `boamp`, Licence Ouverte, DILA / Premier ministre), award notices only
(`nature = ATTRIBUTION`). They are fetched BY PERIOD (one export per month, streamed, reduced on the fly, only the reduced
rows kept in `data/cache/avis/notices/<month>.jsonl.gz`), then matched offline. A link is made only on strong keys:

1. the same buyer, in this order of trust: the buyer SIRET found at the BUYER's place in the notice (FNS: `organisme`;
   eForms: the organisation named by `ContractingParty`; never a winner's or a court's number) equal to the DECP buyer
   SIRET; the same SIREN with another establishment, accepted only when company, amount AND object all agree; the exact
   normalised name, only for a notice that carries no buyer number (MAPA, DSP, some FNS);
2. AND a publication date within 60 days of the notification date (a condition, never one of the keys);
3. AND at least two of: the same awarded company (exact normalised name, SIREN/SIRET, or the name inside the notice text);
   the same amount within 1 % (contract of 1,000 euros or more); matching object words (3 shared words of 4+ letters,
   at least 75 % of the shorter object's words).

Lots: when the notice has lots, the link is kept only with `matchedOn` carrying `lot` (the row's company AND amount belong
to one winning lot of the notice) or `notice` (it is the notice of the whole procedure, not of this lot: the site writes
"avis du marché"). Several notices passing with the same strength make the contract ambiguous: no link.

Output `out/avis/index.json`: `{"decp:<id>:<buyer siret>": {url, source, matchedOn}}`. Optional collector (the build never
needs it), polite (one request per month slice, a pause between slices, the quota is read), resumable per slice.
"""

from __future__ import annotations

import datetime as dt
import gzip
import html
import json
import re
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from .config import CACHE, OUT, WAREHOUSE, connect
from .snapshot import client, now_iso

METHOD_VERSION = 3  # a slice reduced by another version is fetched again
SOURCE = "boamp"
FILE = OUT / "avis" / "index.json"
CACHE_DIR = CACHE / "avis"
EXPORT = "https://boamp-datadila.opendatasoft.com/api/explore/v2.1/catalog/datasets/boamp/exports/jsonl"
FIELDS = "idweb,nomacheteur,titulaire,objet,dateparution,url_avis,donnees"
FIRST_DAY = dt.date(2023, 11, 1)  # two months before the first DECP notification of the window (2024-01-01)
PAUSE = 2.0  # seconds between two slices
MAX_CACHE_BYTES = 300 * 1024 * 1024
REFRESH_DAYS = 7  # a month still open (or just closed) is fetched again when its copy is older than this
DATE_WINDOW_DAYS = 60
AMOUNT_TOLERANCE = 0.01
AMOUNT_MIN = 1000.0
SHOWN_PER_COMPANY = 20
QUOTA_FLOOR = 100

_LEGAL = {"SAS", "SASU", "SARL", "EURL", "SA", "SNC", "SCOP", "SCA", "SCI", "SELARL", "SELAS", "GIE", "SEM", "SPL", "SOCIETE",
          "ETABLISSEMENTS", "ETS", "STE", "GROUPE", "FRANCE"}
_STOP = {"POUR", "AVEC", "DANS", "DES", "LES", "DU", "DE", "LA", "LE", "ET", "AUX", "SUR", "PAR", "UNE", "UN", "EN", "AU",
         "LOT", "MARCHE", "MARCHES", "TRAVAUX", "SERVICE", "SERVICES", "FOURNITURE", "FOURNITURES", "PRESTATION",
         "PRESTATIONS", "ACCORD", "CADRE", "RELATIF", "RELATIVE", "AVIS", "ATTRIBUTION", "COMMUNE", "VILLE", "ANNEE",
         "MISE", "OEUVRE", "REALISATION", "PROCEDURE", "ADAPTEE", "OBJET", "CONCERNANT", "DEPARTEMENT", "MARCHEES"}
_AMOUNT_KEY = re.compile(r"(montant|amount|valeur|prix|total|cout|value|payable)", re.I)
_DIGITS = re.compile(r"^\d{9}(\d{5})?$")
_MONEY = re.compile(r"(\d[\d\u00a0 .]*(?:,\d{1,2})?)\s*(?:€|euros?\b|eur\b)", re.I)
_LOT_WORD = re.compile(r"\blots?\b", re.I)


def norm(text: str | None) -> str:
    """Upper case, no accent, letters and digits only, one space between words; HTML entities and (...) notes dropped."""
    if not text:
        return ""
    text = re.sub(r"\([^)]*\)", " ", html.unescape(text))
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().upper()
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", s).split())


def company_key(text: str | None) -> str:
    return " ".join(t for t in norm(text).split() if t not in _LEGAL)


def words(text: str | None) -> set[str]:
    return {t for t in norm(text).split() if len(t) >= 4 and t not in _STOP and not t.isdigit()}


def luhn(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def valid_siret(number: str | None) -> bool:
    return bool(number) and len(number) == 14 and number.isdigit() and luhn(number)


@dataclass
class Contract:
    id: str
    buyer_siret: str
    buyer_name: str
    objets: list[str] = field(default_factory=list)  # one DECP id can carry several lots, hence several objects
    notified: dt.date | None = None
    montants: list[float] = field(default_factory=list)
    titulaires: list[tuple[str, str]] = field(default_factory=list)  # (titulaire id, name)

    @property
    def key(self) -> str:
        return f"decp:{self.id}:{self.buyer_siret}"


# ---- reducing a notice ---------------------------------------------------------------------------------------------------


def _list(x) -> list:
    return x if isinstance(x, list) else [] if x is None else [x]


def _one(x) -> dict:
    x = x[0] if isinstance(x, list) and x else x
    return x if isinstance(x, dict) else {}


def _txt(x) -> str:
    if isinstance(x, dict):
        x = x.get("#text", "")
    return str(x) if x is not None else ""


def _num(x) -> float | None:
    try:
        return float(_txt(x).replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def money_in_text(text: str) -> list[float]:
    out = []
    for m in _MONEY.finditer(text):
        raw = re.sub(r"[\s\u00a0]", "", m.group(1))
        if "," in raw:
            raw = raw.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
            raw = raw.replace(".", "")
        try:
            out.append(float(raw))
        except ValueError:
            pass
    return out


def _eforms(doc: dict) -> tuple[list[str], list[dict], int]:
    """(buyer SIRETs, winning lots [{names, ids, amount}], number of lots) of an eForms contract award notice."""
    notice = next(iter(doc.get("EFORMS", {}).values()), None)
    if not isinstance(notice, dict):
        return [], [], 0
    try:
        ext = notice["ext:UBLExtensions"]["ext:UBLExtension"]["ext:ExtensionContent"]["efext:EformsExtension"]
    except (KeyError, TypeError):
        return [], [], 0
    orgs: dict[str, tuple[str, str]] = {}
    for o in map(_one, _list(_one(ext.get("efac:Organizations")).get("efac:Organization"))):
        c = _one(o.get("efac:Company"))
        oid = _txt(_one(c.get("cac:PartyIdentification")).get("cbc:ID"))
        orgs[oid] = (_txt(_one(c.get("cac:PartyName")).get("cbc:Name")),
                     _txt(_one(c.get("cac:PartyLegalEntity")).get("cbc:CompanyID")))
    buyers = []
    for cp in map(_one, _list(notice.get("cac:ContractingParty"))):
        oid = _txt(_one(_one(cp.get("cac:Party")).get("cac:PartyIdentification")).get("cbc:ID"))
        if oid in orgs and valid_siret(orgs[oid][1].replace(" ", "")):
            buyers.append(orgs[oid][1].replace(" ", ""))
    res = ext.get("efac:NoticeResult") or {}
    tenders = {_txt(t.get("cbc:ID")): t for t in _list(res.get("efac:LotTender"))}
    parties = {}
    for p in _list(res.get("efac:TenderingParty")):
        parties[_txt(p.get("cbc:ID"))] = [_txt(t.get("cbc:ID")) for t in _list(p.get("efac:Tenderer"))]
    lots = set()
    winners = []
    for r in _list(res.get("efac:LotResult")):
        for tl in _list(r.get("efac:TenderLot")):
            lots.add(_txt(tl.get("cbc:ID")))
        if _txt(r.get("cbc:TenderResultCode")) != "selec-w":
            continue
        for lt in _list(r.get("efac:LotTender")):
            t = tenders.get(_txt(lt.get("cbc:ID")))
            if not t:
                continue
            amount = _num(((t.get("cac:LegalMonetaryTotal") or {}).get("cbc:PayableAmount")))
            tp = _txt((t.get("efac:TenderingParty") or {}).get("cbc:ID"))
            members = [orgs.get(o, ("", "")) for o in parties.get(tp, [])]
            winners.append({"names": sorted({company_key(n) for n, _ in members if company_key(n)}),
                            "ids": sorted({i.replace(" ", "") for _, i in members if _DIGITS.match(i.replace(" ", ""))}),
                            "amount": amount})
    return buyers, winners[:100], len({x for x in lots if x})


def _simple(doc: dict) -> list[str]:
    """Buyer SIRET of the French national forms (FNS, MAPA, DSP): `organisme.codeIdentificationNational`."""
    top = next(iter(doc.values()), None)
    org = (top or {}).get("organisme") if isinstance(top, dict) else None
    code = re.sub(r"\s", "", _txt((org or {}).get("codeIdentificationNational")))
    return [code] if valid_siret(code) else []


def reduce_notice(rec: dict, donnees: str | None = None) -> dict:
    """Keep only what the matching reads. `donnees` defaults to the record's own."""
    donnees = donnees if donnees is not None else rec.get("donnees")
    leaves: set[str] = set()
    amounts: list[float] = []
    ids: set[str] = set()
    texts: list[str] = []
    buyers: list[str] = []
    lots: list[dict] = []
    n_lots = 0

    def walk(v, key: str = "") -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, key if k == "#text" else k)  # eForms: {"cbc:PayableAmount": {"@currencyID": "EUR", "#text": "55000"}}
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            if _AMOUNT_KEY.search(key):
                amounts.append(float(v))
        elif isinstance(v, str):
            s = v.strip()
            digits = re.sub(r"\s", "", s)
            if _DIGITS.match(digits):
                ids.add(digits)
            elif _AMOUNT_KEY.search(key) and re.fullmatch(r"\d+(?:[ \u00a0]?\d{3})*(?:[.,]\d+)?", s):
                amounts.append(float(re.sub(r"[ \u00a0]", "", s).replace(",", ".")))
            elif 4 <= len(s) <= 60:
                n = company_key(s)
                if n:
                    leaves.add(n)
            elif len(s) > 60 and len(texts) < 4:  # French national forms: winner and price are free text
                texts.append(norm(s)[:2500])
                amounts.extend(money_in_text(s))

    if donnees:
        try:
            doc = json.loads(donnees)
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            walk(doc)
            try:
                if "EFORMS" in doc:
                    buyers, lots, n_lots = _eforms(doc)
                else:
                    buyers = _simple(doc)
            except (AttributeError, TypeError, KeyError):  # a form variant we do not know: no buyer number, name fallback
                buyers, lots, n_lots = [], [], 0
    names = {company_key(t) for t in rec.get("titulaire") or [] if t}
    return {
        "idweb": rec["idweb"], "url": rec.get("url_avis") or f"https://www.boamp.fr/pages/avis/?q=idweb:{rec['idweb']}",
        "buyer": rec.get("nomacheteur") or "", "buyerIds": sorted(set(buyers)), "objet": rec.get("objet") or "",
        "date": rec.get("dateparution"), "names": sorted((names | leaves) - {""})[:300],
        "amounts": sorted(set(amounts))[:100], "ids": sorted(ids)[:100], "text": " | ".join(texts),
        "lots": lots, "nLots": n_lots,
    }


# ---- matching ------------------------------------------------------------------------------------------------------------


def _company(c: Contract, n: dict) -> bool:
    names = set(n["names"])
    ids = set(n["ids"])
    text = f" {n.get('text', '')} "
    for tid, name in c.titulaires:
        k = company_key(name)
        siren = (tid or "")[:9]
        if len(k) >= 4 and (k in names or (len(k) >= 6 and f" {k} " in text)):
            return True
        if len(siren) == 9 and siren.isdigit() and (siren in ids or any(i.startswith(siren) for i in ids if len(i) == 14)):
            return True
    return False


def _amount(c: Contract, n: dict) -> bool:
    return any(a and a >= AMOUNT_MIN and any(abs(a - b) <= AMOUNT_TOLERANCE * max(a, b) for b in n["amounts"])
               for a in c.montants)


def _same_lot(c: Contract, lot: dict) -> bool:
    """The row's company AND amount belong to one winning lot of the notice."""
    if not lot["amount"]:
        return False
    for tid, name in c.titulaires:
        k, siren = company_key(name), (tid or "")[:9]
        if (k and k in lot["names"]) or (siren.isdigit() and len(siren) == 9 and any(i.startswith(siren) for i in lot["ids"])):
            if any(a and abs(a - lot["amount"]) <= AMOUNT_TOLERANCE * max(a, lot["amount"]) for a in c.montants):
                return True
    return False


def keys_matching(c: Contract, n: dict) -> list[str]:
    """The keys, among company / amount / date / object, on which the contract and the notice agree."""
    got: list[str] = []
    if _company(c, n):
        got.append("company")
    if _amount(c, n):
        got.append("amount")
    if c.notified and n["date"] and abs((dt.date.fromisoformat(n["date"][:10]) - c.notified).days) <= DATE_WINDOW_DAYS:
        got.append("date")
    b = words(n["objet"])
    for objet in c.objets:
        a = words(objet)
        if a and b and len(a & b) >= 3 and len(a & b) / min(len(a), len(b)) >= 0.75:
            got.append("object")
            break
    return got


def buyer_match(c: Contract, n: dict) -> str | None:
    """`buyer-siret`, `buyer-siren` or `buyer-name`; None when the notice is not the buyer's."""
    ids = n["buyerIds"]
    if ids:
        if c.buyer_siret in ids:
            return "buyer-siret"
        if any(i[:9] == c.buyer_siret[:9] for i in ids):
            return "buyer-siren"
        return None  # the notice names another buyer by number: an equal name does not rescue it
    return "buyer-name" if norm(c.buyer_name) and norm(n["buyer"]) == norm(c.buyer_name) else None


def _whole_notice(c: Contract, n: dict, lot_confirmed: bool) -> bool:
    """True when the notice has several lots (or the contract says it is one) and the lot is not confirmed."""
    if lot_confirmed:
        return False
    if n["nLots"] > 1 or len(n["lots"]) > 1:
        return True
    return n["nLots"] == 0 and any(_LOT_WORD.search(o) for o in c.objets)  # no lot structure: only the contract says "lot"


def choose(c: Contract, notices: Iterable[dict]) -> dict | None:
    """The one notice that passes buyer, date and two keys, strictly better than any other; else None."""
    scored = []
    for n in notices:
        who = buyer_match(c, n)
        if not who:
            continue
        got = keys_matching(c, n)
        strong = [k for k in got if k != "date"]
        if "date" not in got or len(strong) < 2:
            continue
        if who == "buyer-siren" and len(strong) < 3:
            continue  # another establishment: only when company, amount and object all agree
        lot = any(_same_lot(c, x) for x in n["lots"])
        rank = len(strong) + (1 if lot else 0)
        scored.append(((rank, who == "buyer-siret"), n["idweb"], n, who, got, lot))
    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0][0], -t[0][1], t[1]))
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None  # two notices as good as each other: ambiguous
    _, _, n, who, got, lot = scored[0]
    on = [who, *got]
    if lot:
        on.append("lot")
    elif _whole_notice(c, n, lot):
        on.insert(0, "notice")
    return {"url": n["url"], "source": SOURCE, "matchedOn": on}


class Index:
    """The reduced notices, by buyer SIRET, SIREN and (only for the notices without a buyer number) normalised name."""

    def __init__(self, notices: Iterable[dict]):
        self.by_siret: dict[str, list[dict]] = defaultdict(list)
        self.by_siren: dict[str, list[dict]] = defaultdict(list)
        self.by_name: dict[str, list[dict]] = defaultdict(list)
        self.count = 0
        for n in notices:
            self.count += 1
            for i in n["buyerIds"]:
                self.by_siret[i].append(n)
                self.by_siren[i[:9]].append(n)
            if not n["buyerIds"] and norm(n["buyer"]):
                self.by_name[norm(n["buyer"])].append(n)

    def candidates(self, c: Contract) -> list[dict]:
        seen, out = set(), []
        for n in [*self.by_siren.get(c.buyer_siret[:9], []), *self.by_name.get(norm(c.buyer_name), [])]:
            if n["idweb"] not in seen:
                seen.add(n["idweb"])
                out.append(n)
        return out

    def link(self, c: Contract) -> dict | None:
        return choose(c, self.candidates(c))


# ---- fetching by period --------------------------------------------------------------------------------------------------


def month_range(first: dt.date, last: dt.date) -> list[str]:
    out, d = [], first.replace(day=1)
    while d <= last:
        out.append(d.strftime("%Y-%m"))
        d = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return out


def month_bounds(month: str) -> tuple[dt.date, dt.date]:
    a = dt.date.fromisoformat(month + "-01")
    return a, (a.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


class Boamp:
    def __init__(self, pause: float = PAUSE):
        self.pause = pause
        self.calls = 0
        self.remaining: int | None = None

    def quota_ok(self) -> bool:
        return self.remaining is None or self.remaining > QUOTA_FLOOR

    def export(self, first: dt.date, last: dt.date) -> Iterator[dict]:
        """Award notices published between two days, one JSON record per line, streamed."""
        params = {"select": FIELDS, "where": f"nature=\"ATTRIBUTION\" and dateparution>=date'{first}' and dateparution<=date'{last}'"}
        time.sleep(self.pause)
        self.calls += 1
        with client(timeout=600.0) as c, c.stream("GET", EXPORT, params=params) as r:
            left = r.headers.get("X-RateLimit-Remaining")
            self.remaining = int(left) if left and left.isdigit() else self.remaining
            r.raise_for_status()
            for line in r.iter_lines():
                if line.strip():
                    yield json.loads(line)


class Store:
    """data/cache/avis/: `notices/<YYYY-MM>.jsonl.gz` (reduced rows) and `slices.json` (what each slice holds)."""

    def __init__(self, root: Path = CACHE_DIR):
        self.root = root
        (root / "notices").mkdir(parents=True, exist_ok=True)
        self.sfile = root / "slices.json"
        self.slices: dict[str, dict] = json.loads(self.sfile.read_text()) if self.sfile.exists() else {}

    def path(self, month: str) -> Path:
        return self.root / "notices" / f"{month}.jsonl.gz"

    def size(self) -> int:
        return sum(p.stat().st_size for p in (self.root / "notices").glob("*.gz"))

    def stale(self, month: str, today: dt.date) -> bool:
        """Not held, or held from before the month was over and a week old."""
        s = self.slices.get(month)
        if not s or s.get("method") != METHOD_VERSION:
            return True
        fetched = dt.date.fromisoformat(s["fetchedAt"][:10])
        final = fetched >= month_bounds(month)[1] + dt.timedelta(days=REFRESH_DAYS)
        return not final and (today - fetched).days >= REFRESH_DAYS

    def fetch(self, api: Boamp, month: str) -> int:
        first, last = month_bounds(month)
        tmp = self.path(month).with_suffix(".part")
        rows = 0
        with gzip.GzipFile(tmp, "wb", mtime=0) as out:
            for rec in api.export(first, last):
                out.write((json.dumps(reduce_notice(rec), ensure_ascii=False, sort_keys=True) + "\n").encode())
                rows += 1
        tmp.replace(self.path(month))
        self.slices[month] = {"rows": rows, "fetchedAt": now_iso(), "bytes": self.path(month).stat().st_size,
                              "method": METHOD_VERSION}
        s = self.sfile.with_suffix(".part")
        s.write_text(json.dumps(self.slices, sort_keys=True, indent=0))
        s.replace(self.sfile)
        return rows

    def read(self, months: Iterable[str]) -> Iterator[dict]:
        for m in months:
            if self.path(m).exists():
                with gzip.open(self.path(m), "rt") as f:
                    for line in f:
                        yield json.loads(line)


# ---- contracts to look at ----------------------------------------------------------------------------------------------


def shown_contracts(con, per_company: int = SHOWN_PER_COMPANY) -> list[Contract]:
    """The contracts the site shows: for each company of the scope, its largest declared contracts of the window."""
    sql = f"""
        WITH ranked AS (
          SELECT id, buyer_siret, row_number() OVER (PARTITION BY siren ORDER BY montant DESC, id, buyer_siret) AS r
          FROM decp_window WHERE quality = 'declared' AND siren IN (SELECT siren FROM scope))
        SELECT DISTINCT id, buyer_siret FROM ranked WHERE r <= {per_company}"""
    return contracts_of(con, con.execute(sql).fetchall())


def contracts_of(con, pairs: list[tuple[str, str]]) -> list[Contract]:
    con.execute("CREATE OR REPLACE TEMP TABLE _want(id VARCHAR, buyer_siret VARCHAR)")
    con.executemany("INSERT INTO _want VALUES (?, ?)", [list(p) for p in pairs])
    rows = con.execute(
        """SELECT d.id, d.buyer_siret, min(d.buyer_name), list(DISTINCT d.objet), min(d.notified),
                  list(DISTINCT d.montant), list(DISTINCT (d.titulaire_id, d.titulaire_nom))
           FROM decp d JOIN _want w ON d.id = w.id AND d.buyer_siret = w.buyer_siret
           GROUP BY d.id, d.buyer_siret ORDER BY d.buyer_siret, d.id""").fetchall()
    return [Contract(id=i, buyer_siret=b, buyer_name=bn or "", objets=sorted(x for x in o if x), notified=nd,
                     montants=sorted(m for m in ms if m is not None),
                     titulaires=sorted((t["0"] if isinstance(t, dict) else t[0], (t["1"] if isinstance(t, dict) else t[1]) or "")
                                       for t in ts if t)) for i, b, bn, o, nd, ms, ts in rows]


# ---- run ---------------------------------------------------------------------------------------------------------------


def months_needed(contracts: list[Contract], today: dt.date) -> list[str]:
    dates = [c.notified for c in contracts if c.notified]
    if not dates:
        return []
    lo = max(min(dates) - dt.timedelta(days=DATE_WINDOW_DAYS), FIRST_DAY)
    hi = min(max(dates) + dt.timedelta(days=DATE_WINDOW_DAYS), today)
    return month_range(lo, hi) if lo <= hi else []


def run(max_slices: int | None = None, fetch: bool = True, db: Path = WAREHOUSE, dest: Path = FILE, store: Store | None = None,
        api: Boamp | None = None, contracts: list[Contract] | None = None, today: dt.date | None = None) -> dict:
    """Fetch the missing month slices (at most `max_slices` this run), then link the contracts offline."""
    store = store or Store()
    today = today or dt.date.today()
    if contracts is None:
        contracts = shown_contracts(connect(db, read_only=True))
    months = months_needed(contracts, today)
    api = api or Boamp()
    fetched, stopped = 0, None
    if fetch:
        for m in months:
            if not store.stale(m, today):
                continue
            if max_slices is not None and fetched >= max_slices:
                stopped = "slice limit"
                break
            if not api.quota_ok():
                stopped = "quota"
                break
            if store.size() > MAX_CACHE_BYTES:
                stopped = "cache size"
                break
            store.fetch(api, m)
            fetched += 1
    have = [m for m in months if m in store.slices]
    index = Index(store.read(have))
    linked = {c.key: v for c in contracts if (v := index.link(c))}
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_text(json.dumps(dict(sorted(linked.items())), ensure_ascii=False, indent=1, sort_keys=True))
    tmp.replace(dest)
    return {"contracts": len(contracts), "linked": len(linked), "months": len(months), "monthsHeld": len(have),
            "fetched": fetched, "notices": index.count, "calls": api.calls, "stopped": stopped, "cacheBytes": store.size()}
