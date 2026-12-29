"""The demo, checked: a real gateway process, two people, one question."""

from __future__ import annotations

import json

from scripts.portal_demo import QUESTION, run_demo


def test_two_people_get_their_own_answers_from_a_real_process(tmp_path):
    seen = run_demo(tmp_path, say=lambda text: None)
    assert "order A-1 of alice" in seen["answers"]["alice"] and "of bob" not in seen["answers"]["alice"]
    assert "order B-7 of bob" in seen["answers"]["bob"] and "of alice" not in seen["answers"]["bob"]
    assert (seen["foreign"], seen["no_pass"]) == (404, 401)
    assert seen["leaked"] == []
    for token in seen["passes"].values():
        assert token.split(".")[2] not in json.dumps(seen["model_requests"])
    # What was said is in the portal's own database and in no other file.
    for name, data in seen["files"].items():
        if "portal.db" not in name:
            assert QUESTION.encode() not in data and b"order A-1" not in data, name
    assert {json.loads(line)["user_id"] for line in seen["audit"].splitlines()} == {"alice", "bob"}
