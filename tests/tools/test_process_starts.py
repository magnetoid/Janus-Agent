"""Every place that starts a program is fenced or listed with the reason why not.

``process_starts.txt`` holds the reasons: ``path[::function]<TAB>reason``. A path
that ends in ``/`` covers a folder, one without a function covers the file.
"""
import ast
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST = Path(__file__).with_name("process_starts.txt")
SKIPPED = ("tests/", "website/", "docs/", "evals/")
# What the agent's own tools use must be explained function by function.
PER_FUNCTION = ("tools/", "agent/", "cron/", "janus_cli/kanban_db.py")
REMOTE_BACKENDS = tuple(f"tools/environments/{name}.py" for name in ("docker", "singularity", "ssh"))
FENCED = {"fenced_argv", "wrapped", "run_as_current"}
STARTS = {
    "subprocess": {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"},
    "os": {"system", "popen", "fork", "forkpty", "startfile"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "pty": {"spawn", "fork"},
}
PREFIXES = {"os": ("exec", "spawn", "posix_spawn")}
ANYWHERE = {"StdioServerParameters", "create_subprocess_exec", "create_subprocess_shell",
            "subprocess_exec", "subprocess_shell"}
# Files without any of these need no parsing, which is slow.
_HINT = re.compile(r"subprocess|\bpty\b|PtyProcess|StdioServerParameters|from os import"
                   r"|\bos\.(system|popen|exec|spawn|posix_spawn|fork|startfile)|import os as")


def _is_start(module, name):
    return name in STARTS.get(module, ()) or name.startswith(PREFIXES.get(module, ("\0",)))


class _Finder(ast.NodeVisitor):
    """Collect the line and scopes of each reference to a start, and the fenced scopes.

    A reference is enough, a call is not needed: ``to_thread(subprocess.run, …)``.
    """

    def __init__(self, tree):
        self.modules = {name: name for name in STARTS}
        self.names = set()
        self.stack, self.found, self.fenced = [], [], set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in STARTS:
                        self.modules[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if _is_start(node.module, alias.name) or alias.name in ANYWHERE:
                        self.names.add(alias.asname or alias.name)
        self.visit(tree)

    def _scope(self, node):
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scope

    def visit_Call(self, node):
        if getattr(node.func, "id", getattr(node.func, "attr", "")) in FENCED:
            self.fenced |= {scope for scope in self.stack if not isinstance(scope, ast.ClassDef)}
        self.generic_visit(node)

    def _add(self, node):
        self.found.append((node.lineno, tuple(self.stack)))

    def visit_Attribute(self, node):
        owner = node.value
        module = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
        if (_is_start(self.modules.get(module, ""), node.attr) or node.attr in ANYWHERE
                or (node.attr == "spawn" and "PtyProcess" in module)):
            self._add(node)
        self.generic_visit(node)

    def visit_Name(self, node):
        if node.id in self.names and isinstance(node.ctx, ast.Load):
            self._add(node)

    # A type such as ``subprocess.Popen`` in an annotation starts nothing.
    def visit_arg(self, node):
        pass

    def visit_AnnAssign(self, node):
        if node.value:
            self.visit(node.value)


def starts(text):
    finder = _Finder(ast.parse(text))
    return [(line, ".".join(scope.name for scope in stack) or "<module>", not finder.fenced.isdisjoint(stack))
            for line, stack in finder.found]


def _entries():
    entries = {}
    for line in LIST.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            place, _, reason = line.partition("\t")
            entries[place] = reason.strip()
    return entries


def _covering(path, function, entries):
    """The entry for a start: its function, its file, or a folder above it."""
    parts = path.split("/")
    folders = ["/".join(parts[:i]) + "/" for i in range(len(parts) - 1, 0, -1)]
    for place in (f"{path}::{function}", path, *folders):
        if place in entries:
            return place
    return None


@pytest.fixture(scope="module")
def unfenced():
    listed = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True)
    found = []
    for path in listed.stdout.splitlines():
        if path.startswith(SKIPPED) or not (ROOT / path).is_file():
            continue
        text = (ROOT / path).read_text(encoding="utf-8-sig")
        if _HINT.search(text):
            found += [(path, line, function) for line, function, fenced in starts(text) if not fenced]
    return found


@pytest.mark.timeout(120)  # reads the whole repository
def test_every_process_start_is_fenced_or_explained(unfenced):
    entries = _entries()
    missing = [f"{path}:{line} {function}" for path, line, function in unfenced
               if _covering(path, function, entries) is None]
    assert not missing, (
        "These start a program outside the terminal sandbox. Start it with "
        "tools.environments.fence.run_as_current, or say in process_starts.txt why it "
        "needs no fence:\n" + "\n".join(missing))


def test_no_unused_lines(unfenced):
    entries = _entries()
    used = {_covering(path, function, entries) for path, _line, function in unfenced}
    assert not set(entries) - used


def test_every_line_has_a_reason_and_is_narrow_enough():
    for place, reason in _entries().items():
        assert reason, place
        if place.startswith(PER_FUNCTION) and place not in REMOTE_BACKENDS:
            assert "::" in place, f"{place}: name the function"


@pytest.mark.parametrize("text", [
    "import subprocess\nsubprocess.run([])", "import subprocess as sp\nsp.Popen([])",
    "from subprocess import run as r\nr([])", "from subprocess import check_output\ncheck_output([])",
    "import subprocess\nto_thread(subprocess.run, [])", "import os\nos.system('x')", "import os\nos.popen('x')",
    "import os\nos.execvp('x', [])", "import os\nos.spawnl(0, 'x')", "import os\nos.posix_spawn('x', [], {})",
    "import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec('x')",
    "import asyncio\nasync def f():\n    await asyncio.create_subprocess_shell('x')",
    "import pty\npty.spawn('x')", "from ptyprocess import PtyProcess\nPtyProcess.spawn([])",
    "from winpty import PtyProcess as W\nimport x\nx.PtyProcess.spawn([])",
    "from mcp import StdioServerParameters\nStdioServerParameters(command='x')",
    "def f():\n    import subprocess as _s\n    _s.run([])"])
def test_the_finder_sees(text):
    assert _HINT.search(text)
    assert starts(text) and not any(fenced for _l, _f, fenced in starts(text))


def test_the_finder_knows_fenced_functions_and_types():
    text = ("import subprocess\nclass A:\n    p: subprocess.Popen\n    def f(self, p: subprocess.Popen):\n"
            "        subprocess.run(fenced_argv([]))\n    def g(self):\n        subprocess.run([])\n")
    assert starts(text) == [(5, "A.f", True), (7, "A.g", False)]


# These start in a fixed folder: Janus's own.
_OWN_FOLDER = {"agent/learning_gain.py", "janus_cli/profiles.py", "janus_cli/web_server.py"}


def test_janus_never_runs_python_from_the_folder_it_is_in():
    """``python -m`` and ``-c`` look for modules in the current folder first, which an
    agent may be able to write. ``-P`` and ``-I`` turn that off."""
    loose = re.compile(r'sys\.executable,\s*"-(m|c)"')
    files = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=ROOT, capture_output=True, text=True,
                           check=True).stdout.split("\0")
    found = [name for name in files
             if name and not name.startswith((*SKIPPED, "scripts/", "skills/", "optional-skills/"))
             and name not in _OWN_FOLDER and (ROOT / name).is_file()
             and loose.search((ROOT / name).read_text(encoding="utf-8"))]
    assert not found
