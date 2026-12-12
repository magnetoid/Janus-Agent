"""skill_view with skills.outline on and off."""

import json

import pytest

from tools import skills_tool
from tools.registry import registry

BODY = "Detail that takes room.\n" * 240
TEXT = "---\nname: big\ndescription: A big one\n---\n# Big\n\nIntro.\n\n" + "".join(
    f"## Part {c}\n\nAbout {c}.\n\n{BODY}\n\n" for c in "ABCDEFG"
)


@pytest.fixture
def big_skill(tmp_path, monkeypatch):
    d = tmp_path / "big"
    (d / "references").mkdir(parents=True)
    (d / "SKILL.md").write_text(TEXT, encoding="utf-8")
    (d / "references" / "long.md").write_text(TEXT, encoding="utf-8")
    (d / "references" / "data.json").write_text('{"a": "' + 'x' * 40000 + '"}', encoding="utf-8")
    monkeypatch.setattr(skills_tool, "SKILLS_DIR", tmp_path)
    return d


def _call(**args):
    return json.loads(registry.dispatch("skill_view", {"name": "big", **args}))


def _schema():
    return registry.get_definitions({"skill_view"})[0]["function"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("JANUS_FLAG_SKILLS__OUTLINE__ENABLED", "1")


def test_off_by_default_full_text_and_same_schema(big_skill):
    assert _call()["content"] == TEXT
    assert "section" not in _schema()["parameters"]["properties"]


def test_on_large_skill_returns_outline_then_one_section(big_skill, on):
    assert "section" in _schema()["parameters"]["properties"]
    first = _call()
    assert first["outline"] is True and first["linked_files"]
    assert "Part C" in first["content"] and len(first["content"]) < len(TEXT) / 2
    got = _call(section="3")
    assert got["success"] and got["content"].startswith("## Part C")
    assert "## Part D" not in got["content"]


def test_on_section_all_returns_everything(big_skill, on):
    got = _call(section="all")
    assert got["content"] == TEXT and "outline" not in got


def test_on_unknown_section_lists_what_exists(big_skill, on):
    got = _call(section="Nope")
    assert got["success"] is False
    assert "Nope" in got["error"] and any("Part C" in s for s in got["available_sections"])


def test_on_small_skill_is_untouched(big_skill, on):
    small = "---\nname: big\n---\n# S\n\n## A\n\na\n\n## B\n\nb\n"
    (big_skill / "SKILL.md").write_text(small, encoding="utf-8")
    assert _call()["content"] == small


def test_on_long_reference_file_is_outlined_but_data_is_not(big_skill, on):
    ref = _call(file_path="references/long.md")
    assert ref["outline"] is True
    assert _call(file_path="references/long.md", section="2")["content"].startswith("## Part B")
    assert "outline" not in _call(file_path="references/data.json")


def test_direct_callers_still_get_the_full_text(big_skill, on):
    """Slash commands and preloads render the skill themselves."""
    assert json.loads(skills_tool.skill_view("big"))["content"] == TEXT


def test_opening_sections_does_not_count_as_more_uses(big_skill, on, monkeypatch):
    uses = []
    monkeypatch.setattr("tools.skill_usage.bump_use", uses.append)
    monkeypatch.setattr("tools.skill_usage.bump_view", lambda n: None)
    _call()
    _call(section="2")
    _call(section="3")
    assert uses == ["big"]


def test_outline_repeats_the_name_the_skill_was_asked_for_by(big_skill, on):
    """A plugin skill answers with its bare name, which would not load again."""
    (big_skill / "SKILL.md").write_text(TEXT.replace("name: big", "name: other"), encoding="utf-8")
    assert 'skill_view(name="big", section=' in _call()["content"]
