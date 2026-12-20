"""Text of the background-process notices sent to a chat.

Platforms such as Telegram render Markdown, so the process output goes in a
fenced code block: file names with underscores would otherwise turn into
italics, and stray ``~`` into strikethrough.
"""

from __future__ import annotations

_COMMAND_CHARS = 80


def _code_block(output: str) -> str:
    # A fence inside the output must not end the block early.
    text = output.rstrip().replace("```", "'''")
    return f"```\n{text}\n```" if text.strip() else ""


def format_process_notice(session, *, finished: bool, tail_chars: int = 1000) -> str:
    """Chat notice for a background process that finished or printed more."""
    exit_code = getattr(session, "exit_code", None)
    if not finished:
        header = "⏳ Background task is still running"
    elif exit_code in (0, None):
        header = f"✅ Background task finished with exit code {exit_code}"
    else:
        header = f"❌ Background task finished with exit code {exit_code}"

    lines = [header]
    command = " ".join(str(getattr(session, "command", "") or "").split())
    if command:
        if len(command) > _COMMAND_CHARS:
            command = command[: _COMMAND_CHARS - 1] + "…"
        lines.append(f"`{command.replace('`', chr(39))}`")

    buffer = getattr(session, "output_buffer", "") or ""
    block = _code_block(buffer[-tail_chars:] if tail_chars > 0 else "")
    if block:
        lines.append(block)
    return "\n".join(lines)
