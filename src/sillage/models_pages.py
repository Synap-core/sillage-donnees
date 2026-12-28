"""Pydantic mirror of contract/pages.ts (PAGES_VERSION 1). `X | None` fields are written as null, never dropped."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .models import IsoDay, Model

PAGES_VERSION = 1

DecisionKind = Literal["sale", "lease", "rental", "occupation", "transfer", "provision", "exchange"]
VoteResult = Literal["unanimous", "unanimous-of-votes-cast", "majority"]
Body = Literal["ville", "metropole"]
OwnerKind = Literal["commune", "intercommunalite", "departement", "region", "etat", "action-sociale", "secours", "hopital",
                    "consulaire", "etablissement-industriel-commercial", "autre-public"]
OwnerType = Literal["personne-ou-famille", "etat", "association-ou-fondation", "autre-organisation", "non-renseigne"]
Stamp = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]
Url = Annotated[str, StringConstraints(pattern=r"^https?://\S+$")]


class PageSource(Model):
    id: str
    label: str
    publisher: str
    date: IsoDay
    url: str | None
    licence: str | None


class Coverage(Model):
    known: int
    total: int


class KindLabel(Model):
    kind: DecisionKind
    label: str
    count: int


class ResultCount(Model):
    result: VoteResult | None
    count: int


class BodyCount(Model):
    body: Body
    label: str
    count: int
    from_: IsoDay = Field(alias="from")
    to: IsoDay


class KindCount(Model):
    kind: DecisionKind
    count: int


class DecisionYear(Model):
    year: int
    total: int
    kinds: list[KindCount]
    complete: bool


class DecisionRow(Model):
    date: IsoDay
    object: str | None
    kind: DecisionKind
    body: Body
    result: VoteResult | None
    url: Url | None


class DecisionsExcluded(Model):
    loanGuarantees: int
    withdrawnFromAgenda: int
    withoutVoteDate: int


class DecisionsMasked(Model):
    person: int
    propertyCompany: int


class DecisionsCoverage(Model):
    voteResult: Coverage
    groupPositions: Coverage
    nonParticipation: Coverage
    object: Coverage
    link: Coverage


class Decisions(Model):
    sources: list[PageSource]
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    total: int
    excluded: DecisionsExcluded
    masked: DecisionsMasked
    byBody: list[BodyCount]
    byKind: list[KindLabel]
    byYear: list[DecisionYear]
    votes: list[ResultCount]
    coverage: DecisionsCoverage
    limits: list[str]
    rows: list[DecisionRow]


class HoldingLine(Model):
    ownerKind: OwnerKind
    label: str
    premises: int
    owners: int
    parcels: int


class HoldingsExcluded(Model):
    noValidSiren: int
    individual: int
    notPublicBody: int
    otherRight: int


class Holdings(Model):
    sources: list[PageSource]
    asOf: IsoDay
    commune: str
    premises: int
    byKind: list[HoldingLine]
    coverage: Coverage
    excluded: HoldingsExcluded
    limits: list[str]


class RadarPage(Model):
    version: int
    generatedAt: Stamp
    city: str
    decisions: Decisions
    holdings: Holdings


Access = Literal["ouvert", "ecarte", "a-demander", "sans-archive"]


class PanelOutlet(Model):
    name: str
    type: str


class Panel(Model):
    size: int
    coverage: Coverage
    outlets: list[PanelOutlet]


class TopicArticle(Model):
    title: str
    outlet: str
    published: Stamp | None
    url: Url


class Topic(Model):
    id: str
    outletCount: int
    articleCount: int
    first: Stamp | None
    last: Stamp | None
    articles: list[TopicArticle]


class TopicsCoverage(Model):
    datedArticles: Coverage


class Topics(Model):
    sources: list[PageSource]
    method: str
    windowDays: int
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    minOutlets: int
    total: int
    coverage: TopicsCoverage
    items: list[Topic]
    published: bool = True
    note: str | None = None


class SpreadBucket(Model):
    label: str
    minOutlets: int
    maxOutlets: int | None
    topics: int
    articles: int


class Spread(Model):
    sources: list[PageSource]
    articles: int
    buckets: list[SpreadBucket]
    limits: list[str]


class OwnerTypeCount(Model):
    type: OwnerType
    label: str
    outlets: int


class MediaTypeOwnership(Model):
    mediaType: str
    label: str
    outlets: int
    byOwnerType: list[OwnerTypeCount]


class OwnershipCoverage(Model):
    owner: Coverage


class Ownership(Model):
    sources: list[PageSource]
    outlets: int
    coverage: OwnershipCoverage
    severalTypes: int
    byOwnerType: list[OwnerTypeCount]
    byMediaType: list[MediaTypeOwnership]
    limits: list[str]


OutletOwnerType = Literal["personne-ou-famille", "etat", "association-ou-fondation", "autre-organisation", "non-renseigne",
                          "plusieurs"]


class WeekTopics(Model):
    covered: int
    total: int


class LatestArticle(Model):
    title: str
    url: Url
    published: Stamp


class SectionCount(Model):
    label: str
    articles: int


class OutletSections(Model):
    items: list[SectionCount]
    unclassified: int
    share: float | None
    enough: bool
    note: str | None


class OutletLink(Model):
    slug: str
    topics: int


class MediaOutlet(Model):
    slug: str
    name: str
    type: str
    site: Url
    articles: int
    dated: int
    weekTopics: WeekTopics | None = None
    topicIds: list[str] | None = None
    firstArticle: Stamp | None
    latest: list[LatestArticle]
    sections: OutletSections
    sharesTopicsWith: list[OutletLink] | None = None
    ownerType: OutletOwnerType | None
    access: Access | None = None
    accessWhy: str | None = None
    accessChecked: IsoDay | None = None


class OutletsCoverage(Model):
    checked: bool
    precision: float | None
    recall: float | None
    sample: int | None
    method: str


class OutletsInfo(Model):
    coverage: OutletsCoverage
    ownerUnmatched: int
    limits: list[str]


class FactCheck(Model):
    title: str
    publisher: str
    date: IsoDay
    url: Url


class FactChecks(Model):
    sources: list[PageSource]
    total: int
    limits: list[str]
    items: list[FactCheck]


class MediasPage(Model):
    version: int
    generatedAt: Stamp
    panel: Panel
    topics: Topics
    spread: Spread
    ownership: Ownership | None
    factChecks: FactChecks
    outlets: list[MediaOutlet] | None = None
    outletsInfo: OutletsInfo | None = None
