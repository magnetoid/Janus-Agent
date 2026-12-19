"""The writer: one model call that drafts the tool and labels real snapshots."""
import json
from types import SimpleNamespace

import pytest

from agent.compile_checks import GATEWAY_CAPS
from agent.compile_writer import MAX_PROMPT_LINES, MAX_SNAPSHOTS, write_tool

SNAPS = [
    {"at": "2026-12-19T20:36:38", "pidfile_pid": 1, "processes": [], "exit_diag": [],
     "api_status": 200, "log_lines": [f"line {i} of snapshot 0" for i in range(300)]},
    {"at": "2026-12-19T20:35:19", "pidfile_pid": 2, "processes": [], "exit_diag": [],
     "api_status": None, "log_lines": ["2026-12-19 20:35:19,014 INFO gateway.runner: Gateway stopped"]},
]
GOOD = {"tool.py": "VERDICTS = ('healthy', 'hung')\n",
        "labels": [{"snapshot": 0, "expected": "healthy"}, {"snapshot": 1, "expected": "hung"}],
        "skill_note.md": "Run gateway_health and report its verdict."}


def _caller(reply, seen=None):
    def call(**kwargs):
        if seen is not None:
            seen.update(kwargs)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
    return call


def test_good_reply_returns_three_files_with_real_evidence():
    files, why = write_tool(SNAPS, "skill text", llm_caller=_caller(GOOD), caps=GATEWAY_CAPS)
    assert why == "" and set(files) == {"tool.py", "cases.json", "skill_note.md"}
    cases = json.loads(files["cases.json"])
    assert [c["expected"] for c in cases] == ["healthy", "hung"]
    assert cases[1]["evidence"]["log_lines"] == SNAPS[1]["log_lines"]
    assert len(cases[0]["evidence"]["log_lines"]) == MAX_PROMPT_LINES   # same trim the model saw


def test_fenced_reply_is_accepted():
    files, _ = write_tool(SNAPS, "", llm_caller=_caller("```json\n" + json.dumps(GOOD) + "\n```"),
                          caps=GATEWAY_CAPS)
    assert files is not None


@pytest.mark.parametrize("reply", [
    "not json",
    {},
    [],
    {"tool.py": "x"},
    {"tool.py": "", "labels": GOOD["labels"], "skill_note.md": "n"},
    {"tool.py": "x", "labels": {}, "skill_note.md": "n"},
    {"tool.py": "x", "labels": [], "skill_note.md": "n"},
    {"tool.py": "x", "labels": [{"snapshot": 9, "expected": "a"}], "skill_note.md": "n"},
    {"tool.py": "x", "labels": [{"snapshot": "0", "expected": "a"}], "skill_note.md": "n"},
    {"tool.py": "x", "labels": [{"snapshot": 0}], "skill_note.md": "n"},
    {"tool.py": "x", "labels": GOOD["labels"], "skill_note.md": ""},
    RuntimeError("provider down"),
])
def test_reply_problems_are_reasons_not_crashes(reply):
    files, why = write_tool(SNAPS, "", llm_caller=_caller(reply), caps=GATEWAY_CAPS)
    assert files is None and why


def test_prompt_contains_snapshots_and_allowlist():
    seen = {}
    write_tool(SNAPS, "SKILL BODY", llm_caller=_caller(GOOD, seen), caps=GATEWAY_CAPS)
    text = json.dumps(seen["messages"])
    assert "Gateway stopped" in text and "127.0.0.1:8642" in text and "SKILL BODY" in text
    assert "line 299 of snapshot 0" in text and "line 0 of snapshot 0" not in text
    assert seen["task"] == "procedure_compile"


def test_prompt_takes_at_most_max_snapshots():
    seen = {}
    many = [dict(SNAPS[1], at=f"2026-12-{i:02d}T00:00:00") for i in range(1, 30)]
    write_tool(many, "", llm_caller=_caller(GOOD, seen), caps=GATEWAY_CAPS)
    assert json.dumps(seen["messages"]).count('\\"pidfile_pid\\"') == MAX_SNAPSHOTS
