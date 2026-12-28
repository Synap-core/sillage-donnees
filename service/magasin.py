"""The published store, read from here: `current.json` names every file; an object is content-hashed, so it never changes.

Nothing big is kept in memory: current.json for a minute, a few small objects (at most CACHE_BYTES together), and the
date of each file already looked at (a few bytes). A file is read, answered from, and forgotten.
"""

from __future__ import annotations

import json
import re
import time
from collections import OrderedDict

import httpx

CURRENT_SECONDS = 60       # the store itself lets a reader see the previous current.json for that long
CACHE_BYTES = 3_000_000    # raw objects kept, least recently used out first
MAX_OBJECT = 2_000_000     # a file answered from (carte.json is at most 200 kB, a département 300 kB)
SCAN_FROM, SCAN_TO = 262_144, 8_388_608  # the date of a file is looked for in its first bytes, then further, up to 8 MB
STAMPS = 256
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\]]')
VALUE = re.compile(r'\s*:\s*("(?:[^"\\]|\\.)*")')


class StoreError(Exception):
    """The published store does not answer, or answers something else than what was announced."""


def top_level_text(text: str, key: str) -> str | None:
    """The string value of `key` at the top of a JSON object, read without parsing the rest. None if not (yet) seen."""
    depth, wanted = 0, json.dumps(key)
    for t in TOKEN.finditer(text):
        s = t.group()
        if s in "{[":
            depth += 1
        elif s in "}]":
            depth -= 1
        elif depth == 1 and s == wanted:
            v = VALUE.match(text, t.end())
            if v:
                return json.loads(v.group(1))
    return None


class Magasin:
    def __init__(self, base: str, http: httpx.AsyncClient | None = None):
        self.base, self.http = base.rstrip("/"), http
        self._current: tuple[float, dict] | None = None
        self._objects: OrderedDict[str, bytes] = OrderedDict()
        self._stamps: OrderedDict[str, str | None] = OrderedDict()

    def client(self) -> httpx.AsyncClient:
        if self.http is None:
            raise StoreError("client not started")
        return self.http

    async def get(self, url: str, limit: int, **kw) -> bytes | None:
        """The body of an address, or None on 404. Reading stops with an error at `limit` bytes."""
        try:
            async with self.client().stream("GET", url, **kw) as r:
                if r.status_code == 404:
                    return None
                if r.status_code != 200:
                    raise StoreError(f"HTTP {r.status_code}")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise StoreError("file larger than expected")
                return bytes(body)
        except httpx.HTTPError as exc:
            raise StoreError(type(exc).__name__) from None

    async def current(self) -> dict:
        now = time.monotonic()
        if self._current and now - self._current[0] < CURRENT_SECONDS:
            return self._current[1]
        body = await self.get(f"{self.base}/current.json", MAX_OBJECT)
        try:
            doc = json.loads(body) if body else None
        except ValueError:
            doc = None
        if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("files"), dict):
            raise StoreError("current.json is missing or is not version 1")
        self._current = (now, doc)
        return doc

    async def path_of(self, logical: str) -> str | None:
        return (await self.current())["files"].get(logical)

    async def json_file(self, logical: str):
        """A published file, parsed; None if current.json does not name it."""
        path = await self.path_of(logical)
        if path is None:
            return None
        body = self._objects.get(path)
        if body is None:
            body = await self.get(f"{self.base}/{path}", MAX_OBJECT)
            if body is None:
                raise StoreError(f"{logical} is named by current.json but not found")
            if len(body) <= CACHE_BYTES // 3:
                self._objects[path] = body
                while sum(map(len, self._objects.values())) > CACHE_BYTES:
                    self._objects.popitem(last=False)
        else:
            self._objects.move_to_end(path)
        try:
            return json.loads(body)
        except ValueError:
            raise StoreError(f"{logical} is not JSON") from None

    async def stamp(self, logical: str) -> tuple[bool, str | None]:
        """(is the file published, its top-level `generatedAt`). Only the start of the file is read, usually; an object never changes."""
        path = await self.path_of(logical)
        if path is None:
            return False, None
        if path in self._stamps:
            return True, self._stamps[path]
        found, size, body = None, SCAN_FROM, bytearray()
        try:
            async with self.client().stream("GET", f"{self.base}/{path}") as r:
                if r.status_code != 200:
                    raise StoreError(f"HTTP {r.status_code}")
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) >= size:
                        found = top_level_text(body.decode("utf-8", "ignore"), "generatedAt")
                        if found or size >= SCAN_TO:
                            break
                        size *= 2
                else:
                    found = top_level_text(body.decode("utf-8", "ignore"), "generatedAt")
        except httpx.HTTPError as exc:
            raise StoreError(type(exc).__name__) from None
        self._stamps[path] = found
        while len(self._stamps) > STAMPS:
            self._stamps.popitem(last=False)
        return True, found
