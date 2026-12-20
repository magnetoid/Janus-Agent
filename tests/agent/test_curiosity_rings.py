"""Curiosity rings 1 (what Janus knows) and 2 (the working folder)."""
import json
from pathlib import Path

import pytest

from agent import curiosity_rings as rings


@pytest.fixture
def quiet_ring1(monkeypatch):
    """Ring 1 sources return nothing unless a test sets them."""
    monkeypatch.setattr(rings, "_memory_recall", lambda q, n: [])
    monkeypatch.setattr(rings, "_recall_lessons", lambda q, n: [])
    monkeypatch.setattr(rings, "_shown_lessons", lambda sid: set())
    monkeypatch.setattr(rings, "_all_skills", lambda: [])
    monkeypatch.setattr(rings, "_session_search", lambda **kw: json.dumps({"results": []}))


def test_ring1_leaves_out_memory_and_user_entries(quiet_ring1, monkeypatch):
    monkeypatch.setattr(rings, "_memory_recall", lambda q, n: [
        {"text": "deploy uses staging", "source": "memory"},
        {"text": "user likes staging", "source": "user"},
        {"text": "deployed staging after fixing nginx", "source": "journal:2026-12-19"},
    ])
    items = rings.known_items("deploy staging", session_id="s", db=None)
    assert [i["source"] for i in items] == ["journal:2026-12-19"]
    assert items[0]["ring"] == 1 and items[0]["ref"].startswith("journal:2026-12-19:")


def test_ring1_skips_lessons_already_shown_this_session(quiet_ring1, monkeypatch):
    monkeypatch.setattr(rings, "_recall_lessons", lambda q, n: [
        {"id": "L1", "lesson": "check nginx before deploy"},
        {"id": "L2", "lesson": "staging needs the VPN"},
    ])
    monkeypatch.setattr(rings, "_shown_lessons", lambda sid: {"L1"})
    items = rings.known_items("deploy staging", session_id="s", db=None)
    assert [i["ref"] for i in items] == ["lesson:L2"]


def test_ring1_skill_body_without_front_matter(quiet_ring1, monkeypatch, tmp_path):
    skill = tmp_path / "deploy-staging"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: deploy-staging\ndescription: Deploy to staging\n---\n\n1. Run make deploy\n",
        encoding="utf-8")
    monkeypatch.setattr(rings, "_all_skills", lambda: [
        {"name": "deploy-staging", "description": "Deploy to staging", "path": str(skill)},
        {"name": "bake-bread", "description": "Bread", "path": str(tmp_path / "x")},
    ])
    items = rings.known_items("deploy staging", session_id="s", db=None)
    assert [i["ref"] for i in items] == ["skill:deploy-staging"]
    assert "make deploy" in items[0]["text"] and "description:" not in items[0]["text"]


def test_ring1_session_hits_exclude_current_session(quiet_ring1, monkeypatch):
    seen = {}

    def fake(**kw):
        seen.update(kw)
        return json.dumps({"results": [{"session_id": "old", "when": "2026-12-12", "title": "Deploy",
                                        "snippet": "fixed staging deploy",
                                        "messages": [{"role": "user", "content": "deploy staging"}]}]})

    monkeypatch.setattr(rings, "_session_search", fake)
    items = rings.known_items("deploy staging", session_id="cur", db="DB")
    assert seen["current_session_id"] == "cur" and seen["db"] == "DB"
    assert [i["ref"] for i in items] == ["session:old"]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_ring2_finds_matching_file_lines(tmp_path):
    _write(tmp_path / "src" / "deploy.py", "import os\nTARGET = 'staging'\n")
    items = rings.around_items("staging target", cwd=str(tmp_path), backend="local")
    assert [i["ref"] for i in items] == ["file:src/deploy.py"]
    assert "2:" in items[0]["text"] and items[0]["ring"] == 2


def test_ring2_never_reads_secret_files(tmp_path, monkeypatch):
    for name in (".env", ".env.local", "id_rsa", "server.pem", "auth.json", "credentials.txt"):
        _write(tmp_path / name, "staging password\n")
    read = []
    real = rings._read_text
    monkeypatch.setattr(rings, "_read_text", lambda p: read.append(p.name) or real(p))
    assert rings.around_items("staging", cwd=str(tmp_path), backend="local") == []
    assert read == []


def test_ring2_skips_binary_and_non_utf8_files(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"staging\x00\x01")
    (tmp_path / "b.txt").write_bytes("staging \xe9".encode("latin-1"))
    assert rings.around_items("staging", cwd=str(tmp_path), backend="local") == []


def test_ring2_stops_at_2000_files(tmp_path, monkeypatch):
    for i in range(2500):
        _write(tmp_path / f"d{i // 500}" / f"f{i}.txt", "nothing here\n")
    calls = []
    real = rings._read_text
    monkeypatch.setattr(rings, "_read_text", lambda p: calls.append(p) or real(p))
    assert rings.around_items("staging", cwd=str(tmp_path), backend="local") == []
    assert len(calls) <= 2000


def test_ring2_skips_home_root_janus_home_and_remote_backends(tmp_path, monkeypatch):
    from janus_constants import get_janus_home

    _write(tmp_path / "x.txt", "staging\n")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert rings.around_items("staging", cwd=str(tmp_path), backend="local") == []
    assert rings.around_items("staging", cwd="/", backend="local") == []
    assert rings.around_items("staging", cwd=str(get_janus_home()), backend="local") == []
    assert rings.around_items("staging", cwd=str(tmp_path / "x.txt"), backend="docker") == []


def test_item_text_is_redacted_and_capped(tmp_path):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    lines = [f"staging_key = '{key}'"] + [f"staging line {i} " + "x" * 400 for i in range(10)]
    _write(tmp_path / "conf.py", "\n".join(lines) + "\n")
    items = rings.around_items("staging", cwd=str(tmp_path), backend="local")
    assert items and key not in items[0]["text"]
    assert len(items[0]["text"]) <= 1200


def test_titles_are_redacted(quiet_ring1, monkeypatch):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    monkeypatch.setattr(rings, "_memory_recall", lambda q, n: [
        {"text": f"deployed with token {key} today", "source": "journal:2026-12-19"}])
    (item,) = rings.known_items("deployed token", session_id="s", db=None)
    assert key not in item["title"] and key not in item["text"]
