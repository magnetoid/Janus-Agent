"""The insights subcommand resolves the learning/usage flags to a render mode."""
import janus_cli.main as m


def test_resolve_insights_mode_helper():
    assert m._resolve_insights_mode(learning=False, usage=False) == "both"
    assert m._resolve_insights_mode(learning=True, usage=False) == "learning"
    assert m._resolve_insights_mode(learning=False, usage=True) == "usage"
    # both flags -> both
    assert m._resolve_insights_mode(learning=True, usage=True) == "both"


def test_thinking_output_as_text_and_json(tmp_path):
    import json

    from janus_state import SessionDB

    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        db.create_session(session_id="s1", source="cli", model="m")
        for i in range(2):
            db.append_message("s1", role="assistant", content="",
                              tool_calls=[{"id": f"c{i}", "function": {"name": "terminal",
                                                                      "arguments": '{"command": "make"}'}}])
            db.append_message("s1", role="tool", tool_name="terminal", tool_call_id=f"c{i}",
                              content='{"output": "", "exit_code": 2, "error": null}')

        text = m._insights_thinking_output(db, days=30, source=None, as_json=False)
        assert "Same failing call sent again: 1" in text

        data = json.loads(m._insights_thinking_output(db, days=30, source=None, as_json=True))
        assert data["repeats"]["within_session"] == 1
    finally:
        db.close()


def test_thinking_flag_is_parsed():
    import argparse

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers()
    m._add_insights_parser(sub)
    assert parser.parse_args(["insights", "--thinking"]).thinking is True
