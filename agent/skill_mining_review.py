"""Local, conservative procedure matching and non-loadable review notes."""
import hashlib
import json
import os
import re
from difflib import SequenceMatcher
from pathlib import Path

from agent.skill_utils import EXCLUDED_SKILL_DIRS, parse_frontmatter


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower()).strip("-") or "skill"


def family(name):
    return re.sub(r"-\d+$", "", name)


def helper_filename(name: str) -> str:
    return slug(name.rsplit(".", 1)[0]) + ".py"


def signature(p):
    # Preserve case, order, punctuation and flags: these can change commands.
    scope = p.get("when_to_use", "").strip() or p.get("description", "").strip()
    script = ()
    if p.get("script_filename") and p.get("script_content"):
        script = (helper_filename(p["script_filename"]),
                  p["script_content"].rstrip("\n"))
    return scope, tuple(s.strip() for s in p["steps"]), script


def inventory(skills: Path, drafts: Path):
    """Read this profile's active and pending skills, not external skill roots."""
    entries = []
    active = []
    for folder, dirs, files in os.walk(skills, followlinks=False):
        dirs[:] = [d for d in dirs if d not in EXCLUDED_SKILL_DIRS]
        if "SKILL.md" in files:
            active.append(Path(folder) / "SKILL.md")
    for root, files in ((skills, sorted(active)),
                        (drafts, sorted(drafts.glob("*/SKILL.md")))):
        for md in files:
            if any(p.is_symlink() for p in (md, *md.parents) if p == root or root in p.parents):
                continue
            if not md.is_file():
                continue
            try:
                meta, body = parse_frontmatter(md.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                continue
            scope = re.search(r"(?ims)^## When to Use[ \t]*\n(.*?)(?=^#{1,2} |\Z)", body)
            procedure = re.search(r"(?ims)^## (?:Procedure|Steps)[ \t]*\n(.*?)(?=^#{1,2} |\Z)", body)
            script = re.search(r"A helper script is included at `scripts/([a-z0-9_-]+\.py)`", body)
            p = {
                "name": slug(meta.get("name") or md.parent.name),
                "when_to_use": scope[1].strip() if scope else "",
                "steps": re.findall(r"(?m)^\d+[.)][ \t]+(.+)$", procedure[1]) if procedure else [],
            }
            if script:
                helper = md.parent / "scripts" / script[1]
                if not helper.is_symlink() and not helper.parent.is_symlink() and helper.is_file():
                    try:
                        p.update(script_filename=helper.name, script_content=helper.read_text(encoding="utf-8"))
                    except (OSError, UnicodeError):
                        # A missing signature must not look like a skill with no helper.
                        p["steps"] = []
                else:
                    p["steps"] = []
            entries.append((p, md))
    return entries


def overlap(proposal, entries):
    """Return (duplicate, review target), preferring exact matches anywhere."""
    scope, steps, script = signature(proposal)
    best = (0.0, None)
    for other, path in entries:
        old_scope, old_steps, old_script = signature(other)
        if steps and (scope, steps, script) == (old_scope, old_steps, old_script):
            return True, None
        name, old_name = proposal["name"], other["name"]
        if name == old_name or (
            scope == old_scope and (name == family(old_name) or family(name) == old_name)
        ):
            score = 2.0
        elif scope and scope == old_scope and len(old_steps) >= 2:
            match = SequenceMatcher(None, old_steps, steps, autojunk=False)
            # An enrichment can add steps; it must not replace or drop one.
            # A replaced step can be a different approval gate even at high overlap.
            score = match.ratio() if all(tag in {"equal", "insert"} for tag, *_ in match.get_opcodes()) else 0.0
        else:
            score = 0.0
        if score >= 0.8 and score > best[0]:
            best = (score, path)
    return False, best[1]


def write_enrichment(proposal, target: Path, drafts: Path, objection: str):
    """Store a private review note, not a loadable or promotable skill package."""
    review = drafts / ".enrichments"
    if drafts.is_symlink() or review.is_symlink():
        raise OSError("Refusing symlinked enrichment directory")
    review.mkdir(mode=0o700, parents=True, exist_ok=True)
    scope, steps, script = signature(proposal)
    identity = json.dumps([str(target), scope, steps, script])
    path = review / (hashlib.sha256(identity.encode()).hexdigest() + ".md")
    lines = "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
    text = (
        f"# Proposed skill enrichment\n\nTarget: `{target}`\n\n"
        "Review manually against the target. Preserve its approval and safety gates. "
        "This note cannot be loaded or promoted as a skill. No helper script is included.\n\n"
        f"{proposal['description']}\n\n## When to use\n{scope}\n\n"
        f"## Proposed procedure\n{lines}\n"
    )
    if objection:
        text += f"\n## Red-team objection\n{objection}\n"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)
    return path
