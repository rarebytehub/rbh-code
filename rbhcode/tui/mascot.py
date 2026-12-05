
from __future__ import annotations

from functools import lru_cache

from rich.text import Text

from rbhcode.palette import C

W, H = 24, 22
COLS, ROWS = W, H // 2

MOODS = ("idle", "wave", "pending", "thinking", "working", "writing", "waiting", "happy", "error")

Pixel = str


def _mix(a: str, b: str, t: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


BODY_TOP = "#7BD0FF"
BODY_MID = "#1E9BFF"
BODY_LOW = "#2B6FE0"
SCREEN_TOP = "#0A0E14"
SCREEN_LOW = "#101826"
EYE = "#6CC8FF"
WHITE = "#FFFFFF"
ARM = "#1E9BFF"
FOOT = "#2B6FE0"
STEM = "#2B6FE0"
BULB = "#8CC4FF"
BULB_WAIT = C.WARNING
BULB_ERR = "#8793A6"
BLUSH = _mix("#FF8FA3", SCREEN_LOW, 0.5)
BOW = "#FF9DB5"
BOW_DEEP = "#F0668A"
SPARK = "#BFE3FF"
DROP = "#DFF3FF"
BUBBLE = "#8CC4FF"


class Canvas:
    def __init__(self) -> None:
        self.px: dict[tuple[int, int], Pixel] = {}

    def dot(self, x: int, y: int, color: Pixel) -> None:
        if 0 <= x < W and 0 <= y < H:
            self.px[(x, y)] = color

    def rect(self, x0: int, y0: int, x1: int, y1: int, color: Pixel) -> None:
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                self.dot(x, y, color)

    def rrect(self, x0: int, y0: int, x1: int, y1: int, r: float, color) -> None:
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                dx = max(x0 + r - 0.5 - x, 0, x - (x1 - r + 0.5))
                dy = max(y0 + r - 0.5 - y, 0, y - (y1 - r + 0.5))
                if dx * dx + dy * dy <= r * r:
                    self.dot(x, y, color(y) if callable(color) else color)


def _body_color(y: int) -> Pixel:
    t = (y - 4) / 14
    return _mix(BODY_TOP, BODY_MID, t / 0.5) if t < 0.5 else _mix(BODY_MID, BODY_LOW, (t - 0.5) / 0.5)


def _screen_color(y: int) -> Pixel:
    return _mix(SCREEN_TOP, SCREEN_LOW, (y - 7) / 8)


def _antenna(c: Canvas, color: Pixel, sway: int = 0) -> None:
    c.dot(12, 3, STEM)
    c.rect(11 + sway, 1, 13 + sway, 2, color)
    c.dot(11 + sway, 1, _mix(color, "#FFFFFF", 0.35))


# Keep this bow in sync with the web mascot (web/js/mascot.js).
_BOW_MAP = (
    "lm...ml",
    "lmmkmml",
    "dmd.dmd",
    "dd...dd",
)
BOW_X, BOW_Y = 3, 2


def _bow(c: Canvas, color: Pixel = BOW, deep: Pixel = BOW_DEEP) -> None:
    pal = {
        "l": color,
        "m": color,
        "d": deep,
        "k": _mix(deep, "#C23A66", 0.5),
    }
    bow: dict[tuple[int, int], Pixel] = {}
    for dy, row in enumerate(_BOW_MAP):
        for dx, ch in enumerate(row):
            if ch in pal:
                bow[(BOW_X + dx, BOW_Y + dy)] = pal[ch]
    for (x, y), col in bow.items():
        c.dot(x, y, col)


def _feet(c: Canvas) -> None:
    c.rect(6, 19, 9, 20, FOOT)
    c.rect(14, 19, 17, 20, FOOT)


def _arm(c: Canvas, side: int, pose: str, frame: int = 0) -> None:
    x = 1 if side < 0 else 21
    if pose == "down":
        c.rect(x, 10, x + 1, 14, ARM)
    elif pose == "low":
        c.rect(x, 11, x + 1, 14, ARM)
    elif pose == "type":
        up = (frame // 2 + (0 if side < 0 else 1)) % 2
        c.rect(x, 10 + up, x + 1, 14 + up, ARM)
    elif pose == "up":
        shift = ((frame // 2) % 2) * (1 if side > 0 else -1)
        c.rect(x + shift, 4, x + 1 + shift, 10, ARM)
    elif pose == "cheer":
        c.rect(x, 5, x + 1, 11, ARM)


EYE_L, EYE_R = 7, 14


def _eye(c: Canvas, x0: int, dx: int = 0, dy: int = 0, lash: int = -1, with_lash: bool = True) -> None:
    c.rect(x0 + dx, 9 + dy, x0 + 2 + dx, 12 + dy, EYE)
    c.dot(x0 + 2 + dx, 9 + dy, WHITE)
    if with_lash:
        c.dot(x0 + dx + (-1 if lash < 0 else 3), 8 + dy, EYE)


def _eyes_open(c: Canvas, dx: int = 0, dy: int = 0, lash: bool = True) -> None:
    _eye(c, EYE_L, dx, dy, -1, lash)
    _eye(c, EYE_R, dx, dy, 1, lash)


def _eyes_blink(c: Canvas) -> None:
    for x0, lash in ((EYE_L, -1), (EYE_R, 1)):
        c.rect(x0, 11, x0 + 2, 11, EYE)
        c.dot(x0 - 1 if lash < 0 else x0 + 3, 10, EYE)


def _eyes_half(c: Canvas, dx: int = 0, dy: int = 0) -> None:
    for x0, lash in ((EYE_L, -1), (EYE_R, 1)):
        c.rect(x0 + dx, 10 + dy, x0 + 2 + dx, 12 + dy, EYE)
        c.dot(x0 + 2 + dx, 10 + dy, WHITE)
        c.dot(x0 + dx + (-1 if lash < 0 else 3), 9 + dy, EYE)


def _eyes_happy(c: Canvas) -> None:
    for x0 in (EYE_L, EYE_R):
        c.dot(x0, 11, EYE)
        c.dot(x0 + 1, 10, EYE)
        c.dot(x0 + 2, 11, EYE)
    c.dot(EYE_L - 1, 10, EYE)
    c.dot(EYE_R + 3, 10, EYE)


def _eyes_worried(c: Canvas) -> None:
    _eyes_open(c, 0, 1, lash=False)
    for x, y in ((7, 9), (8, 9), (9, 8), (14, 8), (15, 9), (16, 9)):
        c.dot(x, y, EYE)


def _cheeks(c: Canvas) -> None:
    c.rect(6, 13, 7, 13, BLUSH)
    c.rect(16, 13, 17, 13, BLUSH)


def _mouth(c: Canvas, kind: str) -> None:
    if kind == "smile":
        c.dot(11, 14, EYE)
        c.dot(12, 15, EYE)
        c.dot(13, 14, EYE)
    elif kind == "grin":
        c.rect(10, 14, 14, 14, EYE)
        c.rect(11, 15, 13, 15, EYE)
    elif kind == "open":
        c.rect(11, 14, 13, 14, EYE)
        c.rect(11, 15, 13, 15, EYE)
    elif kind == "small":
        c.rect(11, 14, 12, 14, EYE)
    elif kind == "o":
        c.dot(12, 14, EYE)
        c.dot(12, 15, EYE)
    elif kind == "sad":
        c.dot(11, 15, EYE)
        c.dot(12, 14, EYE)
        c.dot(13, 15, EYE)


def _sparkle(c: Canvas, x: int, y: int) -> None:
    for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
        c.dot(x + dx, y + dy, SPARK)


def _bubbles(c: Canvas, step: int) -> None:
    n = step % 4
    for i, (x, y) in enumerate(((21, 7), (22, 4), (22, 1))):
        if i < n:
            c.dot(x, y, BUBBLE)
            if i == 2:
                c.dot(x + 1, y, BUBBLE)
                c.dot(x, y + 1, BUBBLE)


def _dots(c: Canvas, step: int) -> None:
    for i in range(step % 3 + 1):
        c.dot(20 + i * 2, 3, BUBBLE)


def _drop(c: Canvas) -> None:
    c.dot(21, 3, DROP)
    c.rect(21, 4, 21, 5, DROP)
    c.dot(21, 6, "#8FD0FF")


def _alert(c: Canvas) -> None:
    c.rect(2, 2, 2, 5, C.WARNING)
    c.dot(2, 7, C.WARNING)


def _cog(c: Canvas, step: int) -> None:
    pts = [(22, 1), (22, 3), (21, 2), (23, 2)] if step % 2 else [(21, 1), (23, 1), (21, 3), (23, 3)]
    for x, y in pts:
        c.dot(x, y, BUBBLE)
    c.dot(22, 2, SPARK)


# CYCLE must be a multiple of every animation period so the loop is seamless.
CYCLE = 480
_BLINKS = (37, 112, 131, 244, 331, 410)
_GLANCES = ((70, 84, -1, 0), (178, 194, 1, 0), (292, 304, -1, -1), (386, 400, 1, 1))
_TALK = ("open", "small", "open", "open", "smile", "small", "open", "small", "smile", "open", "open", "small")
_SWAY = (0, 0, 1, 1, 0, 0, -1, -1)


def _blink_phase(f: int) -> int:
    for start in _BLINKS:
        d = f - start
        if d == 0 or d == 2:
            return 1
        if d == 1:
            return 2
    return 0


def _glance(f: int) -> tuple[int, int]:
    for a, b, dx, dy in _GLANCES:
        if a <= f < b:
            return dx, dy
    return 0, 0


def draw(mood: str, frame: int = 0) -> Canvas:
    c = Canvas()
    f = max(0, frame) % CYCLE
    blink = _blink_phase(f)

    bulb = BULB_WAIT if mood == "waiting" else BULB_ERR if mood == "error" else BULB
    if mood == "waiting" and (f // 5) % 2:
        bulb = _mix(BULB_WAIT, STEM, 0.55)
    elif mood == "thinking" and (f // 8) % 2:
        bulb = _mix(BULB, WHITE, 0.45)
    sway = 0 if mood in ("error", "waiting") else _SWAY[(f // 4) % len(_SWAY)]
    arms = {
        "wave": ("down", "up"), "waiting": ("down", "up"), "working": ("type", "type"),
        "happy": ("cheer", "cheer"), "error": ("low", "low"),
    }.get(mood, ("down", "down"))

    _arm(c, -1, arms[0], f)
    _arm(c, 1, arms[1], f)
    _feet(c)
    c.rrect(3, 4, 20, 18, 5.5, _body_color)
    c.rrect(5, 7, 18, 15, 3.2, _screen_color)
    _cheeks(c)

    gx, gy = _glance(f)
    if mood == "happy":
        _eyes_happy(c)
        _mouth(c, "grin")
    elif mood == "error":
        _eyes_worried(c)
        _mouth(c, "sad")
    elif mood == "thinking":
        dx, dy = [(1, -1), (1, -1), (-1, -1), (-1, -1)][(f // 8) % 4]
        if blink == 2:
            _eyes_blink(c)
        elif blink == 1:
            _eyes_half(c, dx, dy)
        else:
            _eyes_open(c, dx, dy)
        _mouth(c, "o" if (f // 16) % 2 else "small")
    elif mood == "working":
        if blink == 2:
            _eyes_blink(c)
        elif blink == 1:
            _eyes_half(c, 0, 1)
        else:
            _eyes_open(c, 0, 1)
        _mouth(c, "small")
    else:
        if blink == 2:
            _eyes_blink(c)
        elif blink == 1:
            _eyes_half(c, gx, gy)
        else:
            _eyes_open(c, gx if mood == "idle" else 0, gy if mood == "idle" else 0)
        if mood == "writing":
            _mouth(c, _TALK[(f // 2) % len(_TALK)])
        elif mood == "waiting":
            _mouth(c, "o")
        else:
            _mouth(c, "smile")

    _antenna(c, bulb, sway)
    _bow(c)

    if mood == "idle" and (f // 10) % 3 == 2:
        _sparkle(c, 21, 3)
    elif mood == "wave":
        _sparkle(c, 21, 2)
    elif mood == "pending":
        _dots(c, f // 6)
    elif mood == "thinking":
        _bubbles(c, f // 5)
    elif mood == "working":
        _cog(c, f // 3)
    elif mood == "waiting":
        _alert(c)
    elif mood == "happy":
        _sparkle(c, 1, 3)
        _sparkle(c, 22, 2 if (f // 3) % 2 else 4)
    elif mood == "error":
        _drop(c)
    return c


def _cell(top: Pixel | None, bottom: Pixel | None) -> tuple[str, str]:
    if top and bottom:
        return ("▀", f"{top} on {bottom}") if top != bottom else ("█", top)
    if top:
        return "▀", top
    if bottom:
        return "▄", bottom
    return " ", ""


_BY_PIXELS: dict[frozenset, Text] = {}


@lru_cache(maxsize=4096)
def _render(mood: str, frame: int) -> Text:
    c = draw(mood, frame)
    key = frozenset(c.px.items())
    if key in _BY_PIXELS:
        return _BY_PIXELS[key]
    out = Text(no_wrap=True, overflow="crop")
    for row in range(ROWS):
        for x in range(W):
            glyph, style = _cell(c.px.get((x, row * 2)), c.px.get((x, row * 2 + 1)))
            out.append(glyph, style=style or None)
        if row < ROWS - 1:
            out.append("\n")
    _BY_PIXELS[key] = out
    return out


def render(mood: str = "idle", frame: int = 0) -> Text:
    if mood not in MOODS:
        mood = "idle"
    return _render(mood, frame % CYCLE)


def mood_for(activity: str, busy: bool) -> str:
    if not busy:
        return "idle"
    return {
        "waiting": "pending", "reasoning": "thinking", "preparing": "working",
        "tool": "working", "command": "working",
        "responding": "writing",
        "approval": "waiting", "cancelling": "waiting",
    }.get(activity, "working")


CAPTIONS = {
    "idle": "Ready when you are",
    "wave": "Hi! What shall we build?",
    "pending": "",
    "thinking": "Thinking it through…",
    "working": "On it!",
    "writing": "Writing it up…",
    "waiting": "Need your OK",
    "happy": "All done!",
    "error": "Oh no, that failed",
}


def caption(mood: str) -> str:
    return CAPTIONS.get(mood, "")
