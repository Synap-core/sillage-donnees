"""Pydantic mirror of contract/aggregates.ts (CONTRACT_VERSION 4).

Every aggregate file is validated against these models before it is written.
tests/test_contract.py parses the TypeScript and fails if a field drifts.
Optional TS fields (`x?:`) are `X | None = None` here and are dropped from the JSON
when unset (`exclude_none`), so the site never sees `null` where TS expects absence.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_serializer

CONTRACT_VERSION = 4

SourceId = Literal[
    "decp", "de-minimis", "ademe", "jaune-assos", "agora", "an-amendements", "an-scrutins",
    "plf-destination", "budget-vert", "smb", "recherche-entreprises",
    "eurostat-cofog",  # public-spending.json (models_public_spending.py)
    "eu-tam", "eu-fts",
]
AidKind = Literal["de-minimis", "ademe", "subvention-association", "aide-etat", "subvention-ue"]
AidNature = Literal["montant-attribue", "equivalent-subvention", "avantage-fiscal", "esb-minimis"]
Quality = Literal["declared", "verified", "ceiling", "aberrant", "estimate"]
IsoDay = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Siren = Annotated[str, StringConstraints(pattern=r"^\d{9}$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)


class SourceRef(Model):
    source: SourceId
    label: str
    publisher: str
    date: IsoDay
    licence: str | None = None
    url: str | None = None


class Amount(Model):
    value: float | None
    quality: Quality

    @model_serializer(mode="wrap")
    def _keep_null_value(self, handler):
        # `value: number | null` is required in TS: keep it even under exclude_none.
        out = handler(self)
        out["value"] = self.value
        return out


# ─── meta.json ───
class SourceMeta(Model):
    id: SourceId
    name: str
    publisher: str
    url: str
    licence: str
    cadence: str
    lastUpdated: IsoDay
    collectedAt: str
    rows: int
    rowsUsed: int
    sha256: str
    limits: list[str]


class QualityCount(Model):
    quality: Quality
    rows: int
    amount: float
    note: str | None = None


class Scope(Model):
    companies: int
    rule: str


class Meta(Model):
    contractVersion: int
    generatedAt: str
    sources: list[SourceMeta]
    decpQuality: list[QualityCount]
    scope: Scope


# ─── home.json ───
class Stat(Model):
    label: str
    value: int | float
    unit: str
    quality: Quality
    note: str | None = None
    source: SourceRef


class Doubt(Model):
    """A declared amount kept in the totals but shown with a flag (`quality.DOUBTS`)."""
    code: str
    label: str


class Notice(Model):
    """The official notice (BOAMP) read for a contract, when known (curated/avis-montants.yaml)."""
    id: str
    url: str


class CompanyDoubt(Model):
    """One contract carries most of a company's total and is flagged: « montant élevé, 1 seul contrat, à vérifier »."""
    label: str
    contractId: str
    share: Annotated[float, Field(ge=0, le=1)]
    code: str
    notice: Notice | None = None


class TopCompany(Model):
    siren: Siren
    name: str
    total: float
    contracts: int
    doubt: CompanyDoubt | None = None


class TopBuyer(Model):
    siret: str
    name: str
    total: float
    contracts: int


class Establishment(Model):
    siret: str
    name: str
    total: float
    contracts: int


class TopBuyerSiren(Model):
    """A buyer as one legal entity (SIREN): its establishments' totals added, each establishment kept."""
    siren: Siren
    name: str
    total: float
    contracts: int
    establishments: list[Establishment]


class Window(Model):
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Home(Model):
    stats: Annotated[list[Stat], Field(min_length=3, max_length=4)]
    topCompanies: Annotated[list[TopCompany], Field(max_length=10)]
    topBuyers: Annotated[list[TopBuyer], Field(max_length=10)]
    topBuyersBySiren: Annotated[list[TopBuyerSiren], Field(max_length=10)] | None = None
    window: Window
    source: SourceRef


# ─── budget.json ───
class Programme(Model):
    code: str
    name: str
    cp: float
    ae: float


class Mission(Model):
    code: str
    name: str
    cp: float
    ae: float
    programmes: list[Programme]


class BudgetType(Model):
    code: str
    label: str
    cp: float


class GreenRating(Model):
    rating: str
    label: str
    cp: float


class Green(Model):
    year: int
    byRating: list[GreenRating]
    source: SourceRef


class Point(Model):
    month: str
    value: float


class Series(Model):
    id: str
    label: str
    unit: Literal["€"]
    points: list[Point]


class Execution(Model):
    asOf: IsoDay
    series: list[Series]
    source: SourceRef


class Budget(Model):
    year: int
    stage: Literal["PLF"]
    byBudgetType: list[BudgetType]
    missions: list[Mission]
    totalCpBG: float
    source: SourceRef
    green: Green | None = None
    execution: Execution | None = None


# ─── plf2027.json ───
AmendmentSort = Literal["adopte", "rejete", "retire", "tombe", "non-soutenu", "en-attente"]


class Votes(Model):
    pour: int
    contre: int
    abstention: int


class Amendment(Model):
    number: str
    article: str
    title: Annotated[str, StringConstraints(max_length=160)]
    author: str
    group: str
    sort: AmendmentSort
    votes: Votes | None = None
    scrutin: int | None = None
    date: IsoDay | None = None
    url: str
    source: SourceRef


class Bill(Model):
    number: int
    title: str
    url: str


class TimelineItem(Model):
    date: IsoDay
    label: str
    current: bool | None = None


class Counts(Model):
    amendments: int
    publicVotes: int
    adopted: int
    asOf: IsoDay


class Theme(Model):
    id: str
    label: str
    amendments: Annotated[list[Amendment], Field(max_length=40)]


class LobbyOrg(Model):
    id: str
    name: str
    activities: int


class Lobbying(Model):
    year: int
    activities: int
    organisations: int
    topic: str
    topOrganisations: Annotated[list[LobbyOrg], Field(max_length=15)]
    source: SourceRef


class Plf2027Sources(Model):
    amendements: SourceRef
    scrutins: SourceRef


class Plf2027(Model):
    bill: Bill
    timeline: list[TimelineItem]
    counts: Counts
    themes: list[Theme]
    lobbying: Lobbying
    sources: Plf2027Sources


# ─── companies ───
class CompanyIndexRow(Model):
    siren: Siren
    name: str
    city: str | None = None
    total: float
    contracts: int
    aids: int
    doubt: CompanyDoubt | None = None


class BuyerRef(Model):
    siret: str
    name: str


class ContractRow(Model):
    id: str
    buyer: BuyerRef
    object: Annotated[str, StringConstraints(max_length=200)]
    cpv: str | None = None
    procedure: str | None = None
    nature: str | None = None
    notifiedAt: IsoDay | None = None
    amount: Amount
    offers: int | None = None
    doubt: Doubt | None = None
    notice: Notice | None = None
    source: SourceRef


class AidRange(Model):
    low: float
    high: float | None = None


class AidRow(Model):
    kind: AidKind
    nature: AidNature
    grantor: str
    object: str
    date: IsoDay | None = None
    year: int | None = None
    amount: Amount
    range: AidRange | None = None
    alsoIn: list[SourceRef] | None = None
    source: SourceRef


class Legal(Model):
    form: str | None = None
    naf: str | None = None
    nafLabel: str | None = None
    city: str | None = None
    created: str | None = None
    employees: str | None = None


class Excluded(Model):
    ceiling: float
    aberrant: float


class YearTotal(Model):
    year: int
    total: float
    count: int


class BuyerTotal(Model):
    siret: str
    name: str
    total: float
    count: int


class CompanyContracts(Model):
    total: float
    excluded: Excluded
    count: int
    byYear: list[YearTotal]
    byBuyer: Annotated[list[BuyerTotal], Field(max_length=15)]
    singleOfferShare: Annotated[float, Field(ge=0, le=1)] | None = None
    doubt: CompanyDoubt | None = None
    items: Annotated[list[ContractRow], Field(max_length=100)]


class AidKindTotal(Model):
    kind: AidKind
    nature: AidNature
    total: float
    count: int
    ranged: int | None = None
    from_: IsoDay | None = Field(default=None, alias="from")
    to: IsoDay | None = None
    source: SourceRef


class AidNatureTotal(Model):
    nature: AidNature
    label: str
    total: float
    count: int
    ranged: int | None = None


class CompanyAids(Model):
    total: float
    count: int
    byKind: list[AidKindTotal]
    byNature: list[AidNatureTotal]
    items: Annotated[list[AidRow], Field(max_length=100)]


class LobbyOrgRef(Model):
    id: str
    name: str
    url: str


class LobbyActivity(Model):
    year: int
    object: str
    domains: list[str]


class CompanyLobbying(Model):
    registered: bool
    organisation: LobbyOrgRef | None = None
    activities: list[LobbyActivity]  # capped at 30 per year (checked in companies.py)
    source: SourceRef


class ContractBrief(Model):
    id: str
    buyer: BuyerRef
    object: Annotated[str, StringConstraints(max_length=200)]
    nature: str | None = None
    notifiedAt: IsoDay | None = None
    amount: Amount
    offers: int | None = None
    doubt: Doubt | None = None
    notice: Notice | None = None


class YearContracts(Model):
    total: float
    excluded: Excluded
    count: int
    offersKnown: int
    singleOffer: int
    top: Annotated[list[ContractBrief], Field(max_length=5)]


class YearAid(Model):
    kind: AidKind
    nature: AidNature
    total: float
    count: int


class CompanyYear(Model):
    year: int
    contracts: YearContracts
    aids: list[YearAid]
    lobbying: int


class BuyerYears(Model):
    siret: str
    name: str
    years: list[YearTotal]


class CompanyHistory(Model):
    from_: int = Field(alias="from")
    to: int
    years: list[CompanyYear]
    buyers: list[BuyerYears]


class Company(Model):
    siren: Siren
    name: str
    legal: Legal | None = None
    identity: SourceRef
    contracts: CompanyContracts
    aids: CompanyAids
    lobbying: CompanyLobbying | None = None
    history: CompanyHistory | None = None
    updatedAt: str


# ─── network.json ───
class NetworkNode(Model):
    id: str
    kind: Literal["buyer", "company"]
    name: str
    total: float


class NetworkEdge(Model):
    source: str
    target: str
    total: float
    count: int
    singleOffer: int


class Concentration(Model):
    buyer: str
    company: str
    share: Annotated[float, Field(ge=0, le=1)]


class Slice(Model):
    cpv: str
    label: str
    year: int
    nodes: Annotated[list[NetworkNode], Field(max_length=80)]
    edges: Annotated[list[NetworkEdge], Field(max_length=150)]
    concentration: list[Concentration]


class Network(Model):
    slices: list[Slice]
    source: SourceRef


def dump(model: BaseModel) -> dict:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)
