"""Shell spellings that must not hide a command from the approval checks.

The shell joins a backslash-newline and drops quote characters before it
runs anything, so the detector has to look at the command the same way.
"""

import pytest

from tools.approval import detect_dangerous_command, detect_hardline_command


class TestLineContinuation:
    @pytest.mark.parametrize("command", [
        "git reset \\\n--hard",
        "r\\\nm -rf ~/project",
        "rm \\\n  -rf build",
        "git reset \\\r\n--hard",
        "chmod \\\n-R 777 .",
    ])
    def test_joined_before_matching(self, command):
        assert detect_dangerous_command(command)[0] is True

    def test_hardline_sees_through_a_continuation(self):
        assert detect_hardline_command("rm -rf \\\n/")[0] is True

    def test_plain_multiline_safe_command_stays_safe(self):
        assert detect_dangerous_command("echo one \\\n  two")[0] is False


class TestQuotedWords:
    @pytest.mark.parametrize("command", [
        '"rm" -rf build',
        "'rm' -rf build",
        'r"m" -rf build',
        '"git" reset --hard',
        'git "reset" --hard',
        'rm "-rf" build',
    ])
    def test_quoted_command_word_is_dangerous(self, command):
        assert detect_dangerous_command(command)[0] is True

    @pytest.mark.parametrize("command", [
        'rm -rf "/"',
        "rm -rf '/'",
        'rm -rf "$HOME"',
        'rm -rf "$HOME"/',
        'rm -rf "${HOME}"',
        "rm -rf ${HOME}",
        'rm -rf "/etc"',
        '"rm" -rf /',
        'rm -rf "/"*',
    ])
    def test_quoted_target_is_hardline(self, command):
        assert detect_hardline_command(command)[0] is True

    @pytest.mark.parametrize("command", [
        # No expansion happens here: these name a file literally called
        # "~" or "$HOME", and removing one is how people clean up after a
        # typo. Still dangerous (recursive delete), but not unrecoverable.
        'rm -rf "~"',
        "rm -rf '~'",
        "rm -rf '$HOME'",
    ])
    def test_literal_tilde_or_dollar_name_is_not_hardline(self, command):
        assert detect_hardline_command(command)[0] is False
        assert detect_dangerous_command(command)[0] is True

    @pytest.mark.parametrize("command", [
        'git commit -m "reboot"',
        'echo "shutdown"',
        'grep "halt" notes.txt',
        'ls "my dir"',
        "echo 'hello world'",
    ])
    def test_quoted_text_does_not_create_matches(self, command):
        assert detect_hardline_command(command)[0] is False
        assert detect_dangerous_command(command)[0] is False

    def test_patterns_that_look_for_a_quote_still_match(self):
        assert detect_dangerous_command('echo x > "/etc/hosts"')[0] is True


class TestSudoStdinGuard:
    @pytest.mark.parametrize("command", [
        'echo guess | "sudo" -S whoami',
        "echo guess | sudo \\\n-S whoami",
        'echo guess | sudo "-S" whoami',
    ])
    def test_quotes_and_continuations_do_not_hide_sudo_stdin(self, command, monkeypatch):
        from tools.approval import _check_sudo_stdin_guard

        monkeypatch.delenv("SUDO_PASSWORD", raising=False)
        assert _check_sudo_stdin_guard(command)[0] is True
