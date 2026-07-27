# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Generate Claude Code and GitHub Copilot CLI plugins from reviewers/*.md.

One source of truth (the reviewer prompts) produces two plugin trees. Each reviewer
becomes both:

  a skill  invoked explicitly, or picked up by the model when the task matches
  an agent delegated to for a full review, restricted to read-only tools

The two ecosystems differ in ways this script accounts for:

                    Claude Code                     Copilot CLI
  manifest          .claude-plugin/plugin.json      plugin.json (repo root)
  agent files       agents/<name>.md                agents/<name>.agent.md
  agent tools       tools + disallowedTools         tools
  skill frontmatter description                     name + description
  install           claude --plugin-dir <dir>       copilot plugin install <dir>

Usage:
    uv run tools/build_plugins.py                     # both, into dist/
    uv run tools/build_plugins.py --target claude     # one ecosystem
    uv run tools/build_plugins.py --version 1.2.0
    uv run tools/build_plugins.py --check             # validate, write nothing
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REVIEWERS = REPO / "reviewers"
PLUGINS_DIR = REPO / "plugins"

PLUGIN_NAME = "awesome-reviewers"
PLUGIN_DESCRIPTION = (
    "Review lenses, each derived from a named engineering discipline. Every reviewer is "
    "both a skill you can invoke and a read-only agent you can delegate to. Filename "
    "prefixes group them by what they review: code-* for source, plan-* for designs."
)
AUTHOR = {"name": "danielsada"}
HOMEPAGE = "https://github.com/danielsada/awesome-reviewers"
LICENSE = "MIT"

# Read-only: a reviewer reports, it does not rewrite the code under review.
COPILOT_TOOLS = ["view", "grep", "glob", "bash"]
CLAUDE_DISALLOWED = "Write, Edit, NotebookEdit"

MARKETPLACE_NAME = "awesome-reviewers"
MAX_DESCRIPTION = 900


@dataclass
class Reviewer:
    path: Path
    title: str
    purpose: str
    trigger: str
    grounded: str
    body: str

    @property
    def slug(self) -> str:
        return self.path.stem

    @property
    def keywords(self) -> list[str]:
        stop = {"and", "review", "the", "for", "of"}
        return [w for w in self.slug.split("-") if w not in stop]

    def description(self) -> str:
        parts = [self.purpose]
        if self.trigger:
            parts.append(self.trigger)
        text = " ".join(parts)
        if len(text) > MAX_DESCRIPTION:
            text = text[: MAX_DESCRIPTION - 1].rsplit(" ", 1)[0] + "."
        return text


# --------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------


def unwrap(text: str) -> str:
    """Join hard-wrapped lines into one paragraph and collapse whitespace."""
    return re.sub(r"\s+", " ", text).strip()


def parse_reviewer(path: Path) -> Reviewer:
    raw = path.read_text()
    if raw.lstrip().startswith("---"):
        raise SystemExit(f"{path.name}: already has frontmatter; refusing to double-wrap")

    lines = raw.split("\n")
    if not lines or not lines[0].startswith("# "):
        raise SystemExit(f"{path.name}: expected a level-1 title on the first line")
    title = lines[0][2:].strip()

    # Paragraphs before the first '## ' heading are the preamble.
    preamble = raw.split("\n## ", 1)[0]
    paragraphs = [unwrap(p) for p in preamble.split("\n\n")[1:] if p.strip()]

    purpose = paragraphs[0] if paragraphs else ""
    trigger = next((p for p in paragraphs if p.startswith("Use this")), "")
    grounded = next((p for p in paragraphs if p.startswith("Grounded in:")), "")

    return Reviewer(
        path=path,
        title=title,
        purpose=purpose,
        trigger=trigger,
        grounded=grounded,
        body=raw.rstrip() + "\n",
    )


def load_reviewers(families: list[str]) -> list[Reviewer]:
    """Load reviewers/*.md, optionally limited to one or more filename-prefix families."""
    reviewers = []
    for path in sorted(REVIEWERS.glob("*.md")):
        if "-" not in path.stem:
            raise SystemExit(
                f"{path.name}: expected a family prefix, e.g. code-<source>-<topic>.md"
            )
        if families and path.stem.split("-", 1)[0] not in families:
            continue
        reviewers.append(parse_reviewer(path))
    if not reviewers:
        raise SystemExit(f"no reviewers found in {REVIEWERS}" + (f" for {families}" if families else ""))
    return reviewers


# --------------------------------------------------------------------------------------
# Content assembly
# --------------------------------------------------------------------------------------


def yaml_scalar(value: str) -> str:
    """Quote a YAML scalar safely for a single-line frontmatter value."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


SCOPE_INSTRUCTIONS = """\
## Applying this review

Determine the scope first, in this order:

1. If the invocation names files, paths, or a diff, review exactly that.
2. Otherwise, if there are uncommitted changes, review those (`git diff HEAD`, and
   `git diff --cached` for staged work). Read enough surrounding code to judge them fairly.
3. Otherwise, ask what should be reviewed rather than guessing.

Then apply the review below. Report only what is grounded in the code you actually read,
follow the output format the review specifies, and do not modify any files: this review
produces findings, not edits.
"""


def skill_markdown(reviewer: Reviewer, target: str) -> str:
    front = ["---"]
    if target == "copilot":
        front.append(f"name: {reviewer.slug}")
    front.append(f"description: {yaml_scalar(reviewer.description())}")
    front.append("---")
    scope = SCOPE_INSTRUCTIONS
    if target == "claude":
        scope = scope.replace(
            "1. If the invocation names files, paths, or a diff, review exactly that.",
            '1. If arguments were supplied ("$ARGUMENTS"), treat them as the scope: files,\n'
            "   paths, a diff, or a description of what to review.",
        )
    return "\n".join(front) + "\n\n" + scope + "\n---\n\n" + reviewer.body


def agent_markdown(reviewer: Reviewer, target: str) -> str:
    description = (
        f"{reviewer.description()} Delegate a full review to this agent when the task calls "
        f"for {' '.join(reviewer.keywords)} analysis."
    )
    front = ["---", f"name: {reviewer.slug}", f"description: {yaml_scalar(description)}"]
    if target == "copilot":
        front.append("tools: " + json.dumps(COPILOT_TOOLS))
    else:
        front.append(f"disallowedTools: {CLAUDE_DISALLOWED}")
    front.append("---")
    intro = (
        "You perform the review defined below. Investigate the code yourself using the "
        "tools available, report findings in the format the review specifies, and never "
        "modify files. If you cannot substantiate a finding from code you actually read, "
        "do not report it.\n"
    )
    return "\n".join(front) + "\n\n" + intro + "\n" + reviewer.body


def manifest(target: str, reviewers: list[Reviewer], version: str) -> dict:
    base = {
        "name": PLUGIN_NAME,
        "description": PLUGIN_DESCRIPTION,
        "version": version,
        "author": AUTHOR,
        "homepage": HOMEPAGE,
        "repository": HOMEPAGE,
        "license": LICENSE,
    }
    if target == "copilot":
        base["keywords"] = sorted({k for r in reviewers for k in r.keywords})
        base["skills"] = "skills/"
        base["agents"] = "agents/"
    return base


def plugin_readme(target: str, reviewers: list[Reviewer], version: str) -> str:
    if target == "claude":
        install = (
            "From a clone, inside Claude Code:\n\n"
            "```\n"
            "/plugin marketplace add ./\n"
            f"/plugin install {PLUGIN_NAME}@{MARKETPLACE_NAME}\n"
            "/reload-plugins\n"
            "```\n\n"
            "Or load this directory directly while iterating:\n\n"
            "```bash\n"
            f"claude --plugin-dir ./plugins/claude/{PLUGIN_NAME}\n"
            "```\n\n"
            f"Skills are namespaced, for example "
            f"`/{PLUGIN_NAME}:{reviewers[0].slug}`.\n"
            f"Agents appear in the @-mention typeahead as "
            f"`{PLUGIN_NAME}:{reviewers[0].slug}`."
        )
    else:
        install = (
            "```bash\n"
            f"copilot plugin marketplace add {HOMEPAGE.split('github.com/')[-1]}\n"
            f"copilot plugin install {PLUGIN_NAME}@{MARKETPLACE_NAME}\n"
            "```\n\n"
            "Direct path installs still work while iterating, but are deprecated:\n\n"
            "```bash\n"
            f"copilot plugin install ./plugins/copilot/{PLUGIN_NAME}\n"
            "```\n\n"
            "Reinstall to pick up local edits; installed plugins are cached."
        )
    rows = "\n".join(
        f"| `{r.slug}` | {r.purpose[:132].rstrip()}{'...' if len(r.purpose) > 132 else ''} |"
        for r in reviewers
    )
    return f"""# {PLUGIN_NAME}

{PLUGIN_DESCRIPTION}

Generated from `reviewers/*.md` by `tools/build_plugins.py`. Do not edit this directory
by hand; edit the reviewer source and rebuild.

Version {version}. Contains {len(reviewers)} reviewers, each shipped as both a skill and a
read-only agent.

## Install

{install}

## Reviewers

| Name | Purpose |
| --- | --- |
{rows}
"""


def marketplace(target: str, version: str, out_root: Path) -> dict:
    """Catalog listing the single plugin this repo ships.

    Both ecosystems read a marketplace manifest, but from different locations, and
    Copilot's schema carries an extra `metadata` block.
    """
    source = (out_root / target / PLUGIN_NAME).relative_to(REPO).as_posix()
    doc = {
        "name": MARKETPLACE_NAME,
        "owner": AUTHOR,
        "plugins": [
            {
                "name": PLUGIN_NAME,
                "source": f"./{source}",
                "description": PLUGIN_DESCRIPTION,
                "version": version,
                "author": AUTHOR,
            }
        ],
    }
    if target == "copilot":
        doc["metadata"] = {"description": PLUGIN_DESCRIPTION, "version": version}
    return doc


def marketplace_path(target: str) -> Path:
    """Where each ecosystem looks for the catalog. Both are repo-root anchored."""
    if target == "claude":
        return REPO / ".claude-plugin" / "marketplace.json"
    return REPO / ".github" / "plugin" / "marketplace.json"


# --------------------------------------------------------------------------------------
# Emitting
# --------------------------------------------------------------------------------------


def build(target: str, reviewers: list[Reviewer], version: str, out_root: Path) -> Path:
    root = out_root / target / PLUGIN_NAME
    if root.exists():
        shutil.rmtree(root)
    (root / "skills").mkdir(parents=True)
    (root / "agents").mkdir(parents=True)

    manifest_path = (
        root / ".claude-plugin" / "plugin.json" if target == "claude" else root / "plugin.json"
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest(target, reviewers, version), indent=2) + "\n")

    for reviewer in reviewers:
        skill_dir = root / "skills" / reviewer.slug
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(skill_markdown(reviewer, target))

        suffix = ".md" if target == "claude" else ".agent.md"
        (root / "agents" / f"{reviewer.slug}{suffix}").write_text(agent_markdown(reviewer, target))

    (root / "README.md").write_text(plugin_readme(target, reviewers, version))
    return root


def write_marketplace(target: str, version: str, out_root: Path) -> Path:
    path = marketplace_path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marketplace(target, version, out_root), indent=2) + "\n")
    return path


# --------------------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------------------


FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def validate(target: str, root: Path, reviewers: list[Reviewer]) -> list[str]:
    errors: list[str] = []

    manifest_path = (
        root / ".claude-plugin" / "plugin.json" if target == "claude" else root / "plugin.json"
    )
    if not manifest_path.exists():
        errors.append(f"{target}: missing manifest at {manifest_path.relative_to(root)}")
    else:
        data = json.loads(manifest_path.read_text())
        if not re.fullmatch(r"[a-z0-9-]{1,64}", data.get("name", "")):
            errors.append(f"{target}: manifest name must be kebab-case, max 64 chars")
        for field in ("description", "version"):
            if not data.get(field):
                errors.append(f"{target}: manifest missing {field}")

    if target == "claude" and (root / "plugin.json").exists():
        errors.append("claude: plugin.json must live in .claude-plugin/, not the plugin root")
    if target == "copilot" and (root / ".claude-plugin").exists():
        errors.append("copilot: unexpected .claude-plugin/ directory")

    for reviewer in reviewers:
        skill = root / "skills" / reviewer.slug / "SKILL.md"
        if not skill.exists():
            errors.append(f"{target}: missing skill {reviewer.slug}")
            continue
        text = skill.read_text()
        match = FRONTMATTER.match(text)
        if not match:
            errors.append(f"{target}: {reviewer.slug} skill has no frontmatter")
        else:
            front = match.group(1)
            if "description:" not in front:
                errors.append(f"{target}: {reviewer.slug} skill missing description")
            if target == "copilot" and "name:" not in front:
                errors.append(f"{target}: {reviewer.slug} skill missing name (required)")
        # The whole reviewer must survive into the packaged skill.
        if "## Maxims" not in text:
            errors.append(f"{target}: {reviewer.slug} skill appears truncated")

        suffix = ".md" if target == "claude" else ".agent.md"
        agent = root / "agents" / f"{reviewer.slug}{suffix}"
        if not agent.exists():
            errors.append(f"{target}: missing agent {reviewer.slug}{suffix}")
            continue
        afront = FRONTMATTER.match(agent.read_text())
        if not afront:
            errors.append(f"{target}: {reviewer.slug} agent has no frontmatter")
        else:
            front = afront.group(1)
            for field in ("name:", "description:"):
                if field not in front:
                    errors.append(f"{target}: {reviewer.slug} agent missing {field}")
            if target == "copilot" and "tools:" not in front:
                errors.append(f"{target}: {reviewer.slug} agent missing tools")
    return errors


def validate_marketplace(target: str, path: Path, out_root: Path) -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"{target}: missing marketplace at {path.relative_to(REPO)}"]
    doc = json.loads(path.read_text())
    for field in ("name", "owner", "plugins"):
        if not doc.get(field):
            errors.append(f"{target}: marketplace missing {field}")
    for entry in doc.get("plugins", []):
        src = entry.get("source", "")
        if not isinstance(src, str) or not src:
            errors.append(f"{target}: marketplace entry needs a string source")
            continue
        resolved = REPO / src.lstrip("./")
        if not resolved.is_dir():
            errors.append(f"{target}: marketplace source does not exist: {src}")
        elif not any(resolved.rglob("SKILL.md")):
            errors.append(f"{target}: marketplace source has no skills: {src}")
    return errors


# --------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--target", choices=["claude", "copilot", "both"], default="both")
    parser.add_argument("--version", default="0.1.0", help="plugin version to stamp")
    parser.add_argument("--out", type=Path, default=PLUGINS_DIR, help="output root")
    parser.add_argument("--family", action="append", default=[],
                        help="limit to reviewers with this filename prefix, e.g. code")
    parser.add_argument("--check", action="store_true",
                        help="build into a scratch directory, validate, and discard")
    args = parser.parse_args()

    if not re.fullmatch(r"\d+\.\d+\.\d+", args.version):
        raise SystemExit(f"--version must be semver, got {args.version!r}")

    reviewers = load_reviewers(args.family)
    targets = ["claude", "copilot"] if args.target == "both" else [args.target]
    out_root = args.out
    if args.check:
        import tempfile

        out_root = Path(tempfile.mkdtemp(prefix="reviewer-plugins-"))

    failures: list[str] = []
    n = len(reviewers)
    for target in targets:
        root = build(target, reviewers, args.version, out_root)
        errors = validate(target, root, reviewers)
        failures += errors
        where = "(validated, discarded)" if args.check else root.relative_to(REPO)
        print(f"{'FAIL' if errors else 'ok':>4}  {target:<8} {n} skills, {n} agents  {where}")
        for e in errors:
            print(f"        {e}")
        if not args.check:
            mp = write_marketplace(target, args.version, out_root)
            errors = validate_marketplace(target, mp, out_root)
            failures += errors
            print(f"{'FAIL' if errors else 'ok':>4}  {target:<8} marketplace  "
                  f"{mp.relative_to(REPO)}")
            for e in errors:
                print(f"        {e}")

    if args.check:
        shutil.rmtree(out_root, ignore_errors=True)

    if failures:
        print(f"\n{len(failures)} validation error(s)", file=sys.stderr)
        return 1
    prefixes = sorted({r.slug.split("-", 1)[0] for r in reviewers})
    print(f"\n{PLUGIN_NAME} {args.version}: {n} reviewers "
          f"({', '.join(prefixes)}) for {len(targets)} target(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
