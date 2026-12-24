"""The deep-research skill's citation checker, and that the skill stays loadable."""

import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[2] / "skills" / "research" / "deep-research"
CHECKER = SKILL / "scripts" / "check_citations.py"

GOOD = """# Heat pumps

Sales rose 12% in 2025 [1]. Two studies disagree on the cause [1, 2].

## Sources

[1] Sales data. https://example.org/sales/
[2] Study. https://example.com/study?id=7
"""
NOTES = "Source: https://example.org/sales\nSource: https://example.com/study?id=7\n"


def check(tmp_path, report, notes=NOTES):
    (tmp_path / "report.md").write_text(report, encoding="utf-8")
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "one.md").write_text(notes, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(CHECKER), str(tmp_path / "report.md"), "--notes", str(folder)],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )


def test_a_consistent_report_passes(tmp_path):
    result = check(tmp_path, GOOD)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("change, problem", [
    (("[1, 2]", "[1, 2, 5]"), "[5]"),
    (("[1, 2]", "[1]"), "[2]"),
    (("https://example.com/study?id=7", "no link"), "[2]"),
    (("[2] Study", "[1] Study"), "[1]"),
    (("example.com/study?id=7", "example.com/study?id=8"), "id=8"),
])
def test_each_kind_of_broken_citation_is_reported(tmp_path, change, problem):
    result = check(tmp_path, GOOD.replace(*change))
    assert result.returncode == 1
    assert problem in result.stdout


def test_a_url_only_mentioned_in_the_notes_was_not_opened(tmp_path):
    result = check(tmp_path, GOOD, NOTES.replace("Source: https://example.com", "See https://example.com"))
    assert result.returncode == 1
    assert "example.com/study" in result.stdout


def test_a_report_without_citations_fails(tmp_path):
    assert check(tmp_path, "# Heat pumps\n\nSales rose.\n").returncode == 1


def test_links_and_code_are_not_citations(tmp_path):
    text = GOOD.replace("Two studies", "See [9](https://example.net), `a[8]`.\n\n```\nx = y[7]\n```\n\nTwo studies")
    result = check(tmp_path, text)
    assert result.returncode == 0, result.stdout


def test_a_missing_report_is_an_error_not_a_pass(tmp_path):
    result = subprocess.run([sys.executable, str(CHECKER), str(tmp_path / "none.md")],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2


def test_skill_loads_with_a_short_description():
    from agent.skill_utils import parse_frontmatter

    meta, body = parse_frontmatter((SKILL / "SKILL.md").read_text(encoding="utf-8"))
    assert meta["name"] == SKILL.name
    assert len(meta["description"]) <= 60 and meta["description"].endswith(".")
    assert "scripts/check_citations.py" in body
