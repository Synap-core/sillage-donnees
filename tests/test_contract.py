"""The pydantic models must mirror contract/aggregates.ts field for field (names + optionality)."""

from __future__ import annotations

import re
import types
import typing

import pytest
from pydantic import BaseModel

from sillage import models
from sillage.config import CONTRACT_TS


def _strip_comments(ts: str) -> str:
    ts = re.sub(r"/\*.*?\*/", "", ts, flags=re.S)
    return re.sub(r"//[^\n]*", "", ts)


def _split_top(body: str) -> list[str]:
    """Split an object type body on ; or newlines at brace/angle depth 0."""
    parts, depth, cur = [], 0, ""
    for ch in body:
        if ch in "{<(":
            depth += 1
        elif ch in "}>)":
            depth -= 1
        if depth == 0 and ch in ";\n":
            if cur.strip():
                parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def _fields(body: str) -> dict[str, tuple[bool, str]]:
    out = {}
    for part in _split_top(body):
        m = re.match(r"^(\w+)(\?)?\s*:\s*(.*)$", part, flags=re.S)
        if m:
            out[m.group(1)] = (bool(m.group(2)), m.group(3).strip())
    return out


def _interfaces() -> dict[str, dict[str, tuple[bool, str]]]:
    ts = _strip_comments(CONTRACT_TS.read_text())
    out = {}
    for m in re.finditer(r"export interface (\w+) \{", ts):
        i, depth = m.end(), 1
        while depth:
            depth += {"{": 1, "}": -1}.get(ts[i], 0)
            i += 1
        out[m.group(1)] = _fields(ts[m.end() : i - 1])
    return out


def _inline_object(ts_type: str) -> str | None:
    m = re.search(r"\{(.*)\}", ts_type, flags=re.S)
    return m.group(1) if m else None


def _nested_model(annotation) -> type[BaseModel] | None:
    stack = [annotation]
    while stack:
        a = stack.pop()
        if isinstance(a, type) and issubclass(a, BaseModel):
            return a
        stack.extend(typing.get_args(a))
        meta = getattr(a, "__metadata__", None)
        if meta is not None:
            stack.append(a.__origin__)
    return None


def _is_optional(annotation, field) -> bool:
    if field.is_required():
        return False
    args = typing.get_args(annotation)
    return type(None) in args or isinstance(annotation, types.UnionType)


def _compare(where: str, ts_fields: dict, model: type[BaseModel], errors: list[str]) -> None:
    py = {(f.alias or name): (name, f) for name, f in model.model_fields.items()}
    for name in ts_fields.keys() - py.keys():
        errors.append(f"{where}.{name}: in TS, missing in {model.__name__}")
    for name in py.keys() - ts_fields.keys():
        errors.append(f"{where}.{name}: in {model.__name__}, missing in TS")
    for name in ts_fields.keys() & py.keys():
        optional, ts_type = ts_fields[name]
        _, f = py[name]
        if optional != (not f.is_required()):
            errors.append(f"{where}.{name}: TS optional={optional}, pydantic required={f.is_required()}")
        inline = _inline_object(ts_type)
        if inline is not None:
            nested = _nested_model(f.annotation)
            if nested is None:
                errors.append(f"{where}.{name}: inline TS object but no nested model")
            else:
                _compare(f"{where}.{name}", _fields(inline), nested, errors)


def test_contract_version_matches():
    m = re.search(r"CONTRACT_VERSION = (\d+)", CONTRACT_TS.read_text())
    assert int(m.group(1)) == models.CONTRACT_VERSION


@pytest.mark.parametrize("name", sorted(_interfaces()))
def test_interface_mirrored(name):
    model = getattr(models, name, None)
    assert model is not None, f"no pydantic model for interface {name}"
    errors: list[str] = []
    _compare(name, _interfaces()[name], model, errors)
    assert not errors, "\n".join(errors)


def test_union_literals_mirrored():
    ts = _strip_comments(CONTRACT_TS.read_text())
    for alias in ("SourceId", "Quality", "AmendmentSort", "AidKind", "AidNature"):
        m = re.search(rf"export type {alias} =(.*?);", ts, flags=re.S)
        ts_values = set(re.findall(r'"([^"]+)"', m.group(1)))
        assert ts_values == set(typing.get_args(getattr(models, alias))), alias
