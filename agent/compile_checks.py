"""Checks a compiled tool must pass, written so they never trust the tool's writer.

Static (this file): an AST allowlist that makes a phase-1 tool read-only by
construction, and the skills security scan. Dynamic (also here): the tool's
cases and their mutations run by ``agent/compile_harness.py`` inside Docker,
with no network and the bundle mounted read-only.
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Tuple


@dataclass(frozen=True)
class Caps:
    """What one compiled tool may touch."""
    commands: FrozenSet[str]
    url_prefixes: Tuple[str, ...]


GATEWAY_CAPS = Caps(commands=frozenset({"ps", "lsof"}), url_prefixes=("http://127.0.0.1:8642/",))

_MODULES = frozenset({"__future__", "json", "re", "datetime", "dataclasses", "typing", "pathlib",
                      "subprocess", "urllib.request", "collections", "time", "math"})
_SUBPROCESS_NAMES = frozenset({"run", "check_output", "PIPE", "DEVNULL", "CalledProcessError",
                               "TimeoutExpired"})
_SUBPROCESS_CALLS = frozenset({"run", "check_output"})
_FORBIDDEN_NAMES = frozenset({"eval", "exec", "compile", "__import__", "getattr", "setattr",
                              "delattr", "globals", "locals", "vars", "breakpoint", "input"})
_WRITING_METHODS = frozenset({"write_text", "write_bytes", "unlink", "rename", "mkdir", "rmdir",
                              "chmod", "touch", "symlink_to", "hardlink_to"})
_READ_MODES = frozenset({"r", "rb"})
_SECRET_NAMES = (".env", "auth.json", ".ssh", "id_rsa", ".netrc", ".pgpass", "credentials",
                 "keychain")
_ENTRY_POINTS = ("VERDICTS", "gather", "assess")


def _const_str(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class _Checker(ast.NodeVisitor):
    def __init__(self, caps: Caps) -> None:
        self.caps = caps
        self.found: List[str] = []
        self.from_subprocess: set = set()
        self.from_urllib: set = set()

    def bad(self, node: ast.AST, why: str) -> None:
        self.found.append(f"line {getattr(node, 'lineno', '?')}: {why}")

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name not in _MODULES:
                self.bad(node, f"import of {alias.name} is not allowed")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        if mod not in _MODULES or node.level:
            self.bad(node, f"import from {mod or '.'} is not allowed")
            return
        names = {a.name for a in node.names}
        if mod == "subprocess":
            for n in names - _SUBPROCESS_NAMES:
                self.bad(node, f"subprocess.{n} is not allowed")
            self.from_subprocess |= names & _SUBPROCESS_CALLS
        elif mod == "urllib.request":
            for n in names - {"urlopen"}:
                self.bad(node, f"urllib.request.{n} is not allowed")
            self.from_urllib |= names & {"urlopen"}

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in _FORBIDDEN_NAMES:
            self.bad(node, f"{node.id} is not allowed")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        base = node.value
        if node.attr.startswith("__"):
            self.bad(node, f"dunder attribute {node.attr} is not allowed")
        elif node.attr in _WRITING_METHODS:
            self.bad(node, f".{node.attr}() writes to disk")
        elif isinstance(base, ast.Name) and base.id == "subprocess" and node.attr not in _SUBPROCESS_NAMES:
            self.bad(node, f"subprocess.{node.attr} is not allowed")
        elif isinstance(base, ast.Name) and base.id == "urllib" and node.attr != "request":
            self.bad(node, f"urllib.{node.attr} is not allowed")
        elif (isinstance(base, ast.Attribute) and base.attr == "request"
              and isinstance(base.value, ast.Name) and base.value.id == "urllib"
              and node.attr != "urlopen"):
            self.bad(node, f"urllib.request.{node.attr} is not allowed")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            low = node.value.lower()
            for name in _SECRET_NAMES:
                if name in low:
                    self.bad(node, f"names a secret file ({name})")
                    break

    def _called(self, node: ast.Call, module: str, names: set, imported: set) -> str | None:
        f = node.func
        if isinstance(f, ast.Name) and f.id in imported:
            return f.id
        if isinstance(f, ast.Attribute) and f.attr in names:
            v = f.value
            if module == "subprocess" and isinstance(v, ast.Name) and v.id == "subprocess":
                return f.attr
            if (module == "urllib.request" and isinstance(v, ast.Attribute) and v.attr == "request"
                    and isinstance(v.value, ast.Name) and v.value.id == "urllib"):
                return f.attr
        return None

    def visit_Call(self, node: ast.Call) -> None:
        kw: Dict[str, ast.AST] = {k.arg: k.value for k in node.keywords if k.arg is not None}
        if self._called(node, "subprocess", set(_SUBPROCESS_CALLS), self.from_subprocess):
            self._check_command(node, kw)
        elif self._called(node, "urllib.request", {"urlopen"}, self.from_urllib):
            url = _const_str(node.args[0]) if node.args else None
            if url is None or not url.startswith(self.caps.url_prefixes):
                self.bad(node, "urlopen needs a literal URL on the allowlist")
            if "data" in kw or len(node.args) > 1:
                self.bad(node, "urlopen may not send data")
        else:
            self._check_open(node, kw)
        self.generic_visit(node)

    def _check_command(self, node: ast.Call, kw: Dict[str, ast.AST]) -> None:
        cmd = node.args[0] if node.args else kw.get("args")
        items = cmd.elts if isinstance(cmd, (ast.List, ast.Tuple)) else None
        words = [_const_str(e) for e in items or []]
        if not words or None in words or words[0] not in self.caps.commands:
            self.bad(node, f"commands must be literal lists starting with one of {sorted(self.caps.commands)}")
        for k in ("shell", "executable", "cwd", "env"):
            if k in kw:
                self.bad(node, f"subprocess {k}= is not allowed")

    def _check_open(self, node: ast.Call, kw: Dict[str, ast.AST]) -> None:
        f = node.func
        if isinstance(f, ast.Name) and f.id == "open":
            mode = node.args[1] if len(node.args) > 1 else kw.get("mode")
        elif isinstance(f, ast.Attribute) and f.attr == "open":
            mode = node.args[0] if node.args else kw.get("mode")
        else:
            return
        if mode is not None and _const_str(mode) not in _READ_MODES:
            self.bad(node, "files may only be opened for reading")


def capability_findings(source: str, caps: Caps) -> List[str]:
    """Every way ``source`` steps outside what a read-only compiled tool may do."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"line {exc.lineno}: syntax error: {exc.msg}"]
    checker = _Checker(caps)
    checker.visit(tree)
    defined = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)
    for name in _ENTRY_POINTS:
        if name not in defined:
            checker.found.append(f"line 1: module must define {name}")
    return checker.found


def scan_findings(bundle_dir: Path) -> List[str]:
    """Security-scan findings that block a compiled tool (empty when it may go on)."""
    from agent.draft_scan import NEEDS_A_PERSON
    from tools.skills_guard import scan_skill
    result = scan_skill(Path(bundle_dir), source="agent-created")
    out = [f"{f.severity} {f.category}: {f.description}" for f in result.findings
           if f.severity in ("high", "critical") or f.category in NEEDS_A_PERSON]
    if result.verdict != "safe" and not out:
        out.append(f"security scan verdict: {result.verdict}")
    return out


# ── running the cases in Docker ──────────────────────────────────────────────

IMAGE = "python:3.11-slim"
_OUTPUT_CAP = 1_000_000


class SandboxUnavailable(Exception):
    """Docker cannot run the tests here, so nothing may be proposed."""


def _docker(args: List[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                          check=False)


def docker_probe() -> None:
    """Raise SandboxUnavailable unless Docker answers and has the test image."""
    if not shutil.which("docker"):
        raise SandboxUnavailable("docker is not installed")
    try:
        if _docker(["info"], 5).returncode != 0:
            raise SandboxUnavailable("docker is not running")
        if _docker(["image", "inspect", IMAGE], 10).returncode != 0:
            if _docker(["pull", IMAGE], 300).returncode != 0:
                raise SandboxUnavailable(f"could not get the {IMAGE} image")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxUnavailable(f"docker is not running ({type(exc).__name__})") from exc


def docker_runner(bundle_dir: Path, mode: str = "cases", *args: str,
                  timeout: int = 60) -> Tuple[int, str]:
    """Run the bundle's harness in a locked-down container. (exit code, output)."""
    docker_probe()
    name = f"janus-compile-{uuid.uuid4().hex[:12]}"
    cmd = ["run", "--rm", "--name", name, "--network", "none", "--read-only",
           "--memory", "256m", "--pids-limit", "64", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges", "-v", f"{Path(bundle_dir).resolve()}:/w:ro",
           "-w", "/w", IMAGE, "python", "-I", "compile_harness.py", mode, *args]
    try:
        p = _docker(cmd, timeout)
    except subprocess.TimeoutExpired:
        try:
            _docker(["kill", name], 10)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return 124, "timed out"
    if p.returncode == 0:
        return 0, p.stdout[:_OUTPUT_CAP]
    return p.returncode, (p.stdout[-1000:] + p.stderr[-1000:])


def run_cases(bundle_dir: Path, runner: Callable[..., Tuple[int, str]] = docker_runner,
              timeout: int = 60) -> Dict[str, Any]:
    """The harness report for a bundle, or {"ok": False, "error": why}."""
    rc, out = runner(bundle_dir, "cases")
    if rc == 124:
        return {"ok": False, "error": f"timed out after {timeout} s"}
    if rc != 0:
        last = (out.strip().splitlines() or ["no output"])[-1]
        return {"ok": False, "error": f"harness failed (exit {rc}): {last[:300]}"}
    try:
        report = json.loads(out)
    except ValueError:
        return {"ok": False, "error": "harness output is not JSON"}
    if not isinstance(report, dict):
        return {"ok": False, "error": "harness output is not an object"}
    return report
