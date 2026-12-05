
from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Snapshot:
    path: Path
    content: bytes | None
    turn: int


class FileHistory:
    def __init__(self) -> None:
        self.snapshots: list[Snapshot] = []
        self.turn = 0

    def begin_turn(self) -> None:
        self.turn += 1

    def record(self, path: Path) -> None:
        if any(s.path == path and s.turn == self.turn for s in self.snapshots):
            return
        content = path.read_bytes() if path.is_file() else None
        self.snapshots.append(Snapshot(path, content, self.turn))

    def undo_last(self) -> list[Path]:
        if not self.snapshots:
            return []
        turn = self.snapshots[-1].turn
        restored: list[Path] = []
        while self.snapshots and self.snapshots[-1].turn == turn:
            snap = self.snapshots.pop()
            if snap.content is None:
                snap.path.unlink(missing_ok=True)
            else:
                snap.path.parent.mkdir(parents=True, exist_ok=True)
                snap.path.write_bytes(snap.content)
            restored.append(snap.path)
        return restored

    def session_diff(self, rel: Callable[[Path], str]) -> tuple[str, str]:
        originals: dict[Path, bytes | None] = {}
        for snap in self.snapshots:
            originals.setdefault(snap.path, snap.content)
        stat: list[str] = []
        diffs: list[str] = []
        for path, before in originals.items():
            after = path.read_bytes() if path.is_file() else None
            if before == after:
                continue
            name = rel(path)
            if _is_binary(before) or _is_binary(after):
                stat.append(f" {name} | binary")
                diffs.append(f"diff --git a/{name} b/{name}\nBinary file {name} changed\n")
                continue
            old, new = _lines(before), _lines(after)
            head = f"diff --git a/{name} b/{name}\n"
            if before is None:
                head += "new file mode 100644\n"
            elif after is None:
                head += "deleted file mode 100644\n"
            diff = head + "".join(difflib.unified_diff(
                old, new, f"a/{name}" if before is not None else "/dev/null",
                f"b/{name}" if after is not None else "/dev/null"))
            added = sum(1 for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
            removed = sum(1 for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---"))
            stat.append(f" {name} | +{added} -{removed}")
            diffs.append(diff)
        if stat:
            stat.append(f" {len(stat)} file{'s' if len(stat) != 1 else ''} changed")
        return "\n".join(stat), "\n".join(diffs)


def _is_binary(data: bytes | None) -> bool:
    return data is not None and b"\0" in data[:8000]


def _lines(data: bytes | None) -> list[str]:
    lines = (data or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return lines
