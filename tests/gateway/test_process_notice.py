"""The background-process notice a user sees in chat (Telegram renders Markdown)."""

from types import SimpleNamespace

from gateway.process_notice import format_process_notice


def _s(output="", exit_code=0, command="python make_images.py"):
    return SimpleNamespace(output_buffer=output, exit_code=exit_code, command=command)


def test_output_goes_in_a_code_block():
    out = "0 /cache/images/openai_codex_gpt-image_1.png\n1 /cache/images/b_2.png\n"
    text = format_process_notice(_s(out), finished=True)
    body = text.split("```", 2)
    assert len(body) == 3, text  # one fenced block
    assert "openai_codex_gpt-image_1.png" in body[1]
    assert "openai_codex" not in body[0]  # nothing with underscores outside the block


def test_no_markdown_strike_marker():
    assert "~" not in format_process_notice(_s("ok\n"), finished=True)


def test_success_and_failure_headers():
    ok = format_process_notice(_s("ok", exit_code=0), finished=True)
    bad = format_process_notice(_s("trace", exit_code=1), finished=True)
    assert ok.startswith("✅") and "finished with exit code 0" in ok
    assert bad.startswith("❌") and "finished with exit code 1" in bad


def test_still_running():
    text = format_process_notice(_s("building...", exit_code=None), finished=False)
    assert text.startswith("⏳") and "is still running" in text


def test_command_is_shown_and_cut():
    text = format_process_notice(_s("x", command="python " + "a" * 300), finished=True)
    first_lines = text.split("```")[0]
    assert "python aaa" in first_lines
    assert len(first_lines) < 200


def test_fence_in_output_cannot_close_the_block():
    text = format_process_notice(_s("before\n```\nafter"), finished=True)
    assert text.count("```") == 2


def test_empty_output_has_no_block():
    text = format_process_notice(_s(""), finished=True)
    assert "```" not in text


def test_output_is_tailed():
    text = format_process_notice(_s("x" * 5000), finished=True, tail_chars=1000)
    assert text.count("x") <= 1000 + 5
