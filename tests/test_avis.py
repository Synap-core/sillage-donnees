"""Sillage Avis: contract → official award notice, on synthetic notices (no network)."""

from __future__ import annotations

import datetime as dt
import json

import duckdb

from sillage import avis

D = dt.date


def siret(base: str) -> str:
    """A 14-digit number with a valid Luhn key from its first 13 digits."""
    return next(base + str(k) for k in range(10) if avis.luhn(base + str(k)))


BUYER, OTHER_SITE, OTHER_BUYER, WINNER = (siret("2133000010001"), siret("2133000010002"), siret("2499000010001"),
                                          siret("5521202220001"))
NAME = "Commune de Villeneuve (Mairie)"
OBJET = "Entretien des espaces verts de la commune"


def contract(**kw) -> avis.Contract:
    base = dict(id="2025-017", buyer_siret=BUYER, buyer_name=NAME, objets=[OBJET], notified=D(2025, 3, 10),
                montants=[184000.0], titulaires=[(WINNER, "Durand Paysages")])
    base.update(kw)
    return avis.Contract(**base)


def fns(idweb="25-1", *, code=BUYER, day="2025-03-25", objet=OBJET, buyer="COMMUNE DE VILLENEUVE", winner="Durand Paysages SAS",
        amount="184 000,00 €") -> dict:
    text = f"Nombre d'offres reçues : 3\nDate d'attribution : 12/03/25\nMarché n° 2025-017\n{winner}, 12 rue des Lilas, 33000 Bordeaux\nMontant : {amount} HT"
    donnees = {"FNSimple": {"organisme": {"nomOfficiel": buyer, "codeIdentificationNational": code}, "attribution": {
        "attributionMarche": text}}}
    return avis.reduce_notice({"idweb": idweb, "nomacheteur": buyer, "objet": objet, "dateparution": day, "titulaire": None,
                               "url_avis": f"https://www.boamp.fr/pages/avis/?q=idweb:{idweb}", "donnees": json.dumps(donnees)})


def eforms(idweb="25-2", *, buyer=BUYER, lots=(("Durand Paysages", WINNER, 184000),), day="2025-03-25", objet=OBJET,
           buyer_name="Commune de Villeneuve") -> dict:
    orgs = [{"efac:Company": {"cac:PartyIdentification": {"cbc:ID": "ORG-0001"}, "cac:PartyName": {"cbc:Name": buyer_name},
                              "cac:PartyLegalEntity": {"cbc:CompanyID": buyer}}}]
    results, tenders, parties = [], [], []
    for i, (name, ident, amount) in enumerate(lots, 1):
        orgs.append({"efac:Company": {"cac:PartyIdentification": {"cbc:ID": f"ORG-{i + 1:04d}"},
                                      "cac:PartyName": {"cbc:Name": name}, "cac:PartyLegalEntity": {"cbc:CompanyID": ident}}})
        results.append({"cbc:TenderResultCode": {"#text": "selec-w"}, "efac:LotTender": {"cbc:ID": f"TEN-{i}"},
                        "efac:TenderLot": {"cbc:ID": f"LOT-{i}"}})
        tenders.append({"cbc:ID": {"#text": f"TEN-{i}"}, "efac:TenderingParty": {"cbc:ID": f"TPA-{i}"},
                        "cac:LegalMonetaryTotal": {"cbc:PayableAmount": {"@currencyID": "EUR", "#text": str(amount)}}})
        parties.append({"cbc:ID": f"TPA-{i}", "efac:Tenderer": {"cbc:ID": f"ORG-{i + 1:04d}"}})
    notice = {"ext:UBLExtensions": {"ext:UBLExtension": {"ext:ExtensionContent": {"efext:EformsExtension": {
        "efac:Organizations": {"efac:Organization": orgs},
        "efac:NoticeResult": {"efac:LotResult": results, "efac:LotTender": tenders, "efac:TenderingParty": parties}}}}},
        "cac:ContractingParty": {"cac:Party": {"cac:PartyIdentification": {"cbc:ID": {"#text": "ORG-0001"}}}}}
    return avis.reduce_notice({"idweb": idweb, "nomacheteur": buyer_name, "objet": objet, "dateparution": day, "titulaire": None,
                               "donnees": json.dumps({"EFORMS": {"ContractAwardNotice": notice}})})


def test_luhn_and_normalisation():
    assert avis.valid_siret(BUYER) and not avis.valid_siret(BUYER[:-1] + str((int(BUYER[-1]) + 1) % 10))
    assert avis.norm("Commune d'Hyères (Mairie)") == avis.norm("COMMUNE D&#039;HYERES") == "COMMUNE D HYERES"


def test_true_match_by_buyer_siret_company_amount_object_and_date():
    n = fns()
    assert n["buyerIds"] == [BUYER] and 184000.0 in n["amounts"]
    m = avis.choose(contract(), [n])
    assert m == {"url": "https://www.boamp.fr/pages/avis/?q=idweb:25-1", "source": "boamp",
                 "matchedOn": ["buyer-siret", "company", "amount", "date", "object"]}


def test_buyer_number_is_read_at_the_buyers_place_never_a_winners():
    n = eforms(lots=(("Durand Paysages", WINNER, 184000),))
    assert n["buyerIds"] == [BUYER]  # not WINNER, whose SIRET is also in the notice
    # a contract whose BUYER is that winner (another body that bought from the same company) must not match
    as_buyer = contract(buyer_siret=WINNER, buyer_name="Durand Paysages", titulaires=[(BUYER, "Commune de Villeneuve")])
    assert avis.buyer_match(as_buyer, n) is None
    assert WINNER in n["ids"]  # it is kept for the company key only


def test_same_siren_other_establishment_needs_company_amount_and_object():
    n = fns(code=OTHER_SITE)
    assert avis.buyer_match(contract(), n) == "buyer-siren"
    assert avis.choose(contract(), [n])["matchedOn"][0] == "buyer-siren"
    weaker = contract(objets=["Autre objet sans rapport"])  # company + amount only
    assert avis.choose(weaker, [n]) is None
    assert avis.choose(weaker, [fns(code=BUYER)]) is not None  # the same two keys do link on the exact SIRET


def test_name_is_only_a_fallback_for_a_notice_without_a_buyer_number():
    assert avis.buyer_match(contract(), fns(code="")) == "buyer-name"
    # another buyer number: an equal name does not rescue it
    assert avis.buyer_match(contract(), fns(code=OTHER_BUYER)) is None
    # no number and another name
    assert avis.buyer_match(contract(), fns(code="", buyer="COMMUNE DE VILLENEUVE-LES-BAINS")) is None


def test_date_is_required_and_two_keys_are_needed():
    assert avis.choose(contract(), [fns(day="2025-06-20")]) is None  # 100 days apart
    other = contract(objets=["Fourniture de repas"], montants=[99000.0])  # company only
    assert avis.choose(other, [fns()]) is None
    amount_only = contract(objets=["x"], titulaires=[("1", "Autre Société")])
    assert avis.choose(amount_only, [fns()]) is None
    small = contract(montants=[184.0])
    assert "amount" not in avis.keys_matching(small, fns(amount="184 €"))


def test_two_equally_good_notices_make_the_contract_ambiguous():
    assert avis.choose(contract(), [fns("25-1"), fns("25-3")]) is None
    assert avis.choose(contract(), [fns("25-3", objet="Autre"), fns("25-1")])["url"].endswith("25-1")


def test_lots_the_row_lot_is_confirmed_or_the_link_says_notice():
    lots = (("Durand Paysages", WINNER, 184000), ("Martin Jardins", siret("4412345670001"), 95000))
    n = eforms(lots=lots)
    assert n["nLots"] == 2
    confirmed = avis.choose(contract(), [n])
    assert confirmed["matchedOn"][-1] == "lot" and "notice" not in confirmed["matchedOn"]
    # the company is in the notice but this row's amount belongs to no lot: the notice of the procedure, not of the lot
    other_amount = contract(montants=[120000.0])
    m = avis.choose(other_amount, [n])
    assert m["matchedOn"][0] == "notice" and "lot" not in m["matchedOn"]
    # a single-lot notice needs neither
    assert avis.choose(contract(), [eforms(lots=lots[:1])])["matchedOn"][-1] == "lot"
    # a national form has no lot structure: only a contract that says "lot" is flagged
    assert avis.choose(contract(objets=["Lot 2 : " + OBJET]), [fns()])["matchedOn"][0] == "notice"
    assert avis.choose(contract(), [fns()])["matchedOn"][0] == "buyer-siret"


def test_money_in_free_text():
    assert avis.money_in_text("Montant : 1 250 000,50 € HT, puis 12.500 euros") == [1250000.5, 12500.0]


class FakeBoamp:
    """Stands for the API: serves records by month, counts its calls."""

    def __init__(self, by_month: dict[str, list[dict]]):
        self.by_month, self.calls, self.remaining = by_month, 0, None

    def quota_ok(self) -> bool:
        return True

    def export(self, first, last):
        self.calls += 1
        yield from self.by_month.get(first.strftime("%Y-%m"), [])


def raw(idweb="25-1", day="2025-03-25") -> dict:
    return {"idweb": idweb, "nomacheteur": "COMMUNE DE VILLENEUVE", "objet": OBJET, "dateparution": day, "titulaire": None,
            "url_avis": f"https://www.boamp.fr/pages/avis/?q=idweb:{idweb}",
            "donnees": json.dumps({"FNSimple": {"organisme": {"codeIdentificationNational": BUYER}, "attribution": {
                "attributionMarche": "Durand Paysages SAS, Bordeaux. Montant : 184 000,00 € HT. Marché 2025-017 attribué."}}})}


def test_run_by_month_is_resumable_and_a_second_run_is_identical_and_silent(tmp_path):
    contracts = [contract(), contract(id="2025-018", objets=["Fourniture de repas"], montants=[5.0], titulaires=[("2", "Traiteur")])]
    today = D(2025, 6, 1)
    dest = tmp_path / "out" / "index.json"
    data = {"2025-02": [], "2025-03": [raw()], "2025-04": []}
    api = FakeBoamp(data)
    first = avis.run(max_slices=1, contracts=contracts, store=avis.Store(tmp_path / "c"), api=api, dest=dest, today=today)
    assert first["fetched"] == 1 and first["stopped"] == "slice limit" and api.calls == 1
    full = avis.run(contracts=contracts, store=avis.Store(tmp_path / "c"), api=api, dest=dest, today=today)
    assert full["monthsHeld"] == full["months"] == 5 and api.calls == 5  # 60 days around March: January to May; only the 4 left fetched
    body = dest.read_bytes()
    assert list(json.loads(body)) == [f"decp:2025-017:{BUYER}"]
    again = FakeBoamp(data)
    second = avis.run(contracts=contracts, store=avis.Store(tmp_path / "c"), api=again, dest=dest, today=today)
    assert again.calls == 0 and second["linked"] == 1 and dest.read_bytes() == body


def test_a_month_fetched_before_it_ended_is_fetched_again_after_a_week(tmp_path):
    store = avis.Store(tmp_path)
    store.slices["2025-03"] = {"rows": 0, "fetchedAt": "2025-03-20T10:00:00Z", "bytes": 0, "method": avis.METHOD_VERSION}
    assert not store.stale("2025-03", D(2025, 3, 22)) and store.stale("2025-03", D(2025, 3, 28))
    store.slices["2025-03"]["fetchedAt"] = "2025-04-10T10:00:00Z"  # fetched a week after the month: final
    assert not store.stale("2025-03", D(2026, 1, 1))
    store.slices["2025-03"]["method"] = 0  # reduced by an older version of the rules
    assert store.stale("2025-03", D(2026, 1, 1))


def test_shown_contracts_are_the_largest_declared_of_each_company_in_scope():
    con = duckdb.connect()
    con.execute("""CREATE TABLE decp(id VARCHAR, buyer_siret VARCHAR, buyer_name VARCHAR, objet VARCHAR, notified DATE,
                   montant DOUBLE, titulaire_id VARCHAR, titulaire_nom VARCHAR, siren VARCHAR, quality VARCHAR)""")
    for i, amount in enumerate([10, 50, 30, 20]):
        con.execute("INSERT INTO decp VALUES (?, 'B1', 'Acheteur', 'Objet', DATE '2025-01-01', ?, 'T1', 'Société', '111111111', 'declared')",
                    [f"c{i}", amount])
    con.execute("INSERT INTO decp VALUES ('out', 'B1', 'Acheteur', 'O', DATE '2025-01-01', 99, 'T2', 'Hors', '222222222', 'declared')")
    con.execute("CREATE TABLE decp_window AS SELECT * FROM decp")
    con.execute("CREATE TABLE scope AS SELECT '111111111' AS siren")
    got = avis.shown_contracts(con, per_company=2)
    assert [c.id for c in got] == ["c1", "c2"]
    assert got[0].objets == ["Objet"] and got[0].titulaires == [("T1", "Société")]
