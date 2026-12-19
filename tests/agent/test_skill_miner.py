"""Tests for session-end procedure (skill) mining."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import skill_miner
from agent.skill_miner import (
    _parse_proposals,
    _slug,
    mine_session_skills,
    render_skill_md,
    write_skill_draft,
)


def _fake_llm(reply: str):
    def _caller(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply))]
        )
    return _caller


TRANSCRIPT = [
    {"role": "user", "content": "Deploy to staging."},
    {"role": "assistant", "content": "Ran tests, built, pushed, smoke-checked — staging is live."},
]

ONE_SKILL = json.dumps([{
    "name": "Deploy Staging",
    "description": "Run tests, build, push, and smoke-check staging.",
    "category": "devops",
    "when_to_use": "When shipping to the staging environment.",
    "steps": ["Run the test suite", "Build the artifact", "Push to staging", "Smoke-check"],
    "script_filename": "deploy.py",
    "script_content": "print('deploying')\n",
}])


def test_slug():
    assert _slug("Deploy Staging") == "deploy-staging"
    assert _slug("  weird__Name!! ") == "weird-name"
    assert _slug("") == "skill"


def test_parse_skips_incomplete_items():
    raw = json.dumps([
        {"name": "ok", "description": "Fine.", "steps": ["a"]},
        {"name": "no-steps", "description": "x"},          # missing steps
        {"name": "", "description": "y", "steps": ["a"]},   # missing name
        "garbage",
    ])
    out = _parse_proposals(raw)
    assert [p["name"] for p in out] == ["ok"]


def test_parse_tolerates_code_fence_and_caps_description():
    long_desc = "x" * 80
    raw = f"```json\n[{{\"name\":\"a\",\"description\":\"{long_desc}\",\"steps\":[\"s\"]}}]\n```"
    out = _parse_proposals(raw)
    assert len(out) == 1 and len(out[0]["description"]) == 60


def test_render_skill_md_has_frontmatter_and_sections():
    p = _parse_proposals(ONE_SKILL)[0]
    md = render_skill_md(p)
    assert md.startswith("---")
    assert "name: deploy-staging" in md
    assert "created_by: agent-draft" in md
    assert "## When to Use" in md and "## Procedure" in md
    assert "1. Run the test suite" in md


def test_mine_writes_draft_with_script(tmp_path):
    res = mine_session_skills(
        TRANSCRIPT, llm_caller=_fake_llm(ONE_SKILL),
        existing_skill_names=[], drafts_dir=tmp_path,
    )
    assert res["error"] is None
    assert len(res["proposals"]) == 1
    skill_dir = tmp_path / "deploy-staging"
    assert (skill_dir / "SKILL.md").is_file()
    assert (skill_dir / "scripts" / "deploy.py").read_text(encoding="utf-8") == "print('deploying')\n"


def test_mine_dedupes_against_existing(tmp_path):
    res = mine_session_skills(
        TRANSCRIPT, llm_caller=_fake_llm(ONE_SKILL),
        existing_skill_names=["deploy-staging"], drafts_dir=tmp_path,
    )
    assert res["proposals"] == []
    assert not (tmp_path / "deploy-staging").exists()


def test_repeated_mine_does_not_overwrite(tmp_path):
    p = _parse_proposals(ONE_SKILL)[0]
    a = write_skill_draft(p, drafts_dir=tmp_path)
    b = write_skill_draft(p, drafts_dir=tmp_path)
    assert a.name == "deploy-staging" and b.name == "deploy-staging-2"


def test_mine_best_effort_on_llm_failure(tmp_path):
    def boom(**kwargs):
        raise RuntimeError("model down")
    res = mine_session_skills(TRANSCRIPT, llm_caller=boom, drafts_dir=tmp_path)
    assert res["error"] is not None and res["proposals"] == []


def test_empty_transcript_noop(tmp_path):
    res = mine_session_skills([], llm_caller=_fake_llm(ONE_SKILL), drafts_dir=tmp_path)
    assert res["proposals"] == [] and res["written"] == []


def test_mining_dedup_and_private_enrichment(tmp_path, monkeypatch):
    import janus_constants

    monkeypatch.setattr(janus_constants, "get_janus_home", lambda: tmp_path)
    skills = tmp_path / "skills"
    active = write_skill_draft(_parse_proposals(ONE_SKILL)[0], skills / "devops")
    original = (active / "SKILL.md").read_bytes()

    def mine(**changes):
        proposal = {**json.loads(ONE_SKILL)[0], **changes}
        return mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(json.dumps([proposal])))

    assert mine(name="stage-release")["written"] == []
    extra = json.loads(ONE_SKILL)[0]["steps"] + ["Check the public health endpoint"]
    report = mine(name="deploy-staging-2", steps=extra)
    assert not report["written"]
    [review] = (skills / ".drafts" / ".enrichments").glob("*.md")
    assert "devops/deploy-staging/SKILL.md" in review.read_text()
    assert "Check the public health endpoint" in review.read_text()
    mine(name="deploy-staging-3", steps=extra)
    assert list(review.parent.glob("*.md")) == [review]
    assert (active / "SKILL.md").read_bytes() == original

    distinct = mine(name="deploy-production", when_to_use="Only for production.",
                    steps=["Require production approval", "Promote the signed artifact"])
    assert len(distinct["written"]) == 1
    assert not mine(name="ship-production", when_to_use="Only for production.",
                    steps=["Require production approval", "Promote the signed artifact"])["written"]


def test_step_overlap_does_not_collapse_distinct_scopes(tmp_path):
    existing = _parse_proposals(ONE_SKILL)[0]
    pending = write_skill_draft(existing, tmp_path)
    proposal = json.loads(ONE_SKILL)[0]
    proposal.update(name="staging-health-check", steps=proposal["steps"] + ["Check health"])

    def run():
        return mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(json.dumps([proposal])), drafts_dir=tmp_path)

    near = run()
    assert not near["written"] and len(near["enrichments"]) == 1
    assert str(pending / "SKILL.md") in Path(near["enrichments"][0]).read_text(encoding="utf-8")
    proposal.update(name="production-canary", when_to_use="Only for approved production canaries.")
    assert len(run()["written"]) == 1


def test_profile_mining_does_not_follow_linked_skill(tmp_path, monkeypatch):
    import janus_constants

    profile = tmp_path / "profile"
    skills = profile / "skills"
    skills.mkdir(parents=True)
    foreign = write_skill_draft(_parse_proposals(ONE_SKILL)[0], tmp_path / "other-profile")
    try:
        (skills / foreign.name).symlink_to(foreign, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    monkeypatch.setattr(janus_constants, "get_janus_home", lambda: profile)
    res = mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(ONE_SKILL))
    assert len(res["written"]) == 1
    assert not res["enrichments"]


def test_repeated_helper_uses_written_filename(tmp_path):
    proposal = json.loads(ONE_SKILL)[0]
    proposal.update(script_filename="Run_Check.py", script_content="print('ready')\n")
    raw = json.dumps([proposal])
    assert len(mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(raw), drafts_dir=tmp_path)["written"]) == 1
    assert not mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(raw), drafts_dir=tmp_path)["proposals"]


def test_bad_skill_file_does_not_prevent_mining(tmp_path):
    bad = tmp_path / "broken"
    bad.mkdir()
    (bad / "SKILL.md").write_bytes(b"\xff")
    result = mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(ONE_SKILL), drafts_dir=tmp_path)
    assert result["error"] is None
    assert len(result["written"]) == 1


def test_replaced_approval_step_is_not_an_enrichment_by_overlap(tmp_path):
    proposal = json.loads(ONE_SKILL)[0]
    proposal["steps"] = ["Build", "Require release manager approval", "Upload", "Deploy", "Verify"]
    write_skill_draft(_parse_proposals(json.dumps([proposal]))[0], tmp_path)
    proposal["name"] = "deploy-on-call"
    proposal["steps"][1] = "Require on-call engineer approval"
    result = mine_session_skills(TRANSCRIPT, llm_caller=_fake_llm(json.dumps([proposal])), drafts_dir=tmp_path)
    assert len(result["written"]) == 1
    assert not result["enrichments"]
