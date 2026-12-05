
from __future__ import annotations

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.style import Style
from rich.text import Text

from rbhcode.palette import LOGO, PRIMARY_ICONS, SEP, C, icons

BRAND = "Rare Byte Hub"
BUILT_BY = f"Built by {BRAND}"
COPYRIGHT = f"© 2026 {BRAND}"
WEBSITE = "https://rarebytehub.com"
TAGLINE = "A modular AI coding agent for the terminal."


def brand_name(bold: bool = True) -> Text:
    out = Text(no_wrap=True)
    weight = "bold " if bold else ""
    for part, color in (("Rare ", C.WORDMARK), ("Byte", C.PRIMARY), (" Hub", C.WORDMARK)):
        out.append(part, style=f"{weight}{color}")
    return out


def credit_text() -> Text:
    out = Text(no_wrap=True)
    out.append("Built by ", style=C.DIM)
    out.append_text(brand_name())
    return out


def website_text(tui: bool = False) -> Text:
    out = Text(no_wrap=True)
    arrow = "↗ " if icons() is PRIMARY_ICONS else "> "
    out.append(arrow, style=C.DIM)
    if tui:
        link = Style(color=C.ACCENT, underline=True, meta={"open_url": WEBSITE})
    else:
        link = Style(color=C.ACCENT, underline=True, link=WEBSITE)
    out.append(WEBSITE, style=link)
    if tui:
        out.append("  ")
        out.append("[copy]", style=Style(color=C.DIM, meta={"copy_text": WEBSITE}))
    return out


def about_renderable(version: str, tui: bool = False) -> Panel:
    title = Text(no_wrap=True)
    title.append(f"{LOGO} RBH Code", style=f"bold {C.PRIMARY}")
    title.append(f"  {SEP}  v{version}", style=C.DIM)
    body = Group(
        title,
        Text(TAGLINE, style=C.MUTED),
        Text(""),
        credit_text(),
        website_text(tui),
        Text(COPYRIGHT, style=C.DIM),
    )
    return Panel(body, title=f"[{C.DIM}]about[/]", title_align="left", border_style=C.BORDER_STRONG,
                 box=box.ROUNDED, padding=(1, 2), expand=False)
