
from __future__ import annotations

from pygments.style import Style
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, Punctuation, String, Token
from textual.theme import Theme

from rbhcode.palette import LOGO, MODE_HELP, MODE_STYLES, PROMPT, SEP, SPINNER, C  # noqa: F401
from rbhcode.tui.palettes import PALETTES

DEFAULT_THEME = "rbh-code"

RBHCODE = Theme(
    name=DEFAULT_THEME,
    primary=C.PRIMARY,
    secondary=C.SECONDARY,
    accent=C.ACCENT,
    warning=C.WARNING,
    error=C.ERROR,
    success=C.SUCCESS,
    foreground=C.TEXT,
    background=C.BG,
    surface=C.SURFACE,
    panel=C.PANEL,
    dark=True,
    variables={
        "border": C.BORDER_STRONG,
        "border-blurred": C.BORDER,
        "block-cursor-background": C.PRIMARY,
        "block-cursor-foreground": C.BG,
        "input-selection-background": f"{C.PRIMARY} 30%",
        "input-cursor-background": C.PRIMARY,
        "input-cursor-foreground": C.BG,
        "footer-key-foreground": C.PRIMARY,
        "scrollbar": C.BORDER,
        "scrollbar-hover": C.BORDER_STRONG,
        "scrollbar-active": C.PRIMARY,
        "scrollbar-background": C.BG,
        "scrollbar-background-hover": C.BG,
        "scrollbar-background-active": C.BG,
        "link-style": "none",
        "link-style-hover": "bold",
        "link-background-hover": "transparent",
        "markdown-h1-color": C.PRIMARY,
        "markdown-h1-background": "transparent",
        "markdown-h1-text-style": "bold",
        "markdown-h2-color": C.PRIMARY,
        "markdown-h2-background": "transparent",
        "markdown-h2-text-style": "bold",
        "markdown-h3-color": C.SECONDARY,
        "markdown-h3-background": "transparent",
        "markdown-h3-text-style": "bold",
        "markdown-h4-color": C.TEXT,
        "markdown-h4-background": "transparent",
        "markdown-h4-text-style": "bold",
        "markdown-h5-color": C.MUTED,
        "markdown-h5-background": "transparent",
        "markdown-h5-text-style": "bold",
        "markdown-h6-color": C.MUTED,
        "markdown-h6-background": "transparent",
        "markdown-h6-text-style": "none",
    },
)


class RBHCodeStyle(Style):
    background_color = C.BG
    default_style = ""
    styles = {
        Token: "#CDD6F4",
        Comment: "italic #7F849C",
        Keyword: "#CBA6F7",
        Keyword.Type: "#CBA6F7",
        Name.Builtin: "#CBA6F7",
        Name.Function: "#89B4FA",
        Name.Class: "#89B4FA",
        Name.Decorator: "#F9E2AF",
        Name.Variable: "#89DCEB",
        Name.Attribute: "#89DCEB",
        Name.Tag: "#F38BA8",
        Name.Constant: "#CBA6F7",
        String: "#7DD3FC",
        String.Regex: "#A6B8E8",
        Number: "#FAB387",
        Operator: "#A6B8E8",
        Punctuation: "#A6B8E8",
        Generic.Deleted: "#F38BA8",
        Generic.Inserted: "#7DD3FC",
        Generic.Heading: "bold #89B4FA",
        Generic.Subheading: "bold #89B4FA",
        Generic.Emph: "italic",
        Generic.Strong: "bold",
    }


CODE_THEME = RBHCodeStyle
CODE_BACKGROUND = C.BG


def _mix(a: str, b: str, amount: float) -> str:
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(ca, cb))


def _build(name: str, c: dict[str, str]) -> Theme:
    border_strong = _mix(c["border"], c["text"], 0.18)
    return Theme(
        name=name,
        primary=c["primary"], secondary=c["secondary"], accent=c["accent"],
        warning=c["warning"], error=c["error"], success=c["success"],
        foreground=c["text"], background=c["bg"], surface=c["surface"], panel=c["panel"],
        dark=True,
        variables={
            "border": border_strong,
            "border-blurred": c["border"],
            "block-cursor-background": c["primary"],
            "block-cursor-foreground": c["bg"],
            "input-selection-background": f"{c['primary']} 30%",
            "input-cursor-background": c["primary"],
            "input-cursor-foreground": c["bg"],
            "footer-key-foreground": c["primary"],
            "scrollbar": c["border"],
            "scrollbar-hover": border_strong,
            "scrollbar-active": c["primary"],
            "scrollbar-background": c["bg"],
            "scrollbar-background-hover": c["bg"],
            "scrollbar-background-active": c["bg"],
            "link-style": "none",
            "link-style-hover": "bold",
            "link-background-hover": "transparent",
            "markdown-h1-color": c["primary"],
            "markdown-h1-background": "transparent",
            "markdown-h1-text-style": "bold",
            "markdown-h2-color": c["primary"],
            "markdown-h2-background": "transparent",
            "markdown-h2-text-style": "bold",
            "markdown-h3-color": c["secondary"],
            "markdown-h3-background": "transparent",
            "markdown-h3-text-style": "bold",
            "markdown-h4-color": c["text"],
            "markdown-h4-background": "transparent",
            "markdown-h4-text-style": "bold",
            "markdown-h5-color": c["muted"],
            "markdown-h5-background": "transparent",
            "markdown-h5-text-style": "bold",
            "markdown-h6-color": c["muted"],
            "markdown-h6-background": "transparent",
            "markdown-h6-text-style": "none",
        },
    )


THEMES: list[Theme] = [RBHCODE] + [_build(name, colors) for name, colors in PALETTES.items()]
THEME_NAMES: frozenset[str] = frozenset(t.name for t in THEMES)

_RENAMED = {
    "rbh-code-dark": DEFAULT_THEME,
    "rbhcode": DEFAULT_THEME,
    "rbhcode-dark": DEFAULT_THEME,
    "textual-dark": DEFAULT_THEME,
    "catppuccin-mocha": "catppuccin",
    "atom-one-dark": "atom",
    "solarized-dark": "solarized",
    "rose-pine-moon": "rose-pine",
    "flexoki": DEFAULT_THEME,
}


def resolve_theme(name: str | None) -> str:
    if not name:
        return DEFAULT_THEME
    name = name.strip().lower()
    name = _RENAMED.get(name, name)
    return name if name in THEME_NAMES else DEFAULT_THEME
