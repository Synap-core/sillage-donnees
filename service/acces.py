"""The keys of /v1: named, kept as digests, compared in constant time. A key is never logged, never answered.

SILLAGE_CLES holds one or several « nom=clé », separated by commas, blanks or new lines:
    SILLAGE_CLES="pod=<24 characters or more>,autre=<...>"
Taking a key away is deleting its entry and restarting the service. Without any valid entry /v1 is not served.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re

log = logging.getLogger("contrats")
ENTRY = re.compile(r"([a-z0-9][a-z0-9_-]{0,31})=(\S{24,200})")
SEPARATORS = re.compile(r"[,\s]+")


def digest(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


class Keys:
    def __init__(self, raw: str = ""):
        self.digests: dict[str, bytes] = {}
        for i, entry in enumerate(e for e in SEPARATORS.split(raw.strip()) if e):
            found = ENTRY.fullmatch(entry)
            if found is None or found[1] in self.digests:
                log.warning("SILLAGE_CLES: entry %d ignored (expected nom=clé, 24 characters or more, names unique)", i + 1)
                continue
            self.digests[found[1]] = digest(found[2])

    def __bool__(self) -> bool:
        return bool(self.digests)

    def names(self) -> list[str]:
        return sorted(self.digests)

    def who(self, header: str | None) -> str | None:
        """The name of the key presented in `Authorization: Bearer <key>`, or None. Every key is compared, whatever the result."""
        scheme, _, token = (header or "").strip().partition(" ")
        token = token.strip()
        seen = digest(token if scheme.lower() == "bearer" else "")
        match = None
        for name, known in self.digests.items():
            if hmac.compare_digest(seen, known) and scheme.lower() == "bearer" and token:
                match = name
        return match
