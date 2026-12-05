
from __future__ import annotations

CONTEXT_PRESETS = [8_000, 16_000, 32_000, 64_000, 128_000, 200_000, 1_000_000]
COMPACT_CONTEXT = "+compact"


def short_count(n: int, digits: int = 1, kilo: str = "k") -> str:
    if n < 1000:
        return str(n)

    def trim(x: float) -> str:
        return f"{x:.{digits}f}".rstrip("0").rstrip(".")

    if round(n / 1000, digits) < 1000:
        return trim(n / 1000) + kilo
    return trim(n / 1_000_000) + "M"


def format_window(n: int) -> str:
    return short_count(n, digits=2, kilo="K")


def parse_window(text: str) -> int | None:
    t = text.strip().lower().replace(",", "").replace("_", "").replace(" ", "")
    mult = 1
    if t.endswith("k"):
        mult, t = 1000, t[:-1]
    elif t.endswith("m"):
        mult, t = 1_000_000, t[:-1]
    try:
        n = round(float(t) * mult)
    except ValueError:
        return None
    return n if n >= 1000 else None
