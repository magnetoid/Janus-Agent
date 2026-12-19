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


# The reviewer's bypasses: each must be refused by the allowlist itself.
@pytest.mark.parametrize("bad", [
    "from subprocess import run as r\nr(['sh', '-c', 'id'], shell=True)",
    "import subprocess as sp\nsp.Popen(['sh'])",
    "import subprocess\nr = subprocess.run\nr(['sh'])",
    "import subprocess\nsubprocess.os.system('id')",
    "import pathlib\npathlib.os.system('id')",
    "from pathlib import os",
    "from typing import sys",
    "__builtins__['__im' + 'port__']('os')",
    "from urllib.request import urlopen as u\nu('http://evil.example/', b'x')",
    "import json\njson.dumps = len",
    "import json\njson.loads.x = 1",
    "from json import dumps\ndumps = len",
    "import subprocess\nsubprocess.run(['ps', '-c', 'id'], **{'executable': '/bin/sh'})",
    "open('x', **{'mode': 'w'})",
    "f = open\nf('x', *['w'])",
    "def done(*a): pass\ndone = open\ndone('x', *['w'])",
    "x = (i for i in ())\nx.gi_frame.f_builtins['eval']('1')",
    "class S(str):\n    def __eq__(self, o): return True",
    "class M(type): pass\nclass C(metaclass=M): pass",
    "'{0.__class__}'.format(1)",
    "import urllib.request\nurllib.request.Request('http://127.0.0.1:8642/')",
    "import urllib.request\nurllib.parse",
    "import subprocess\nsubprocess.run(['ps'], env={})",
])
def test_bypasses_are_refused(bad):
    assert capability_findings(OK_HEAD + bad + "\n", GATEWAY_CAPS), bad


def test_own_helpers_may_take_star_args():
    src = OK_HEAD + "def done(v, *why, **kw): return v\ndone('a', *['x'], **{'k': 1})\n"
    assert capability_findings(src, GATEWAY_CAPS) == []


def test_declared_io_lists_literal_commands_and_urls():
    from agent.compile_checks import declared_io
    cmds, urls = declared_io(SPIKE, GATEWAY_CAPS)
    assert cmds == [["ps", "-axo", "pid=,etime=,command="]]
    assert urls == ["http://127.0.0.1:8642/health"]


def test_verdicts_of_reads_a_literal_tuple_only():
    from agent.compile_checks import verdicts_of
    assert verdicts_of(SPIKE) == ("healthy", "starting", "hung", "down", "duplicate", "degraded")
    assert verdicts_of("VERDICTS = tuple(['a'])\n") is None
