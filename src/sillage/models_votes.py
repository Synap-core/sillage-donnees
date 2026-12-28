"""Pydantic mirror of contract/votes.ts (VOTES_VERSION 1). `X | None` fields are written as null, never dropped."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .models import IsoDay, Model
from .models_pages import Coverage, PageSource, Stamp, Url

VOTES_VERSION = 1

BallotKind = Literal["text", "article", "amendment", "motion", "other"]
BallotResult = Literal["adopted", "rejected"]
Position = Literal["for", "against", "abstention"]
Scope = Literal["all", "texts"]
GroupVote = tuple[str, int, int, int, int, Position | None]


class Total(Model):
    for_: int = Field(alias="for")
    against: int
    abstention: int
    notVoting: int


class Ballot(Model):
    number: int
    date: IsoDay
    title: str
    kind: BallotKind
    censure: bool
    result: BallotResult
    url: Url
    subject: str | None
    total: Total
    groups: list[GroupVote] | None


class SeatsAt(Model):
    month: str
    seats: int
    min: int
    max: int


class Group(Model):
    id: str
    name: str
    shortName: str
    from_: IsoDay | None = Field(alias="from")
    to: IsoDay | None
    firstBallot: IsoDay
    lastBallot: IsoDay
    ballots: int
    unaffiliated: bool
    seats: list[SeatsAt]


class KindCount(Model):
    kind: BallotKind
    label: str
    count: int


class MonthKind(Model):
    kind: BallotKind
    count: int


class MonthCount(Model):
    month: str
    total: int
    kinds: list[MonthKind]


class Shard(Model):
    file: str
    fromNumber: int
    toNumber: int
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    count: int


class Ballots(Model):
    total: int
    censure: int
    byKind: list[KindCount]
    byMonth: list[MonthCount]
    groupDetail: Coverage
    key: list[Ballot]
    shards: list[Shard]


class Subject(Model):
    id: str
    label: str
    ballots: int
    texts: int


class Subjects(Model):
    coverage: Coverage
    unlinked: list[KindCount]
    items: list[Subject]


class PairAgreement(Model):
    a: str
    b: str
    same: int
    both: int
    share: float | None


class AgreementScope(Model):
    scope: Scope
    label: str
    ballots: int
    pairs: list[PairAgreement]


class GroupTurnout(Model):
    group: str
    ballots: int
    cast: int
    seats: int
    share: float


class TurnoutScope(Model):
    scope: Scope
    label: str
    groups: list[GroupTurnout]


class VotesPage(Model):
    version: int
    generatedAt: Stamp
    sources: list[PageSource]
    from_: IsoDay = Field(alias="from")
    to: IsoDay
    groups: list[Group]
    ballots: Ballots
    subjects: Subjects
    agreement: list[AgreementScope]
    turnout: list[TurnoutScope]
    limits: list[str]


class VotesShard(Model):
    version: int
    generatedAt: Stamp
    ballots: list[Ballot]
