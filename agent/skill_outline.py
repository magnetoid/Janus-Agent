"""Outline a large skill and open it section by section (``skills.outline``).

A skill of 50-100 KB stays in the conversation and is sent again with every
later model call, while a task mostly needs a few of its sections. With the
flag on, the first load gives the intro, the rule sections in full and a
numbered list of the rest; the agent then opens what it needs.

The functions here are pure text functions. An outline is only ever an
addition: when a text has no usable sections, or the outline would not be
much shorter, ``build_outline`` returns None and the caller sends the text.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_MIN_CHARS = 20_000

# Sections and subsections whose title announces a rule go into the outline
# in full, up to this many characters together. Where one does not fit, its
# section is marked instead.
_RULES_BUDGET = 8_000
_RULE_TITLE = re.compile(
    r"\b(mandatory|must|always|never|required|strict|critical|safety|do not|don't)\b", re.I
)
_READ_FIRST = "READ FIRST"

# A section longer than this also lists its subsections.
_SPLIT_ABOVE = 6_000
_HINT_CHARS = 110

_HEADING = re.compile(r"(#{1,6})[ \t]+(.+?)[ \t]*#*\s*$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


@dataclass
class Section:
    id: str
    title: str
    text: str
    line: int  # 1-based line of the heading in the whole text
    line_count: int
    children: list["Section"] = field(default_factory=list)


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, title) of every heading outside a code fence."""
    found, fence = [], ""
    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if fence:
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not m[2].strip():
                fence = ""
            continue
        if m:
            fence = m[1]
            continue
        h = _HEADING.match(line)
        if h:
            found.append((i, len(h[1]), h[2].strip()))
    return found


def _cut(lines, heads, start, end, prefix="") -> list[Section]:
    """Sections between two lines, at the first level that has two or more."""
    inside = [h for h in heads if start <= h[0] < end]
    level = next(
        (lv for lv in range(1, 7) if sum(h[1] == lv for h in inside) >= 2), None
    )
    if level is None:
        return []
    marks = [h for h in inside if h[1] <= level]
    # A lone higher heading (the title) before the first section is intro.
    first = next(i for i, h in enumerate(marks) if h[1] == level)
    marks = marks[first:]
    out = []
    for n, (i, _lv, title) in enumerate(marks):
        stop = marks[n + 1][0] if n + 1 < len(marks) else end
        out.append(Section(f"{prefix}{n + 1}", title, "".join(lines[i:stop]), i + 1, stop - i))
    return out


def split_sections(text: str) -> tuple[str, list[Section]]:
    """The text before the first section, and the sections.

    Joined together they give back *text*. No sections: ``(text, [])``.
    """
    # Only "\n" ends a line, as in read_file, whose line numbers these must match.
    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    heads = _headings(lines)
    sections = _cut(lines, heads, 0, len(lines))
    if not sections:
        return text, []
    for s in sections:
        if len(s.text) > _SPLIT_ABOVE:
            s.children = _cut(lines, heads, s.line, s.line - 1 + s.line_count, f"{s.id}.")
    return "".join(lines[: sections[0].line - 1]), sections


def _nested_rules(section: Section) -> list[str]:
    """Text of each rule heading below the section's own, at any depth.

    A rule inside another rule is part of it and is not listed again.
    """
    lines = re.findall(r"[^\n]*\n|[^\n]+", section.text)
    heads = _headings(lines)[1:]
    rules, covered = [], 0
    for n, (i, level, title) in enumerate(heads):
        if i < covered or not _RULE_TITLE.search(title):
            continue
        covered = next((j for j, lv, _t in heads[n + 1 :] if lv <= level), len(lines))
        rules.append("".join(lines[i:covered]))
    return rules


def _hint(section: Section) -> str:
    """The section's first line of prose, shortened."""
    for line in section.text.split("\n")[1:]:
        line = line.strip()
        if line and not line.startswith(("#", "```", "~~~", "|", "<!--", "---")):
            return line if len(line) <= _HINT_CHARS else line[:_HINT_CHARS].rstrip() + "…"
    return ""


def _entry(section: Section, note: str, indent: str = "") -> str:
    size = f"{max(1, round(len(section.text) / 1000))}k chars"
    hint = _hint(section)
    return f"{indent}- [{section.id}] {section.title} ({size}{note})" + (f": {hint}" if hint else "")


def build_outline(
    text: str,
    how_to_open: str,
    *,
    line_ranges: bool = False,
    keep: Callable[[str], bool] | None = None,
) -> str | None:
    """An outline to send instead of *text*, or None when it would not pay.

    ``how_to_open`` tells the agent how to get a section. ``line_ranges`` adds
    each section's ``offset`` and ``limit`` for read_file. A section whose text
    ``keep`` accepts is included in full.
    """
    preamble, sections = split_sections(text)
    if len(sections) < 3:
        return None

    left, inline, required = _RULES_BUDGET, [], set()
    shown: list[str] = []  # what is included in full, in the skill's order
    for s in sections:
        if keep and keep(s.text):
            inline.append(s)
            shown.append(s.text)
        elif _RULE_TITLE.search(s.title):
            if len(s.text) <= left:
                left -= len(s.text)
                inline.append(s)
                shown.append(s.text)
            else:
                required.add(s.id)
        else:
            for rule in _nested_rules(s):
                if len(rule) <= left:
                    left -= len(rule)
                    shown.append(f"(from [{s.id}] {s.title})\n{rule}")
                else:
                    required.add(s.id)

    def note(s: Section) -> str:
        out = ", included below" if s in inline else ""
        out += f", {_READ_FIRST}" if s.id in required else ""
        return out + (f", offset={s.line}, limit={s.line_count}" if line_ranges else "")

    entries = []
    for s in sections:
        entries.append(_entry(s, note(s)))
        entries.extend(_entry(c, note(c), "  ") for c in s.children if s not in inline)

    outline = "\n".join(
        [
            preamble.rstrip(),
            "",
            f"[This skill is long, so only its outline is shown: {len(sections)} sections, "
            f"{len(text):,} characters in full. {how_to_open} Before you act, open every section "
            f"marked {_READ_FIRST} and every one that bears on the task, pitfalls and checks "
            "included. When unsure, open it. Do not work from a title alone, and do not rewrite "
            "the skill from this outline.]",
            "",
            *entries,
            *(["", "[Included in full:]", ""] if shown else []),
            *(text.rstrip() + "\n" for text in shown),
        ]
    )
    return outline if len(outline) < len(text) / 2 else None


def pick_sections(text: str, wanted: str) -> tuple[list[Section], list[str]]:
    """Sections named by id or title, in the order asked, and names not found.

    Several may be given with commas. A title that itself has a comma is
    tried whole first. A repeated title gives every section that has it.
    """
    _, sections = split_sections(text)
    flat = [x for s in sections for x in (s, *s.children)]

    def find(name: str) -> list[Section]:
        name = name.strip().strip("[]").lstrip("#").strip().casefold()
        return [s for s in flat if name and (s.id == name or s.title.casefold() == name)]

    whole = find(wanted)
    if whole:
        return whole, []
    found, missing = [], []
    for name in (n.strip() for n in wanted.split(",")):
        if not name:
            continue
        hits = find(name)
        found.extend(h for h in hits if h not in found)
        if not hits:
            missing.append(name)
    return found, missing


def section_names(text: str) -> list[str]:
    _, sections = split_sections(text)
    return [f"[{x.id}] {x.title}" for s in sections for x in (s, *s.children)]


def outline_min_chars() -> int | None:
    """Size from which a skill is outlined, or None when the flag is off."""
    from agent.feature_flags import _config_value, flag_enabled

    if not flag_enabled("skills", "outline.enabled", default=False):
        return None
    try:
        return max(1, int(_config_value("skills", "outline.min_chars") or DEFAULT_MIN_CHARS))
    except (TypeError, ValueError):
        return DEFAULT_MIN_CHARS
