"""Reconciliation against the real snapshots (skipped when data/ has not been built).

Same functions as `sillage check`: budget totals, AN votes, AGORA CIR/CII counts, DECP invariants,
aggregate validity. Any mismatch with the official figures in sources.yaml fails here.
"""

from __future__ import annotations

import pytest

from sillage import check
from sillage.config import WAREHOUSE, connect

pytestmark = [
    pytest.mark.real,
    pytest.mark.skipif(not WAREHOUSE.exists(), reason="no warehouse: run `sillage collect all` then `sillage build`"),
]


@pytest.fixture(scope="module")
def con():
    c = connect(WAREHOUSE, read_only=True)
    yield c
    c.close()


def _assert_all(results):
    failed = [f"{r.name}: {r.detail}" for r in results if not r.ok]
    assert results and not failed, "\n".join(failed)


def test_schema_drift():
    _assert_all(check.check_schema())


def test_budget_reconciles(con):
    _assert_all(check.check_budget(con))


def test_an_reconciles(con):
    _assert_all(check.check_an(con))


def test_agora_reconciles(con):
    _assert_all(check.check_agora(con))


def test_decp_invariants(con):
    _assert_all(check.check_decp(con))


def test_aggregates_valid(con):
    _assert_all(check.check_aggregates(con))
