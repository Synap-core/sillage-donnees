"""One JSON run log per CLI run in out/runs/ (becomes a dataset-snapshot entity in the pod)."""

from __future__ import annotations

import itertools
import json
import time

from .config import RUNS
from .snapshot import now_iso


class RunLog:
    def __init__(self, command: str):
        self.command = command
        self.startedAt = now_iso()
        self._t0 = time.monotonic()
        self.entries: list[dict] = []
        self.status = "ok"

    def add(self, source: str, **fields) -> None:
        if fields.get("status") == "error":
            self.status = "error"
        if "duration" in fields:
            fields["duration"] = round(fields["duration"], 2)
        self.entries.append({"source": source, **fields})

    def write(self) -> str:
        RUNS.mkdir(parents=True, exist_ok=True)
        doc = {
            "command": self.command,
            "startedAt": self.startedAt,
            "finishedAt": now_iso(),
            "duration": round(time.monotonic() - self._t0, 2),
            "status": self.status,
            "sources": self.entries,
        }
        stem = f"{self.startedAt.replace(':', '').replace('-', '')}-{self.command.split()[0]}"
        # Two runs may start in the same second (parallel collects): never write over another run's log.
        for n in itertools.count(1):
            path = RUNS / (f"{stem}.json" if n == 1 else f"{stem}-{n}.json")
            try:
                with path.open("x") as f:
                    f.write(json.dumps(doc, ensure_ascii=False, indent=2))
                return str(path)
            except FileExistsError:
                continue
        raise AssertionError("unreachable")
