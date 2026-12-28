"""Pydantic mirror of contract/public-spending.ts (PUBLIC_SPENDING_VERSION 1).

Same rules as models.py: optional TS fields are `X | None = None` and dropped from the JSON when unset;
tests/test_public_spending.py parses the TypeScript and fails if a field drifts.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_serializer

from .models import IsoDay, Model

PUBLIC_SPENDING_VERSION = 1


class SpendingSourceRef(Model):
    source: Literal["eurostat-cofog"]
    label: str
    publisher: str
    date: IsoDay
    licence: str | None = None
    url: str | None = None


class SpendingCategory(Model):
    code: str
    label: str
    official: str
    note: str
    parts: list[str]


class _KeepPctGdp(Model):
    """`pctGdp: number | null` is required in TS: keep it even under exclude_none."""

    @model_serializer(mode="wrap")
    def _keep_null_pct(self, handler):
        out = handler(self)
        out["pctGdp"] = self.pctGdp
        return out


class SpendingLine(_KeepPctGdp):
    code: str
    amount: int
    per1000: Annotated[int, Field(ge=0, le=1000)]
    pctGdp: float | None
    groups: list[SpendingLine] | None = None


class SpendingYear(_KeepPctGdp):
    year: int
    total: int
    pctGdp: float | None
    provisional: bool
    functions: Annotated[list[SpendingLine], Field(min_length=11, max_length=11)]  # 10 COFOG divisions, debt interest (GF0107) apart
    natures: list[SpendingLine]


class SpendingCategories(Model):
    functions: list[SpendingCategory]
    natures: list[SpendingCategory]
    groups: list[SpendingCategory]


class PublicSpending(Model):
    version: int
    scope: str
    years: list[int]
    latest: int
    categories: SpendingCategories
    series: list[SpendingYear]
    notes: list[str]
    source: SpendingSourceRef
