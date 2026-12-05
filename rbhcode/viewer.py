
from __future__ import annotations

import argparse
import sys
from math import ceil, floor
from pathlib import Path

APP_NAME = "RBHCode"
APP_ID = "RareByteHub.RBHCode.Viewer"
BACKGROUND = "#0A0E14"
PANEL = "#121823"
TEXT = "#A0ABBD"
ZOOM_STEP = 1.25
MIN_SCALE, MAX_SCALE = 0.02, 40.0
PAN_STEP = 80

Box = tuple[int, int, int, int]


def fit_scale(iw: int, ih: int, vw: int, vh: int) -> float:
    if min(iw, ih, vw, vh) <= 0:
        return 1.0
    return min(vw / iw, vh / ih, 1.0)


def clamp_scale(scale: float) -> float:
    return max(MIN_SCALE, min(MAX_SCALE, scale))


def clamp_offset(ox: float, oy: float, iw: int, ih: int, scale: float, vw: int, vh: int) -> tuple[float, float]:
    dw, dh = iw * scale, ih * scale
    ox = (vw - dw) / 2 if dw <= vw else min(0.0, max(vw - dw, ox))
    oy = (vh - dh) / 2 if dh <= vh else min(0.0, max(vh - dh, oy))
    return ox, oy


def zoom_about(ox: float, oy: float, scale: float, new_scale: float, px: float, py: float) -> tuple[float, float]:
    return px - (px - ox) / scale * new_scale, py - (py - oy) / scale * new_scale


def visible_region(ox: float, oy: float, scale: float, iw: int, ih: int, vw: int, vh: int):
    x0, y0 = max(0.0, ox), max(0.0, oy)
    x1, y1 = min(float(vw), ox + iw * scale), min(float(vh), oy + ih * scale)
    if x1 <= x0 or y1 <= y0:
        return None
    box: Box = (max(0, floor((x0 - ox) / scale)), max(0, floor((y0 - oy) / scale)),
                min(iw, ceil((x1 - ox) / scale)), min(ih, ceil((y1 - oy) / scale)))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    dest = (round(ox + box[0] * scale), round(oy + box[1] * scale),
            max(1, round((box[2] - box[0]) * scale)), max(1, round((box[3] - box[1]) * scale)))
    return box, dest


def brand_process() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)  # type: ignore[attr-defined]
        except Exception:
            pass
    try:
        import setproctitle  # type: ignore[import-not-found]

        setproctitle.setproctitle("rbhcode-viewer")
    except Exception:
        pass


class Viewer:
    def __init__(self, path: Path, title: str | None = None) -> None:
        import tkinter as tk
        from PIL import Image, ImageTk

        self.tk, self.Image, self.ImageTk = tk, Image, ImageTk
        img = Image.open(path)
        img.load()
        self.image = img.convert("RGBA")
        self.iw, self.ih = self.image.size
        self.name = title or path.name
        self.size_note = f"{self.iw}×{self.ih}"

        self.root = root = tk.Tk(baseName=APP_NAME, className=APP_NAME)
        root.title(self.name)
        root.configure(bg=BACKGROUND)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w = max(520, min(self.iw + 40, int(sw * 0.85)))
        h = max(360, min(self.ih + 40, int(sh * 0.8)))
        root.geometry(f"{w}x{h + 28}+{(sw - w) // 2}+{max(0, (sh - h) // 3)}")
        root.minsize(320, 240)
        try:
            thumb = self.image.copy()
            thumb.thumbnail((64, 64))
            self.icon = ImageTk.PhotoImage(thumb)
            root.iconphoto(True, self.icon)
        except Exception:
            pass

        self.canvas = tk.Canvas(root, bg=BACKGROUND, highlightthickness=0, cursor="fleur")
        self.status = tk.Label(root, bg=PANEL, fg=TEXT, anchor="w", padx=12, pady=5, font=("TkDefaultFont", 9))
        self.status.pack(side="bottom", fill="x")
        self.canvas.pack(side="top", fill="both", expand=True)

        self.vw = self.vh = 1
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self.fit = True
        self.photo = None
        self._drag: tuple[int, int, float, float] | None = None
        self._fullscreen = False

        c = self.canvas
        c.bind("<Configure>", self._resized)
        c.bind("<MouseWheel>", lambda e: self._wheel(e.x, e.y, e.delta > 0))
        c.bind("<Button-4>", lambda e: self._wheel(e.x, e.y, True))
        c.bind("<Button-5>", lambda e: self._wheel(e.x, e.y, False))
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._motion)
        c.bind("<Double-Button-1>", self._double)
        for keys, action in (
            (("plus", "equal", "KP_Add"), lambda: self._zoom_center(ZOOM_STEP)),
            (("minus", "underscore", "KP_Subtract"), lambda: self._zoom_center(1 / ZOOM_STEP)),
            (("0",), self.show_fit), (("1",), self.show_actual),
            (("Left",), lambda: self._pan(PAN_STEP, 0)), (("Right",), lambda: self._pan(-PAN_STEP, 0)),
            (("Up",), lambda: self._pan(0, PAN_STEP)), (("Down",), lambda: self._pan(0, -PAN_STEP)),
            (("f", "F11"), self._toggle_fullscreen), (("Escape", "q"), root.destroy),
        ):
            for key in keys:
                root.bind(f"<Key-{key}>", lambda _e, a=action: a())
        root.lift()
        root.attributes("-topmost", True)
        root.after(300, lambda: root.attributes("-topmost", False))
        root.focus_force()


    def show_fit(self) -> None:
        self.fit = True
        self.scale = fit_scale(self.iw, self.ih, self.vw, self.vh)
        self.ox, self.oy = clamp_offset(0, 0, self.iw, self.ih, self.scale, self.vw, self.vh)
        self.redraw()

    def show_actual(self, px: float | None = None, py: float | None = None) -> None:
        self._set_scale(1.0, self.vw / 2 if px is None else px, self.vh / 2 if py is None else py)

    def _set_scale(self, new: float, px: float, py: float) -> None:
        new = clamp_scale(new)
        self.fit = False
        self.ox, self.oy = zoom_about(self.ox, self.oy, self.scale, new, px, py)
        self.scale = new
        self.ox, self.oy = clamp_offset(self.ox, self.oy, self.iw, self.ih, self.scale, self.vw, self.vh)
        self.redraw()

    def _zoom_center(self, factor: float) -> None:
        self._set_scale(self.scale * factor, self.vw / 2, self.vh / 2)

    def _wheel(self, x: int, y: int, up: bool) -> None:
        self._set_scale(self.scale * (ZOOM_STEP if up else 1 / ZOOM_STEP), x, y)

    def _pan(self, dx: float, dy: float) -> None:
        self.fit = False
        self.ox, self.oy = clamp_offset(self.ox + dx, self.oy + dy, self.iw, self.ih, self.scale, self.vw, self.vh)
        self.redraw()

    def _double(self, e) -> None:
        if abs(self.scale - 1.0) < 1e-6:
            self.show_fit()
        else:
            self.show_actual(e.x, e.y)

    def _press(self, e) -> None:
        self._drag = (e.x, e.y, self.ox, self.oy)

    def _motion(self, e) -> None:
        if self._drag is None:
            return
        x, y, ox, oy = self._drag
        self.fit = False
        self.ox, self.oy = clamp_offset(ox + e.x - x, oy + e.y - y, self.iw, self.ih, self.scale, self.vw, self.vh)
        self.redraw()

    def _toggle_fullscreen(self) -> None:
        self._fullscreen = not self._fullscreen
        self.root.attributes("-fullscreen", self._fullscreen)

    def _resized(self, e) -> None:
        self.vw, self.vh = max(1, e.width), max(1, e.height)
        if self.fit:
            self.show_fit()
        else:
            self.ox, self.oy = clamp_offset(self.ox, self.oy, self.iw, self.ih, self.scale, self.vw, self.vh)
            self.redraw()


    def redraw(self) -> None:
        Image = self.Image
        region = visible_region(self.ox, self.oy, self.scale, self.iw, self.ih, self.vw, self.vh)
        self.canvas.delete("img")
        if region is not None:
            box, (x, y, w, h) = region
            piece = self.image.crop(box)
            if (w, h) != piece.size:
                resample = Image.NEAREST if self.scale >= 2 else Image.LANCZOS if self.scale < 1 else Image.BICUBIC
                piece = piece.resize((w, h), resample)
            flat = Image.new("RGBA", piece.size, BACKGROUND)
            self.photo = self.ImageTk.PhotoImage(Image.alpha_composite(flat, piece).convert("RGB"))
            self.canvas.create_image(x, y, anchor="nw", image=self.photo, tags="img")
        self.status.configure(
            text=f"{self.name}    {self.size_note}    {round(self.scale * 100)}%"
                 "        scroll: zoom   drag: move   double-click: fit / 100%   0: fit   1: actual size   esc: close")

    def run(self) -> None:
        self.root.mainloop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rbhcode.viewer", description="Show an image full size, with zoom and pan.")
    parser.add_argument("file")
    parser.add_argument("--title")
    args = parser.parse_args(argv)
    brand_process()
    try:
        Viewer(Path(args.file), args.title).run()
    except Exception as e:
        print(f"RBH Code viewer: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
