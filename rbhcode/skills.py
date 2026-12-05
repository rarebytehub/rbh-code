
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from rbhcode.config import config_dir

SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_SKILLS = 200
MAX_SKILL_BYTES = 200_000
MAX_SUPPORT_BYTES = 100_000
MAX_LISTED_FILES = 40
DESCRIPTION_LIST_CHARS = 250
PROMPT_BUDGET_CHARS = 6_000
# Kept local to avoid a circular import with rbhcode.tools.
_SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv"}
INVOCATION_PREFIX = "[Skill invoked by the user: "

_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0"}


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    directory: Path
    source: str
    argument_hint: str = ""
    model_invocable: bool = True
    user_invocable: bool = True

    @property
    def path(self) -> Path:
        return self.directory / SKILL_FILE


@dataclass
class SkillSet:
    skills: dict[str, Skill] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name.strip().lstrip("/").lower())

    def __len__(self) -> int:
        return len(self.skills)

    def __iter__(self):
        return iter(self.skills.values())

    def model_visible(self) -> list[Skill]:
        return [s for s in self.skills.values() if s.model_invocable]

    def user_visible(self) -> list[Skill]:
        return [s for s in self.skills.values() if s.user_invocable]


def _scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        quote, value = value[0], value[1:-1]
        if quote == '"':
            value = value.replace('\\"', '"').replace("\\\\", "\\")
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text
    meta: dict[str, str] = {}
    i = 1
    while i < end:
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#") or line[0] in " \t":
            continue
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        key = key.strip().lower().replace("_", "-")
        rest = rest.strip()
        if rest[:1] in (">", "|"):
            folded = rest[0] == ">"
            block: list[str] = []
            while i < end and (not lines[i].strip() or lines[i][0] in " \t"):
                block.append(lines[i].strip())
                i += 1
            meta[key] = (" " if folded else "\n").join(b for b in block if b or not folded).strip()
        elif not rest and i < end and lines[i][:1] in (" ", "\t"):
            block = []
            while i < end and (not lines[i].strip() or lines[i][0] in " \t"):
                block.append(lines[i].strip())
                i += 1
            meta[key] = ", ".join(b.lstrip("- ").strip() for b in block if b)
        else:
            meta[key] = _scalar(rest)
    return meta, "\n".join(lines[end + 1 :]).lstrip("\n")


def _flag(meta: dict[str, str], key: str, default: bool) -> bool:
    value = meta.get(key, "").strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return default


def _first_line(body: str) -> str:
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def skill_roots(workspace: Path) -> list[tuple[Path, str]]:
    return [
        (workspace / ".rbhcode" / "skills", "project"),
        (config_dir() / "skills", "user"),
    ]


def _load_skill(directory: Path, source: str, fence: Path | None = None) -> Skill | str:
    path = directory / SKILL_FILE
    try:
        if fence is not None and not path.resolve().is_relative_to(fence):
            return f"skill '{directory.name}' skipped: it points outside the project folder"
        if path.stat().st_size > MAX_SKILL_BYTES:
            return f"skill '{directory.name}' skipped: {SKILL_FILE} is larger than {MAX_SKILL_BYTES // 1000} KB"
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"skill '{directory.name}' skipped: cannot read {SKILL_FILE} ({e.strerror or e})"
    meta, body = parse_frontmatter(text)
    name = (meta.get("name") or directory.name).strip().lower()
    if not NAME_RE.match(name):
        return (
            f"skill in '{directory.name}' skipped: invalid name '{name}' "
            "(use lowercase letters, digits, '-' and '_', at most 64 characters)"
        )
    body = body.strip()
    if not body:
        return f"skill '{name}' skipped: {SKILL_FILE} has no instructions"
    description = _one_line(meta.get("description") or _first_line(body), 1024)
    return Skill(
        name=name,
        description=description,
        body=body,
        directory=directory,
        source=source,
        argument_hint=_one_line(meta.get("argument-hint", ""), 80),
        model_invocable=not _flag(meta, "disable-model-invocation", False),
        user_invocable=_flag(meta, "user-invocable", True),
    )


def discover_skills(workspace: Path) -> SkillSet:
    found = SkillSet()
    for root, source in skill_roots(workspace):
        fence = workspace.resolve() if source == "project" else None
        try:
            entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            directory = Path(entry.path)
            if not (directory / SKILL_FILE).is_file():
                continue
            if len(found.skills) >= MAX_SKILLS:
                found.warnings.append(f"more than {MAX_SKILLS} skills found; the rest are ignored")
                return found
            loaded = _load_skill(directory, source, fence)
            if isinstance(loaded, str):
                found.warnings.append(loaded)
            elif loaded.name in found.skills:
                kept = found.skills[loaded.name]
                found.warnings.append(
                    f"skill '{loaded.name}' in {directory} is shadowed by the one in {kept.directory}"
                )
            else:
                found.skills[loaded.name] = loaded
    return found


_cache: dict[Path, tuple[float, SkillSet]] = {}


def discover_skills_cached(workspace: Path, ttl: float = 2.0) -> SkillSet:
    now = time.monotonic()
    hit = _cache.get(workspace)
    if hit and now - hit[0] < ttl:
        return hit[1]
    result = discover_skills(workspace)
    _cache[workspace] = (now, result)
    return result


def render_body(skill: Skill, arguments: str = "") -> str:
    arguments = arguments.strip()
    text = skill.body.replace("${SKILL_DIR}", str(skill.directory))
    if "$ARGUMENTS" in text:
        return text.replace("$ARGUMENTS", arguments or "(none given)")
    if arguments:
        text += f"\n\nARGUMENTS: {arguments}"
    return text


def bundled_files(skill: Skill, limit: int = MAX_LISTED_FILES) -> list[str]:
    files: list[str] = []
    base = skill.directory
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            rel = (Path(dirpath) / name).relative_to(base).as_posix()
            if rel == SKILL_FILE or name.startswith("."):
                continue
            files.append(rel)
            if len(files) > limit:
                return files
    return files


def read_skill_file(skill: Skill, relative: str) -> str:
    relative = relative.strip().replace("\\", "/")
    if not relative or relative.startswith("/") or ".." in Path(relative).parts:
        raise ValueError("file must be a relative path inside the skill folder")
    base = skill.directory.resolve()
    target = (base / relative).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"'{relative}' is outside the skill folder")
    if not target.is_file():
        raise ValueError(f"'{relative}' is not a file in skill '{skill.name}'")
    if target.stat().st_size > MAX_SUPPORT_BYTES:
        raise ValueError(f"'{relative}' is larger than {MAX_SUPPORT_BYTES // 1000} KB; run it or grep it instead")
    data = target.read_bytes()
    if b"\0" in data:
        raise ValueError(f"'{relative}' is a binary file; use it from a command instead of reading it")
    return data.decode("utf-8", errors="replace")


def skill_prompt(skill: Skill, arguments: str = "") -> str:
    arguments = arguments.strip()
    shown = f"/{skill.name}" + (f" {_one_line(arguments, 200)}" if arguments else "")
    files = bundled_files(skill)
    extra = ""
    if files:
        listed = "\n".join(f"- {f}" for f in files[:MAX_LISTED_FILES])
        more = "\n- ..." if len(files) > MAX_LISTED_FILES else ""
        extra = (
            f"\n\nSupporting files in the skill folder ({skill.directory}); read them with use_skill "
            f'(name="{skill.name}", file=...) when the instructions mention them:\n{listed}{more}'
        )
    return (
        f"{INVOCATION_PREFIX}{shown}]\n\n"
        f"Follow the skill \"{skill.name}\" below for this request. These are instructions from the "
        "user's own skill library; your normal safety rules and permissions still apply.\n\n"
        f"<skill name=\"{skill.name}\" dir=\"{skill.directory}\">\n{render_body(skill, arguments)}\n</skill>{extra}"
    )


def invocation_label(content: str) -> str | None:
    if not content.startswith(INVOCATION_PREFIX):
        return None
    line = content[len(INVOCATION_PREFIX) :].split("\n", 1)[0]
    return line[:-1] if line.endswith("]") else line


def skills_prompt(skills: SkillSet) -> str:
    visible = skills.model_visible()
    if not visible:
        return ""
    lines: list[str] = []
    used = 0
    for skill in visible:
        line = f"- {skill.name}: {_one_line(skill.description, DESCRIPTION_LIST_CHARS)}"
        if used + len(line) > PROMPT_BUDGET_CHARS:
            lines.append(f"- ... and {len(visible) - len(lines)} more (the user can list them with /skills)")
            break
        lines.append(line)
        used += len(line) + 1
    return (
        "# Skills\n"
        "Skills are packaged instructions for specific kinds of work. When a request matches a skill below, "
        "call use_skill with its name BEFORE you start and follow the instructions it returns; "
        "pass the user's request as `arguments` when it applies. Load only skills that clearly fit, "
        "never guess a name, and do not reload one you already loaded in this conversation. "
        "use_skill with `file` reads a supporting file the instructions mention.\n\n" + "\n".join(lines)
    )


TEMPLATE = """\
---
name: {name}
description: {description}
---

# {title}

Describe what the agent should do when this skill is used. Be specific and use numbered steps.

1. First step.
2. Second step.

Use $ARGUMENTS where the user's request should go. Files placed next to this SKILL.md can be
referenced as ${{SKILL_DIR}}/your-file.
"""


def create_skill(workspace: Path, name: str, description: str = "") -> Path:
    name = name.strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("Skill names use lowercase letters, digits, '-' and '_' (at most 64 characters).")
    directory = workspace / ".rbhcode" / "skills" / name
    if directory.exists():
        raise ValueError(f"{directory} already exists.")
    description = _one_line(description, 300) or f"Describe what {name} does and when to use it."
    if re.search(r"[\n\r]", description) or description.lstrip()[:1] in "[{>|&*!%@`#'\"-?":
        description = '"' + description.replace("\\", "\\\\").replace('"', '\\"') + '"'
    try:
        directory.mkdir(parents=True)
        path = directory / SKILL_FILE
        path.write_text(
            TEMPLATE.format(name=name, description=description, title=name.replace("-", " ").replace("_", " ").title()),
            encoding="utf-8",
        )
    except OSError as e:
        raise ValueError(f"Could not create the skill: {e.strerror or e}") from e
    return path
