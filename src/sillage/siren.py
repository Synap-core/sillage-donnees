"""SIREN: nine digits and the Luhn key; the only way a SIREN enters Sillage's ownership files."""

from __future__ import annotations

import re


def clean_siren(raw: str | None) -> str | None:
    """Un SIREN propre, ou None : 9 chiffres (espaces et points ôtés) et clé de Luhn juste. Tout le reste est rejeté."""
    if not raw:
        return None
    s = re.sub(r"[\s.]", "", raw)
    if not re.fullmatch(r"\d{9}", s) or s == "0" * 9:  # nine zeros pass the key and mean nothing
        return None
    total = 0
    for i, ch in enumerate(reversed(s)):
        d = int(ch)
        if i % 2:
            d *= 2
            d -= 9 if d > 9 else 0
        total += d
    return s if total % 10 == 0 else None
