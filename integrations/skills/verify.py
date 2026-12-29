"""Static checks for the Dawnfold cross-agent skill package.

This script only reads the documentation files next to it. It never starts
Dawnfold, runs an MCP server, calls a host, or edits anything.

Usage: python integrations/skills/verify.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_DIR = ROOT / "dawnfold"
SKILL = SKILL_DIR / "SKILL.md"
HOSTS = {
    "codex.md": (
        "$HOME\\.agents\\skills",
        "~/.agents/skills",
        "codex mcp add dawnfold -- python -m patchcue.mcp",
        "[mcp_servers.dawnfold]",
        "mcp__dawnfold__dawnfold_today",
        "AGENTS.md",
        "dawnfold today --json",
        "python -m patchcue today --json",
    ),
    "claude-code.md": (
        "~/.claude/skills",
        "claude mcp add --transport stdio --scope user dawnfold -- python -m patchcue.mcp",
        "mcpServers",
        "mcp__dawnfold__dawnfold_today",
        "CLAUDE.md",
        "dawnfold today --json",
        "python -m patchcue today --json",
    ),
    "opencode.md": (
        "~/.config/opencode/skills",
        "opencode mcp add dawnfold --global -- python -m patchcue.mcp",
        '"servers"',
        "dawnfold_dawnfold_today",
        "@dawnfold",
        "AGENTS.md",
        "dawnfold today --json",
        "python -m patchcue today --json",
    ),
    "dsh.md": (
        "~/.dsh/skills",
        "@deepseek-ai/dsh-mcp-client",
        "serverName: dawnfold",
        "transport: stdio",
        "args: ['-m', 'patchcue.mcp']",
        "mcp__dawnfold__dawnfold_today",
        "cordis.patch.yml",
        "AGENTS.md",
        "dawnfold today --json",
        "python -m patchcue today --json",
    ),
}
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LINK = re.compile(r"\]\((https?://[^)\s]+)\)|<(https?://[^>\s]+)>")


def frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("SKILL.md must start with a '---' frontmatter line")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("SKILL.md frontmatter is not closed") from exc
    fields = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip() or key.strip() in fields:
            raise ValueError(f"unsupported frontmatter line: {line!r}")
        fields[key.strip()] = value.strip()
    body = "\n".join(lines[end + 1:])
    return fields, body


def check_links(path, text, errors):
    for match in LINK.finditer(text):
        url = match.group(1) or match.group(2)
        if not url.startswith("https://"):
            errors.append(f"{path.name}: link is not https: {url}")


def main():
    errors = []
    if not SKILL.is_file():
        print("missing:", SKILL)
        return 1
    skill_text = SKILL.read_text(encoding="utf-8")
    try:
        fields, _ = frontmatter(skill_text)
    except ValueError as exc:
        print("error:", exc)
        return 1

    if set(fields) != {"name", "description"}:
        errors.append(f"SKILL.md frontmatter keys must be name and description, got {sorted(fields)}")
    name = fields.get("name", "")
    description = fields.get("description", "")
    if name != "dawnfold" or not NAME.match(name) or len(name) > 64:
        errors.append("SKILL.md name must be the kebab-case identifier 'dawnfold'")
    if SKILL_DIR.name != name:
        errors.append("SKILL.md name must match its parent directory")
    if not 1 <= len(description) <= 1024:
        errors.append("SKILL.md description must be 1-1024 characters")
    if len(description) > 500:
        errors.append("SKILL.md description should stay within DSH's 500-character catalog bound")
    if "use when" not in description.lower():
        errors.append("SKILL.md description must say when to use the skill")

    for needle in (
        "dawnfold_today",
        "python -m patchcue.mcp",
        "dawnfold today --json",
        "python -m patchcue today --json",
        "schema",
        "untrusted",
        "read-only",
        "Codex",
        "Claude Code",
        "OpenCode",
        "DSH",
    ):
        if needle not in skill_text:
            errors.append(f"SKILL.md is missing required text: {needle!r}")
    for forbidden in ("allowed-tools", "allowed_tools", "disable-model-invocation"):
        if forbidden in skill_text:
            errors.append(f"SKILL.md must not contain permission-related frontmatter key: {forbidden}")
    check_links(SKILL, skill_text, errors)

    for filename, needles in HOSTS.items():
        path = SKILL_DIR / "hosts" / filename
        if not path.is_file():
            errors.append(f"missing host guide: {path}")
            continue
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            if needle not in text:
                errors.append(f"{filename} is missing: {needle!r}")
        if "python -m patchcue.mcp" not in text:
            errors.append(f"{filename} must show the stdio MCP command python -m patchcue.mcp")
        if "fallback" not in text.lower():
            errors.append(f"{filename} must document fallbacks")
        if "https://" not in text:
            errors.append(f"{filename} must cite official sources")
        check_links(path, text, errors)

    readme = ROOT.parent / "README.md"
    if not readme.is_file():
        errors.append("missing integrations/README.md")
    else:
        text = readme.read_text(encoding="utf-8")
        for needle in (
            "A personal newspaper",
            "dawnfold today --json",
            "python -m patchcue.mcp",
            "dawnfold_today",
            "Fallback prompt",
            "permissions",
            "verify.py",
        ):
            if needle not in text:
                errors.append(f"integrations/README.md is missing: {needle!r}")
        check_links(readme, text, errors)

    if errors:
        for error in errors:
            print("error:", error)
        return 1
    print("ok: dawnfold skill package static checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
