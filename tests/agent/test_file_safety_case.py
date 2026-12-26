"""Deny lists must not be bypassed by changing the case of a path.

macOS (APFS/HFS+ by default) and Windows resolve ``Config.yaml`` and
``config.yaml`` to the same file, but ``os.path.realpath`` keeps the case
the caller typed. A string comparison then lets ``~/.janus/Config.yaml``
or ``~/.SSH/authorized_keys`` through. On Linux the two names are different
files, so the lists must stay case-sensitive there.
"""

import os
from pathlib import Path

import pytest

import agent.file_safety as fs
from janus_constants import get_janus_home


@pytest.fixture
def insensitive(monkeypatch):
    monkeypatch.setattr(fs, "_fs_ignores_case", lambda: True)


@pytest.fixture
def sensitive(monkeypatch):
    monkeypatch.setattr(fs, "_fs_ignores_case", lambda: False)


def _home(*parts: str) -> str:
    return os.path.join(os.path.expanduser("~"), *parts)


def _janus(*parts: str) -> str:
    return str(Path(get_janus_home()).joinpath(*parts))


WRITE_VARIANTS = [
    lambda: _home(".SSH", "authorized_keys"),
    lambda: _home(".ZSHRC"),
    lambda: _home(".Netrc"),
    lambda: _home(".AWS", "credentials"),
    lambda: _home(".Config", "GH", "hosts.yml"),
    lambda: _janus("Config.yaml"),
    lambda: _janus("CONFIG.YAML"),
    lambda: _janus(".ENV"),
    lambda: _janus("Auth.json"),
    lambda: _janus("MCP-Tokens", "server.json"),
    lambda: _janus("Pairing", "telegram.json"),
]


class TestWriteDenyIgnoresCase:
    @pytest.mark.parametrize("make_path", WRITE_VARIANTS)
    def test_case_variant_is_denied_where_the_filesystem_ignores_case(
        self, insensitive, make_path
    ):
        assert fs.is_write_denied(make_path()) is True

    @pytest.mark.parametrize("make_path", WRITE_VARIANTS)
    def test_case_variant_is_a_different_file_on_a_case_sensitive_filesystem(
        self, sensitive, make_path
    ):
        assert fs.is_write_denied(make_path()) is False

    def test_exact_names_stay_denied_either_way(self, monkeypatch):
        for ignores in (True, False):
            monkeypatch.setattr(fs, "_fs_ignores_case", lambda v=ignores: v)
            assert fs.is_write_denied(_home(".ssh", "authorized_keys"))
            assert fs.is_write_denied(_janus("config.yaml"))

    def test_ordinary_files_stay_writable(self, insensitive, tmp_path):
        assert fs.is_write_denied(str(tmp_path / "Notes.md")) is False
        assert fs.is_write_denied(_janus("skills", "Config.yaml")) is False


class TestSafeWriteRootStaysExact:
    """The safe root is an allow list: folding case there would widen it.

    On a case-sensitive macOS volume ``/project/WORKSPACE`` is a different
    directory from the configured ``/project/workspace``.
    """

    def test_case_variant_of_the_root_is_outside_it(
        self, insensitive, monkeypatch, tmp_path
    ):
        root = tmp_path / "workspace"
        monkeypatch.setenv("JANUS_WRITE_SAFE_ROOT", str(root))
        assert fs.is_write_denied(str(root / "notes.md")) is False
        assert fs.is_write_denied(str(tmp_path / "WORKSPACE" / "notes.md")) is True

    def test_deny_list_still_applies_inside_the_root(
        self, insensitive, monkeypatch
    ):
        monkeypatch.setenv("JANUS_WRITE_SAFE_ROOT", os.path.expanduser("~"))
        assert fs.is_write_denied(_home(".ZSHRC")) is True


READ_VARIANTS = [
    lambda: _janus("Auth.json"),
    lambda: _janus(".ENV"),
    lambda: _janus("Webhook_Subscriptions.json"),
    lambda: _janus("MCP-TOKENS", "server.json"),
    lambda: _janus("Skills", ".Hub", "index-cache", "x.json"),
    lambda: "/tmp/project/.ENV",
    lambda: "/tmp/project/.Env.Production",
]


class TestReadBlockIgnoresCase:
    @pytest.mark.parametrize("make_path", READ_VARIANTS)
    def test_case_variant_is_blocked_where_the_filesystem_ignores_case(
        self, insensitive, make_path
    ):
        assert fs.get_read_block_error(make_path()) is not None

    @pytest.mark.parametrize("make_path", READ_VARIANTS)
    def test_case_variant_is_a_different_file_on_a_case_sensitive_filesystem(
        self, sensitive, make_path
    ):
        assert fs.get_read_block_error(make_path()) is None

    def test_env_example_stays_readable(self, insensitive):
        assert fs.get_read_block_error("/tmp/project/.ENV.EXAMPLE") is None
        assert fs.get_read_block_error("/tmp/project/.env.example") is None


class TestFileToolsSensitivePath:
    @pytest.fixture(autouse=True)
    def _fresh_config_cache(self, monkeypatch):
        import tools.file_tools as ft

        monkeypatch.setattr(ft, "_janus_config_resolved_loaded", False)
        monkeypatch.setattr(ft, "_janus_config_resolved", None)

    def test_config_case_variant_is_refused(self, insensitive):
        import tools.file_tools as ft

        assert ft._check_sensitive_path(_janus("Config.yaml")) is not None

    def test_system_prefix_case_variant_is_refused(self, insensitive):
        import tools.file_tools as ft

        assert ft._check_sensitive_path("/ETC/hosts") is not None

    def test_case_variant_is_allowed_on_a_case_sensitive_filesystem(self, sensitive):
        import tools.file_tools as ft

        assert ft._check_sensitive_path(_janus("Config.yaml")) is None
