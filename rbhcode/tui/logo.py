
from __future__ import annotations

from functools import lru_cache

from rich.text import Text

from rbhcode.palette import C

_GLYPHS: dict[str, tuple[str, ...]] = {
    "R": (
        "#######.",
        "##....##",
        "##....##",
        "##....##",
        "#######.",
        "######..",
        "##..###.",
        "##...###",
        "##....##",
        "##....##",
    ),
    "B": (
        "#######.",
        "##....##",
        "##....##",
        "##....##",
        "#######.",
        "#######.",
        "##....##",
        "##....##",
        "##....##",
        "#######.",
    ),
    "H": (
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "########",
        "########",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
    ),
    "C": (
        ".######.",
        "##....##",
        "##......",
        "##......",
        "##......",
        "##......",
        "##......",
        "##......",
        "##....##",
        ".######.",
    ),
    "o": (
        "........",
        "........",
        "........",
        ".######.",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        ".######.",
    ),
    "d": (
        "......##",
        "......##",
        "......##",
        ".######.",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        ".#######",
    ),
    "e": (
        "........",
        "........",
        "........",
        ".######.",
        "##....##",
        "########",
        "##......",
        "##......",
        "##....##",
        ".######.",
    ),
}
TEXT = "RBH Code"
GAP = 2
SPACE_W = 4
GLYPH_W, H = 8, 10


def _layout() -> tuple[list[int], int]:
    xs, x = [], 0
    for i, ch in enumerate(TEXT):
        xs.append(x)
        x += (SPACE_W if ch == " " else GLYPH_W) + (GAP if i < len(TEXT) - 1 else 0)
    return xs, x


_XS, W = _layout()
COLS, ROWS = W, H // 2

BLUE_INDEX = 1


def _letter_color(i: int) -> str:
    return C.PRIMARY if i == BLUE_INDEX else C.WORDMARK


@lru_cache(maxsize=1)
def _pixels() -> dict[tuple[int, int], str]:
    px: dict[tuple[int, int], str] = {}
    for i, ch in enumerate(TEXT):
        if ch == " ":
            continue
        x0 = _XS[i]
        for y, line in enumerate(_GLYPHS[ch]):
            for dx, bit in enumerate(line):
                if bit == "#":
                    px[(x0 + dx, y)] = _letter_color(i)
    return px


def _cell(top: str | None, bottom: str | None) -> tuple[str, str]:
    if top and bottom:
        return ("▀", f"{top} on {bottom}") if top != bottom else ("█", top)
    if top:
        return "▀", top
    if bottom:
        return "▄", bottom
    return " ", ""


@lru_cache(maxsize=1)
def render() -> Text:
    px = _pixels()
    out = Text(no_wrap=True, overflow="crop")
    for row in range(ROWS):
        for x in range(W):
            glyph, style = _cell(px.get((x, row * 2)), px.get((x, row * 2 + 1)))
            out.append(glyph, style=style or None)
        if row < ROWS - 1:
            out.append("\n")
    return out


def render_small() -> Text:
    out = Text(no_wrap=True)
    for i, ch in enumerate(TEXT):
        out.append(ch, style=f"bold {_letter_color(i)}")
    return out


__all__ = ["COLS", "ROWS", "render", "render_small"]
