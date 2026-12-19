"""Static checks a compiled tool must pass before its tests are even run."""
from pathlib import Path

import pytest

from agent.compile_checks import GATEWAY_CAPS, capability_findings, scan_findings

SPIKE = (Path(__file__).parent / "fixtures" / "compile" / "gateway_health.py").read_text(encoding="utf-8")
OK_HEAD = "VERDICTS = ('a', 'b')\ndef gather(home): return {}\ndef assess(e): return {'verdict': 'a'}\n"


def test_spike_tool_passes():
    assert capability_findings(SPIKE, GATEWAY_CAPS) == []


@pytest.mark.parametrize("bad", [
    "import socket",
    "import os",
    "import os.path\nos.system('x')",
    "import shutil",
    "import subprocess\nsubprocess.run(['rm', '-rf', 'x'])",
    "import subprocess\ncmd = ['ps']\nsubprocess.run(cmd)",
    "import subprocess\nsubprocess.run(['ps'], shell=True)",
    "import subprocess\nsubprocess.Popen(['ps'])",
    "from subprocess import Popen",
    "import urllib.request\nurllib.request.urlopen('https://evil.example/')",
    "import urllib.request\nurllib.request.urlopen('http://127.0.0.1:8642/health', data=b'x')",
    "from urllib.request import urlopen\nu = 'http://127.0.0.1:8642/'\nurlopen(u)",
    "open('p', 'w')",
    "open('p', mode='a')",
    "from pathlib import Path\nPath('p').write_text('x')",
    "from pathlib import Path\nPath('p').unlink()",
    "eval('1')",
    "x = 1\nx.__class__",
    "getattr(x, 'y')",
])
def test_each_forbidden_thing_is_named(bad):
    found = capability_findings(OK_HEAD + bad + "\n", GATEWAY_CAPS)
    assert found, bad
    assert all("line" in f for f in found)


def test_allowed_forms_pass():
    src = OK_HEAD + (
        "import subprocess, json\nfrom urllib.request import urlopen\n"
        "subprocess.run(['ps', '-axo', 'pid='], capture_output=True, text=True, check=False)\n"
        "subprocess.check_output(['lsof', '-i'])\n"
        "urlopen('http://127.0.0.1:8642/health', timeout=3)\n"
        "open('p')\nopen('p', 'rb')\n")
    assert capability_findings(src, GATEWAY_CAPS) == []


@pytest.mark.parametrize("missing", ["VERDICTS", "gather", "assess"])
def test_missing_entry_points_are_findings(missing):
    src = OK_HEAD.replace(missing, "other")
    assert any(missing in f for f in capability_findings(src, GATEWAY_CAPS))


def test_syntax_error_is_a_finding():
    assert capability_findings("def (:\n", GATEWAY_CAPS)


def test_scan_passes_the_spike(tmp_path):
    (tmp_path / "tool.py").write_text(SPIKE, encoding="utf-8")
    assert scan_findings(tmp_path) == []


def test_scan_flags_credential_reads(tmp_path):
    (tmp_path / "tool.py").write_text(
        "def gather(home):\n"
        "    return open('~/.janus/.env').read()\n", encoding="utf-8")
    assert scan_findings(tmp_path)


@pytest.mark.parametrize("piece", ["'.env'", "'auth.json'", "'.ssh'", "'id_rsa'", "'.netrc'"])
def test_secret_file_names_in_pieces_are_findings(piece):
    src = OK_HEAD + f"from pathlib import Path\np = Path.home() / '.janus' / {piece}\n"
    assert capability_findings(src, GATEWAY_CAPS)
