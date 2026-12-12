"""Outline and section loading for large skills (skills.outline)."""

from agent.skill_outline import build_outline, pick_sections, split_sections

BODY = "Some detail that takes room on the page. " * 60


def _skill(*titles, intro="Intro line.\n\n"):
    return "---\nname: big\n---\n# Big skill\n\n" + intro + "".join(
        f"## {t}\n\nFirst line of {t}.\n\n{BODY}\n\n" for t in titles
    )


TEXT = _skill("Mandatory safety gate", "Workflow", "Pitfalls", "Colours", "History")


def test_sections_and_preamble_cover_the_text_exactly():
    for text in (TEXT, TEXT.rstrip("\n"), "\n" + TEXT, TEXT.replace("\n", "\r\n")):
        preamble, sections = split_sections(text)
        assert preamble + "".join(s.text for s in sections) == text


def test_heading_inside_a_code_fence_is_not_a_section():
    fenced = TEXT.replace(
        "First line of Workflow.",
        "````bash\n```\n## not a heading\n# a comment\n```\n````\n~~~\n## nor this\n~~~",
    )
    _, sections = split_sections(fenced)
    assert [s.title for s in sections] == [s.title for s in split_sections(TEXT)[1]]


def test_outline_names_every_section_and_is_much_shorter():
    outline = build_outline(TEXT, "open with X")
    assert outline and len(outline) < len(TEXT) / 2
    for s in split_sections(TEXT)[1]:
        assert s.title in outline
    assert "Intro line." in outline
    assert "open with X" in outline


def test_outline_carries_rule_sections_in_full():
    outline = build_outline(TEXT, "x")
    gate = split_sections(TEXT)[1][0]
    assert gate.text.strip() in outline
    assert BODY.strip() in outline and outline.count(BODY.strip()) == 1


def test_rule_section_too_long_to_include_is_marked_as_required():
    text = TEXT.replace("First line of Mandatory safety gate.", BODY * 8)
    outline = build_outline(text, "x")
    line = next(ln for ln in outline.splitlines() if "Mandatory safety gate" in ln)
    assert "READ FIRST" in line


def test_no_outline_without_sections_or_without_a_real_saving():
    assert build_outline("plain text " * 5000, "x") is None
    assert build_outline(_skill("Only one"), "x") is None
    assert build_outline(_skill("Must a", "Must b", "Must c"), "x") is None


def test_outline_line_ranges_point_at_the_sections():
    lines = TEXT.splitlines(keepends=True)
    for s in split_sections(TEXT)[1]:
        assert "".join(lines[s.line - 1 : s.line - 1 + s.line_count]) == s.text


def test_pick_by_id_by_title_and_several():
    _, sections = split_sections(TEXT)
    for want in ("2", "workflow", "## Workflow"):
        assert pick_sections(TEXT, want) == ([sections[1]], [])
    assert pick_sections(TEXT, "4, 2") == ([sections[3], sections[1]], [])
    assert pick_sections(TEXT, "2,99") == ([sections[1]], ["99"])


def test_title_with_a_comma_is_found_whole():
    text = _skill("Language, audience and checks", "Workflow", "Pitfalls")
    found, missing = pick_sections(text, "Language, audience and checks")
    assert [s.title for s in found] == ["Language, audience and checks"] and not missing


def test_same_title_twice_returns_both():
    text = _skill("Byline", "Workflow", "Byline")
    assert len(pick_sections(text, "byline")[0]) == 2


def test_long_section_offers_its_subsections():
    sub = "".join(f"### Part {i}\n\n{BODY}{BODY}{BODY}\n\n" for i in (1, 2, 3))
    text = TEXT + "## Giant\n\n" + sub
    outline = build_outline(text, "x")
    assert "6.2" in outline and "Part 2" in outline
    found, _ = pick_sections(text, "6.2")
    assert found[0].title == "Part 2" and "### Part 3" not in found[0].text


def _with_nested_rule(level, rule_body):
    nested = (
        f"## Workflow\n\nStart.\n\n{BODY}\n\n### Steps\n\nsteps\n\n"
        f"{'#' * level} Required safety gate\n\n{rule_body}\n\n### After\n\nafter the rule\n\n"
    )
    return _skill("Intro", "Colours", "Pitfalls") + nested


def test_rule_nested_in_a_section_is_included_in_full():
    for level in (3, 4):
        outline = build_outline(_with_nested_rule(level, "Never skip the gate."), "x")
        assert "Never skip the gate." in outline
        assert "after the rule" not in outline, "only the rule itself is added"
        line = next(ln for ln in outline.splitlines() if "[4] Workflow" in ln)
        assert "READ FIRST" not in line


def test_nested_rule_too_long_to_include_marks_its_section_required():
    outline = build_outline(_with_nested_rule(4, BODY * 8), "x")
    line = next(ln for ln in outline.splitlines() if "[4] Workflow" in ln)
    assert "READ FIRST" in line


def test_rule_inside_an_included_rule_is_not_repeated():
    text = TEXT.replace(
        "First line of Mandatory safety gate.", "### Required check\n\nNever skip the check."
    )
    assert build_outline(text, "x").count("### Required check") == 1
