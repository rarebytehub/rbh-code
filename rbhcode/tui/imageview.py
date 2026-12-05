
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rich.text import Text

Pixel = tuple[int, int, int]
Cells = list[list[tuple[Pixel, Pixel]]]

BACKDROP: Pixel = (0x11, 0x14, 0x1C)


def thumbnail_cells(path: str | Path, cols: int, rows: int) -> Cells | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as img:
            img.load()
            rgba = img.convert("RGBA")
        flat = Image.new("RGBA", rgba.size, (*BACKDROP, 255))
        rgb = Image.alpha_composite(flat, rgba).convert("RGB")
        width, height = rgb.size
        scale = min(cols / width, (rows * 2) / height)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
        small = rgb.resize(size, resample)
    except Exception:
        return None
    px = small.load()
    w, h = small.size
    grid: Cells = []
    for y in range(0, h, 2):
        grid.append([(px[x, y], px[x, y + 1] if y + 1 < h else px[x, y]) for x in range(w)])
    return grid


def render_cells(cells: Cells) -> "Text":
    from rich.color import Color
    from rich.style import Style
    from rich.text import Text

    text = Text(no_wrap=True)
    for i, row in enumerate(cells):
        if i:
            text.append("\n")
        for top, bottom in row:
            text.append("▀", style=Style(color=Color.from_rgb(*top), bgcolor=Color.from_rgb(*bottom)))
    return text


_terminal_image: Any = None
_prepared = False


def prepare() -> Any:
    global _terminal_image, _prepared
    if not _prepared:
        _prepared = True
        try:
            from textual_image.widget import Image

            _terminal_image = Image
        except Exception:
            _terminal_image = None
    return _terminal_image


def terminal_image_class() -> Any:
    return _terminal_image


def fit_cells(width_px: int, height_px: int, max_cols: int, max_rows: int) -> tuple[int, int]:
    width_px, height_px = max(1, width_px), max(1, height_px)
    cols = max(1, max_cols)
    rows = max(1, -(-cols * height_px // (width_px * 2)))
    if rows > max_rows:
        rows = max(1, max_rows)
        cols = max(1, min(max_cols, int(rows * 2 * width_px / height_px)))
    return cols, rows


def open_external(path: str | Path) -> bool:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            cmd = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def gui_available() -> bool:
    if importlib.util.find_spec("_tkinter") is None or importlib.util.find_spec("PIL") is None:
        return False
    return sys.platform in ("darwin", "win32") or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


_open_viewers: dict[str, subprocess.Popen] = {}


def _running_viewer(key: str) -> bool:
    proc = _open_viewers.get(key)
    if proc is None:
        return False
    if proc.poll() is None:
        return True
    del _open_viewers[key]
    return False


def open_viewer(path: str | Path, title: str | None = None) -> bool:
    if not gui_available():
        return False
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    if _running_viewer(key):
        return True
    exe = sys.executable
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        windowless = Path(exe).with_name("pythonw.exe")
        exe = str(windowless) if windowless.exists() else exe
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True
    cmd = [exe, "-m", "rbhcode.viewer", str(path)] + (["--title", title] if title else [])
    try:
        _open_viewers[key] = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return False
    return True
