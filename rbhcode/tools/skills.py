
from __future__ import annotations

from typing import Any

from rbhcode.skills import bundled_files, discover_skills, read_skill_file, render_body
from rbhcode.tools.base import Permission, Tool, ToolContext, ToolError


class UseSkillTool(Tool):
    name = "use_skill"
    description = (
        "Load a skill (packaged instructions) named in the 'Skills' list of the system prompt, then follow what "
        "it returns. `arguments`: the user's request for it. `file`: a supporting file the instructions mention, "
        "relative to the skill folder. Normal permissions still apply to everything you do afterwards."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill name, as listed under Skills"},
            "arguments": {"type": "string", "description": "The request or input to run the skill on (optional)"},
            "file": {"type": "string", "description": "Supporting file to read, relative to the skill folder (optional)"},
        },
        "required": ["name"],
    }
    permission = Permission.READ

    def summarize(self, args: dict[str, Any]) -> str:
        name = str(args.get("name", "")).strip()
        return f"{name}  {args['file']}" if args.get("file") else name

    def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        skills = discover_skills(ctx.workspace)
        name = str(args["name"]).strip().lstrip("/")
        skill = skills.get(name)
        if skill is None or not skill.model_invocable:
            if skill is not None:
                raise ToolError(f"Skill '{skill.name}' can only be run by the user (with /{skill.name}).")
            available = ", ".join(s.name for s in skills.model_visible())
            raise ToolError(f"Unknown skill '{name}'. " + (f"Available skills: {available}" if available else "No skills are installed."))
        if args.get("file"):
            try:
                content = read_skill_file(skill, str(args["file"]))
            except ValueError as e:
                raise ToolError(str(e)) from None
            return f"{skill.name}/{str(args['file']).strip()}:\n\n{content}"
        files = bundled_files(skill)
        out = [
            f"Skill: {skill.name} ({skill.source} skill, folder: {skill.directory})",
            "Follow these instructions for the user's request. Your normal rules and permissions still apply.",
            "",
            render_body(skill, str(args.get("arguments") or "")),
        ]
        if files:
            shown = files[:40]
            out += ["", "Supporting files (read one with use_skill file=...; scripts can be run from their folder path):"]
            out += [f"- {f}" for f in shown] + (["- ..."] if len(files) > len(shown) else [])
        return "\n".join(out)
