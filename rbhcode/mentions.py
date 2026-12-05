
from __future__ import annotations

import re
from pathlib import Path
from typing import Collection

from rbhcode.tools.base import ToolContext, ToolError

MENTION_RE = re.compile(r"(?<![\w@])@([\w./~-][\w./~+-]*)")
MAX_FILE_BYTES = 100_000
MAX_FILES = 10


def find_mentions(prompt: str) -> list[str]:
    seen: list[str] = []
    for match in MENTION_RE.finditer(prompt):
        path = match.group(1).rstrip(".,;:!?)")
        if path and path not in seen:
            seen.append(path)
    return seen


def expand_mentions(prompt: str, ctx: ToolContext,
                    skip: Collection[Path] = ()) -> tuple[str, list[str]]:
    skipped = {Path(p).resolve() for p in skip}
    blocks: list[str] = []
    attached: list[str] = []
    for raw in find_mentions(prompt)[:MAX_FILES]:
        try:
            path = ctx.resolve_path(raw, prompt=False)
        except ToolError:
            continue
        if not path.is_file() or path.resolve() in skipped or path.stat().st_size > MAX_FILE_BYTES:
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        rel = ctx.rel(path)
        blocks.append(f'<file path="{rel}">\n{data.decode("utf-8", errors="replace")}\n</file>')
        attached.append(rel)
        ctx.mark_read(path)
    if not blocks:
        return prompt, []
    return prompt + "\n\nContents of the referenced files:\n\n" + "\n\n".join(blocks), attached
