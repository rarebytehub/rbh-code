
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Mapping
from urllib.parse import urlparse

AUTO = "auto"
LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
EFFORT_CHOICES = (AUTO, *LEVELS)
_RANK = {level: index for index, level in enumerate(LEVELS)}

EFFORT_LABELS = {
    AUTO: "Auto",
    "none": "Off",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra high",
    "max": "Max",
}

_ALIASES = {
    "": AUTO,
    "auto": AUTO,
    "default": AUTO,
    "model-default": AUTO,
    "none": "none",
    "off": "none",
    "no": "none",
    "disabled": "none",
    "minimal": "minimal",
    "minimum": "minimal",
    "min": "minimal",
    "low": "low",
    "medium": "medium",
    "normal": "medium",
    "med": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "x-high": "xhigh",
    "extra-high": "xhigh",
    "very-high": "xhigh",
    "max": "max",
    "maximum": "max",
    "highest": "max",
    "ultra": "max",
}
_SEPARATORS = re.compile(r"[\s_]+")

_FIVE = ("low", "medium", "high", "xhigh", "max")
_FOUR = ("low", "medium", "high", "max")
_THREE = ("low", "medium", "high")
_GEMINI_LEVELS = ("minimal", "low", "medium", "high")
_ANTHROPIC_BUDGET_LEVELS = ("none", "low", "medium", "high")
_ANTHROPIC_BUDGETS = {"none": 0, "low": 1024, "medium": 4096, "high": 16384}

_VERSION_DOT = re.compile(r"(?<=\d)\.(?=\d)")
_CLAUDE_NEW = re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:-(\d{1,2}))?(?!\d)")
_CLAUDE_OLD = re.compile(r"claude-(\d+)-(\d{1,2})-(opus|sonnet|haiku|fable|mythos)(?![a-z])")
_GPT = re.compile(r"gpt-(\d+)(?:-(\d{1,2}))?(?!\d)")
_O_SERIES = re.compile(r"o([134])(?:-(.+))?$")
_REJECTION = re.compile(r"(?<!\d)400(?!\d)|invalid|unsupported|not supported|unknown|unrecognized|unexpected")

_GOOGLE_HOST_SUFFIXES = ("generativelanguage.googleapis.com", "aiplatform.googleapis.com")


@dataclass(frozen=True, slots=True)
class EffortSupport:
    levels: tuple[str, ...] = ()
    default: str | None = None
    mode: str = "none"
    budgets: Mapping[str, int] = field(default_factory=dict)
    default_note: str = ""
    thinking_mode: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "budgets", MappingProxyType(dict(self.budgets)))

    @property
    def supported(self) -> bool:
        return bool(self.levels)


_NONE = EffortSupport()


def _effort(levels: tuple[str, ...], default: str) -> EffortSupport:
    return EffortSupport(levels, default, "effort")


def _level(levels: tuple[str, ...], default: str) -> EffortSupport:
    return EffortSupport(levels, default, "level")


def _anthropic_effort(levels: tuple[str, ...], default: str, thinking: str) -> EffortSupport:
    return EffortSupport(levels, default, "effort", _ANTHROPIC_BUDGETS, "", thinking)


_CLAUDE_BUDGET = EffortSupport(_ANTHROPIC_BUDGET_LEVELS, "none", "budget", _ANTHROPIC_BUDGETS)
_CLAUDE_OPUS_4_5 = _anthropic_effort(_THREE, "high", "enabled")
_CLAUDE_FOUR_HIGH = _anthropic_effort(_FOUR, "high", "adaptive")
_CLAUDE_FIVE_HIGH = _anthropic_effort(_FIVE, "high", "adaptive")
_CLAUDE_FIVE_MEDIUM = _anthropic_effort(_FIVE, "medium", "adaptive")

_EFFORT_THREE_MEDIUM = _effort(_THREE, "medium")
_EFFORT_HIGH_ONLY = _effort(("high",), "high")
_XAI_FOUR_HIGH = _effort(("low", "medium", "high", "xhigh"), "high")

_GEMINI_25_BUDGETS = {"none": 0, "low": 1024, "medium": 8192, "high": 24576}
_GEMINI_25_PRO = EffortSupport(_THREE, None, "budget", {"low": 1024, "medium": 8192, "high": 32768}, "dynamic")
_GEMINI_25_FLASH_LITE = EffortSupport(_ANTHROPIC_BUDGET_LEVELS, "none", "budget", _GEMINI_25_BUDGETS)
_GEMINI_25_FLASH = EffortSupport(_ANTHROPIC_BUDGET_LEVELS, None, "budget", _GEMINI_25_BUDGETS, "dynamic")

# Order matters: the first row with a matching fragment wins.
_GEMINI_3_RULES = (
    (("3-8-flash",), _level(_THREE, "medium"), None),
    (("3-5-flash-lite",), _level(_GEMINI_LEVELS, "minimal"), None),
    (("3-6-flash", "3-5-flash"), _level(_GEMINI_LEVELS, "medium"), None),
    (("3-1-flash-lite",), _level(_GEMINI_LEVELS, "minimal"), _level(("minimal", "high"), "minimal")),
    (("3-1-pro",), _level(_THREE, "high"), _level(("high",), "high")),
    (("3-1-flash", "3-flash"), _level(_GEMINI_LEVELS, "high"), None),
    (("3-pro",), _level(("low", "high"), "high"), _level(("high",), "high")),
)


def canonical_effort(value: Any) -> str | None:
    if value is None:
        return None
    text = _SEPARATORS.sub("-", str(value).strip().lower())
    if text in _ALIASES:
        return _ALIASES[text]
    raise ValueError(f"unknown reasoning effort '{value}'")


def normalize_effort(value: Any) -> str | None:
    try:
        return canonical_effort(value)
    except ValueError:
        return None


def effort_choices() -> tuple[str, ...]:
    return EFFORT_CHOICES


def effort_label(value: str | None) -> str:
    return EFFORT_LABELS.get(normalize_effort(value) or AUTO, "Auto")


@lru_cache(maxsize=1024)
def model_name(model: str) -> str:
    name = (model or "").strip().lower().rsplit("/", 1)[-1]
    name = name.split("@", 1)[0].replace(":", "-")
    return _VERSION_DOT.sub("-", name)


@lru_cache(maxsize=128)
def _provider_host(base_url: str) -> str:
    try:
        return (urlparse(base_url or "").hostname or "").lower()
    except ValueError:
        return ""


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _has_prefix(name: str, *prefixes: str) -> bool:
    return any(name.startswith(p) and not name[len(p):len(p) + 1].isdigit() for p in prefixes)


def is_openrouter(provider_name: str = "", base_url: str = "") -> bool:
    return (provider_name or "").lower() == "openrouter" or _host_is(_provider_host(base_url), "openrouter.ai")


def _parse_claude(name: str) -> tuple[str, tuple[int, int]] | None:
    match = _CLAUDE_NEW.search(name)
    if match is not None:
        return match.group(1), (int(match.group(2)), int(match.group(3) or 0))
    match = _CLAUDE_OLD.search(name)
    if match is not None:
        return match.group(3), (int(match.group(1)), int(match.group(2)))
    return None


def anthropic_support(model: str) -> EffortSupport:
    parsed = _parse_claude(model_name(model))
    if parsed is None:
        return _NONE
    family, version = parsed

    if family in ("fable", "mythos"):
        return _CLAUDE_FIVE_HIGH
    if family == "haiku":
        if version >= (5, 5):
            return _CLAUDE_FIVE_MEDIUM
        return _CLAUDE_BUDGET if version == (4, 5) else _NONE
    if family == "opus":
        if version == (4, 5):
            return _CLAUDE_OPUS_4_5
        if version == (4, 6):
            return _CLAUDE_FOUR_HIGH
        if version >= (5, 5):
            return _CLAUDE_FIVE_MEDIUM
        if version >= (4, 7):
            return _CLAUDE_FIVE_HIGH
        return _CLAUDE_BUDGET if version >= (4, 0) else _NONE
    if version == (4, 6):
        return _CLAUDE_FOUR_HIGH
    if version >= (4, 7):
        return _CLAUDE_FIVE_HIGH
    return _CLAUDE_BUDGET if version >= (3, 7) else _NONE


def retains_thinking(model: str) -> bool:
    parsed = _parse_claude(model_name(model))
    if parsed is None:
        return False
    family, version = parsed
    if family in ("fable", "mythos"):
        return True
    if family == "opus":
        return version >= (4, 5)
    if family == "sonnet":
        return version >= (4, 6)
    return False


_GPT_NEXT = _effort(_FIVE, "medium")
_GPT_PRO_5_2 = _effort(("medium", "high", "xhigh"), "medium")
_GPT_5_2 = _effort(("none", "low", "medium", "high", "xhigh"), "medium")
_GPT_5_1_CODEX_MAX = _effort(("low", "medium", "high", "xhigh"), "medium")
_GPT_5_1 = _effort(("none", "low", "medium", "high"), "none")
_GPT_5 = _effort(("minimal", "low", "medium", "high"), "medium")


def _openai_gpt_support(name: str) -> EffortSupport:
    match = _GPT.match(name)
    if match is None or "chat" in name:
        return _NONE
    major = int(match.group(1))
    if major >= 6:
        return _GPT_NEXT
    if major != 5:
        return _NONE
    version = (major, int(match.group(2) or 0))
    if "-pro" in name:
        return _GPT_PRO_5_2 if version >= (5, 2) else _EFFORT_HIGH_ONLY
    if version >= (5, 2):
        return _GPT_5_2
    if version == (5, 1):
        if "codex-max" in name:
            return _GPT_5_1_CODEX_MAX
        if "codex" in name:
            return _EFFORT_THREE_MEDIUM
        return _GPT_5_1
    return _GPT_5


def _openai_o_support(match: re.Match[str]) -> EffortSupport:
    variant = match.group(2) or ""
    if match.group(1) == "1" and variant.startswith(("mini", "preview")):
        return _NONE
    return _EFFORT_HIGH_ONLY if "pro" in variant else _EFFORT_THREE_MEDIUM


def _xai_support(name: str) -> EffortSupport:
    if not name.startswith("grok"):
        return _NONE
    if _has_prefix(name, "grok-4-7", "grok-4-6", "grok-4-20-multi-agent"):
        return _XAI_FOUR_HIGH
    if _has_prefix(name, "grok-4-5"):
        return _effort(_THREE, "high")
    if _has_prefix(name, "grok-4-3"):
        return _effort(("none", "low", "medium"), "low")
    if _has_prefix(name, "grok-3-mini"):
        return _effort(("low", "high"), "low")
    return _NONE


def _groq_support(name: str) -> EffortSupport:
    if "gpt-oss" in name:
        return _EFFORT_THREE_MEDIUM
    if _has_prefix(name, "qwen3-8"):
        return _effort(("none", "low", "medium", "high"), "none")
    return _NONE


def _deepseek_support(name: str) -> EffortSupport:
    if "reason" in name or name.startswith("deepseek-r"):
        return _effort(("low", "medium", "high", "max"), "high")
    if _has_prefix(name, "deepseek-v4", "deepseek-flash"):
        return _effort(("none", "low", "medium", "high", "xhigh", "max"), "high")
    if _has_prefix(name, "deepseek-v3"):
        return _effort(("low", "medium", "high", "max"), "high")
    return _NONE


def openai_support(model: str, provider_name: str = "", base_url: str = "") -> EffortSupport:
    name = model_name(model)
    vendor = (provider_name or "").lower()
    host = _provider_host(base_url)
    if name.startswith("grok") or vendor == "xai" or _host_is(host, "x.ai"):
        support = _xai_support(name)
        if support.supported:
            return support
    if vendor == "groq" or _host_is(host, "groq.com"):
        support = _groq_support(name)
        if support.supported:
            return support
    if name.startswith("deepseek") or vendor == "deepseek" or _host_is(host, "deepseek.com"):
        support = _deepseek_support(name)
        if support.supported:
            return support
    if name.startswith("claude"):
        return anthropic_support(name)
    if name.startswith("gemini"):
        return gemini_support(name)
    if "gpt-oss" in name:
        return _EFFORT_THREE_MEDIUM
    match = _O_SERIES.match(name)
    if match is not None:
        return _openai_o_support(match)
    if name.startswith("gpt-"):
        return _openai_gpt_support(name)
    return _NONE


def gemini_support(model: str) -> EffortSupport:
    name = model_name(model)
    if not name.startswith("gemini"):
        return _NONE
    if _has_prefix(name, "gemini-4"):
        if "neon" in name or "hydrogen" in name:
            return _level(("low", "medium", "high", "xhigh"), "high")
        return _level(_THREE, "medium")
    if _has_prefix(name, "gemini-3"):
        for fragments, support, image_support in _GEMINI_3_RULES:
            if any(fragment in name for fragment in fragments):
                return image_support if image_support is not None and "image" in name else support
        return _level(_THREE, "high")
    if _has_prefix(name, "gemini-2-5"):
        if "pro" in name:
            return _GEMINI_25_PRO
        if "flash-lite" in name:
            return _GEMINI_25_FLASH_LITE
        if "flash" in name:
            return _GEMINI_25_FLASH
    return _NONE


@lru_cache(maxsize=512)
def support_for(provider_type: str, model: str, *, provider_name: str = "", base_url: str = "") -> EffortSupport:
    api_type = (provider_type or "").lower()
    if api_type == "anthropic":
        return anthropic_support(model)
    if api_type == "gemini":
        return gemini_support(model)
    if api_type == "openai":
        if _provider_host(base_url).endswith(_GOOGLE_HOST_SUFFIXES):
            return gemini_support(model)
        return openai_support(model, provider_name, base_url)
    return _NONE


def resolve_effort(requested: Any, support: EffortSupport) -> str | None:
    if not support.levels:
        return None
    value = normalize_effort(requested)
    if value is None or value == AUTO:
        return None
    if value in support.levels:
        return value
    target = _RANK[value]
    return min(support.levels, key=lambda level: (abs(_RANK[level] - target), _RANK[level]))


def _is_unset(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def selection_for(model: str, *, provider_effort: Any = None, model_efforts: dict[str, Any] | None = None,
                  global_effort: Any = None, provider_name: str = "") -> str:
    overrides = model_efforts or {}
    for key in ((f"{provider_name}/{model}", model) if provider_name else (model,)):
        if key in overrides:
            return normalize_effort(overrides[key]) or AUTO
    if not _is_unset(provider_effort):
        return normalize_effort(provider_effort) or AUTO
    return normalize_effort(global_effort) or AUTO


def updated_model_efforts(overrides: Mapping[str, Any] | None, model: str, choice: str, effective: str | None, *,
                          provider_name: str = "", provider_effort: Any = None,
                          global_effort: Any = None) -> dict[str, Any]:
    result = dict(overrides or {})
    qualified = f"{provider_name}/{model}" if provider_name else ""
    if choice != AUTO:
        result[model] = effective or choice
        result.pop(qualified, None)
        return result
    result.pop(model, None)
    result.pop(qualified, None)
    inherited = selection_for(model, provider_effort=provider_effort, model_efforts=result,
                              global_effort=global_effort, provider_name=provider_name)
    if inherited != AUTO:
        result[model] = AUTO
    return result


def effort_display(info: Mapping[str, Any]) -> str:
    if not info.get("supported"):
        return ""
    effective = info.get("effective")
    if effective:
        return str(effective)
    default = info.get("default")
    return f"auto ({default})" if default else AUTO


def default_text(support: EffortSupport) -> str:
    return support.default or support.default_note or ""


def describe(support: EffortSupport, requested: Any = None, effective: str | None = None) -> dict[str, Any]:
    return {
        "levels": list(support.levels),
        "default": support.default or "",
        "default_note": support.default_note or support.default or "",
        "default_text": default_text(support),
        "mode": support.mode,
        "requested": normalize_effort(requested) or AUTO,
        "effective": effective or "",
        "supported": support.supported,
    }


def model_effort_info(provider_type: str, model: str, *, provider_name: str = "", base_url: str = "",
                      provider_effort: Any = None, model_efforts: dict[str, Any] | None = None,
                      global_effort: Any = None) -> dict[str, Any]:
    support = support_for(provider_type, model, provider_name=provider_name, base_url=base_url)
    requested = selection_for(model, provider_effort=provider_effort, model_efforts=model_efforts,
                              global_effort=global_effort, provider_name=provider_name)
    return describe(support, requested, resolve_effort(requested, support))


def effort_error(error: BaseException, *needles: str) -> bool:
    text = str(error).lower()
    return any(needle.lower() in text for needle in needles) and _REJECTION.search(text) is not None
