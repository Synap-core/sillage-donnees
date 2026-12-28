"""Samples in check messages: shown on a laptop, never in a public CI log.

A failed check helps to say WHICH rows (an id, a title, a name read from a source). On GitHub Actions (`CI=true`) in a public
repository everybody reads the log: the message then keeps the count and the check's name, and says that the examples are
withheld. Run the same command on a laptop to see them.
"""

from __future__ import annotations

import os

WITHHELD = "exemples non affichés dans un journal public"


def shown(items, n: int = 3) -> str:
    """`[a, b, c]` as text, or the withheld notice when running in CI."""
    return WITHHELD if os.environ.get("CI") == "true" else str(list(items)[:n])
