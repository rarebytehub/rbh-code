
from __future__ import annotations

from rbhcode.palette import C


def _rgb(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    return ", ".join(str(int(h[i:i + 2], 16)) for i in (0, 2, 4))


LIGHT = {
    "bg": "#EFF5FC", "bg-2": "#E2ECF8", "surface": "#FFFFFF", "surface-2": "#F3F7FD",
    "border": "rgba(84, 112, 153, 0.12)", "border-2": "rgba(84, 112, 153, 0.22)",
    "text": "#0A1220", "text-muted": "#384A63", "text-dim": "#566179",
    "accent": "#0A68D6", "accent-2": "#0B72B5", "accent-3": "#2F5FCF", "accent-4": "#2F5FCF",
    "warning": "#B7700B", "danger": "#D62F31", "success": "#0A68D6",
    "shadow-card": "0 2px 14px rgba(13,16,35,0.08), 0 1px 0 rgba(255,255,255,1) inset",
    "shadow-deep": "0 16px 48px rgba(13,16,35,0.13)",
}


def dark_tokens() -> dict[str, str]:
    return {
        "bg": C.BG, "bg-2": C.SURFACE, "surface": C.PANEL, "surface-2": C.RAISED,
        "border": "rgba(255, 255, 255, 0.08)", "border-2": "rgba(255, 255, 255, 0.14)",
        "text": C.TEXT, "text-muted": C.MUTED, "text-dim": C.DIM,
        "accent": C.PRIMARY, "accent-2": C.ACCENT, "accent-3": C.DEEP, "accent-4": C.SECONDARY,
        "warning": C.WARNING, "danger": C.ERROR, "success": C.SUCCESS,
        "shadow-card": "0 1px 3px rgba(0,0,0,0.30)", "shadow-deep": "0 12px 32px rgba(0,0,0,0.35)",
    }


def _block(selector: str, tokens: dict[str, str]) -> str:
    lines = [f"  --{k}: {v};" for k, v in tokens.items()]
    lines.append(f"  --accent-rgb: {_rgb(tokens['accent'])};")
    lines.append(f"  --danger-rgb: {_rgb(tokens['danger'])};")
    lines.append(f"  --warning-rgb: {_rgb(tokens['warning'])};")
    return f"{selector} {{\n" + "\n".join(lines) + "\n}\n"


def theme_css() -> str:
    dark = dark_tokens()
    return (
        "/* Generated from rbhcode/palette.py (Rare Byte Hub design system). Do not edit. */\n"
        + _block(":root", {**dark, "color-scheme": "dark"})
        + _block(':root[data-theme="light"]', {**LIGHT, "color-scheme": "light"})
    )
