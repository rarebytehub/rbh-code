
from __future__ import annotations

__all__ = ["run_web"]


def run_web(argv: list[str]) -> int:
    from rbhcode.server.launch import run_web as _run

    return _run(argv)
