
from __future__ import annotations

import time
from pathlib import Path

from rbhcode.tools.search import iter_files


def fuzzy_score(query: str, candidate: str) -> int | None:
    if not query:
        return 0
    q, c = query.lower(), candidate.lower()
    if c.startswith(q):
        return 1000 - len(c)
    base = c.rsplit("/", 1)[-1]
    if base.startswith(q):
        return 800 - len(c)
    if q in c:
        return 600 - c.index(q) - len(c) // 4
    pos, gaps = 0, 0
    for ch in q:
        found = c.find(ch, pos)
        if found == -1:
            return None
        gaps += found - pos
        pos = found + 1
    return 300 - gaps - len(c) // 4


class FileIndex:

    def __init__(self, workspace: Path, ttl: float = 10.0, limit: int = 20_000):
        self.workspace = workspace
        self.ttl = ttl
        self.limit = limit
        self._files: list[str] = []
        self._stamp = 0.0

    def files(self) -> list[str]:
        if time.monotonic() - self._stamp > self.ttl:
            out = []
            for p in iter_files(self.workspace):
                out.append(p.relative_to(self.workspace).as_posix())
                if len(out) >= self.limit:
                    break
            self._files = out
            self._stamp = time.monotonic()
        return self._files
