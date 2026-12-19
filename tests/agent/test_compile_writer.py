"""The writer: drafts the tool from shown snapshots; a blind second call labels held-out ones."""
import json
from types import SimpleNamespace

import pytest

from agent.compile_checks import GATEWAY_CAPS
from agent.compile_writer import MAX_HOLDOUT, MAX_PROMPT_LINES, MAX_SNAPSHOTS, split_holdout, write_tool


def _snap(i, lines=None):
    return {"at": f"2026-12-19T20:{i:02d}:00", "pidfile_pid": i, "processes": [], "exit_diag": [],
            "api_status": 200, "log_lines": lines or [f"marker-{i}"]}


SNAPS = [_snap(0, [f"line {k} of snapshot 0" for k in range(300)]), _snap(1), _snap(2), _snap(3)]
TOOL = "VERDICTS = ('healthy', 'hung')\n"
GOOD = {"tool.py": TOOL,
        "labels": [{"snapshot": 0, "expected": "healthy"}, {"snapshot": 1, "expected": "hung"}],
        "skill_note.md": "Run gateway_health and report its verdict."}
HELD = {"labels": [{"snapshot": 0, "expected": "hung"}]}


def _caller(writer=GOOD, labeller=HELD, seen=None):
    def call(**kwargs):
        if seen is not None:
            seen.setdefault(kwargs["task"], []).append(kwargs)
        reply = writer if kwargs["task"] == "procedure_compile" else labeller
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
    return call


def test_split_holds_out_every_third_and_caps():
    shown, held = split_holdout(SNAPS)
    assert [s["pidfile_pid"] for s in held] == [2]
    assert [s["pidfile_pid"] for s in shown] == [0, 1, 3]
    many = [_snap(i) for i in range(40)]
    shown, held = split_holdout(many)
    assert len(held) == MAX_HOLDOUT and len(shown) == MAX_SNAPSHOTS
    assert not {s["pidfile_pid"] for s in shown} & {s["pidfile_pid"] for s in held}


def test_good_replies_give_shown_and_held_out_cases_with_real_evidence():
    files, why = write_tool(SNAPS, "skill text", llm_caller=_caller(), caps=GATEWAY_CAPS)
    assert why == "" and set(files) == {"tool.py", "cases.json", "skill_note.md"}
    cases = json.loads(files["cases.json"])
    assert [c["expected"] for c in cases] == ["healthy", "hung", "hung"]
    assert cases[2]["held_out"] is True and cases[2]["evidence"]["log_lines"] == ["marker-2"]
    assert len(cases[0]["evidence"]["log_lines"]) == MAX_PROMPT_LINES   # same trim the model saw


def test_writer_never_sees_held_out_and_labeller_never_sees_the_tool():
    seen = {}
    write_tool(SNAPS, "SKILL BODY", llm_caller=_caller(seen=seen), caps=GATEWAY_CAPS)
    writer = json.dumps(seen["procedure_compile"][0]["messages"])
    labeller = json.dumps(seen["procedure_compile_labels"][0]["messages"])
    assert "marker-2" not in writer and "marker-1" in writer and "127.0.0.1:8642" in writer
    assert "marker-2" in labeller and "VERDICTS" not in labeller and "healthy, hung" in labeller
    assert "SKILL BODY" in labeller and "line 299 of snapshot 0" in writer
    assert "line 0 of snapshot 0" not in writer


def test_fenced_reply_is_accepted():
    files, _ = write_tool(SNAPS, "", llm_caller=_caller(writer="```json\n" + json.dumps(GOOD) + "\n```"),
                          caps=GATEWAY_CAPS)
    assert files is not None


@pytest.mark.parametrize("reply", [
    "not json",
    {},
    [],
    {"tool.py": "x"},
    {"tool.py": "", "labels": GOOD["labels"], "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": {}, "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": [], "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": [{"snapshot": 9, "expected": "a"}], "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": [{"snapshot": "0", "expected": "a"}], "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": [{"snapshot": 0}], "skill_note.md": "n"},
    {"tool.py": TOOL, "labels": GOOD["labels"], "skill_note.md": ""},
    {"tool.py": "VERDICTS = tuple(['a'])\n", "labels": GOOD["labels"], "skill_note.md": "n"},
    RuntimeError("provider down"),
])
def test_writer_problems_are_reasons_not_crashes(reply):
    files, why = write_tool(SNAPS, "", llm_caller=_caller(writer=reply), caps=GATEWAY_CAPS)
    assert files is None and why


@pytest.mark.parametrize("reply", ["no", {}, {"labels": [{"snapshot": 5, "expected": "hung"}]},
                                   RuntimeError("down")])
def test_labeller_problems_are_reasons_not_crashes(reply):
    files, why = write_tool(SNAPS, "", llm_caller=_caller(labeller=reply), caps=GATEWAY_CAPS)
    assert files is None and "held-out" in why


def test_too_few_snapshots_to_hold_out():
    files, why = write_tool(SNAPS[:2], "", llm_caller=_caller(), caps=GATEWAY_CAPS)
    assert files is None and "hold" in why
