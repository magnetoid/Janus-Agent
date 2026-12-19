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
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple


@dataclass(frozen=True)
class Caps:
    """What one compiled tool may touch."""
    commands: FrozenSet[str]
    url_prefixes: Tuple[str, ...]


GATEWAY_CAPS = Caps(commands=frozenset({"ps", "lsof"}), url_prefixes=("http://127.0.0.1:8642/",))

# Every name a compiled tool may import, per module. Anything not listed is refused:
# this is an allowlist, so a module that re-exports os/sys (pathlib.os, typing.sys)
# gives the tool nothing.
_ALLOWED: Dict[str, FrozenSet[str]] = {
    "__future__": frozenset({"annotations"}),
    "json": frozenset({"loads", "dumps", "JSONDecodeError"}),
    "re": frozenset({"compile", "match", "search", "fullmatch", "findall", "finditer", "sub",
                     "split", "escape", "IGNORECASE", "MULTILINE", "DOTALL", "I", "M", "S"}),
    "datetime": frozenset({"datetime", "timedelta", "timezone", "date"}),
    "dataclasses": frozenset({"dataclass", "field", "asdict"}),
    "typing": frozenset({"Any", "Dict", "List", "Optional", "Tuple", "Iterable", "Sequence",
                         "Set", "FrozenSet", "Union", "Mapping"}),
    "pathlib": frozenset({"Path"}),
    "subprocess": frozenset({"run", "check_output", "PIPE", "DEVNULL", "CalledProcessError",
                             "TimeoutExpired"}),
    "urllib.request": frozenset({"urlopen"}),
    "collections": frozenset({"Counter", "defaultdict", "deque", "OrderedDict", "namedtuple"}),
    "time": frozenset({"time", "monotonic", "sleep"}),
    "math": frozenset({"floor", "ceil", "inf", "isfinite", "isnan", "fabs"}),
}
_COMMANDS = frozenset({("subprocess", "run"), ("subprocess", "check_output")})
_URLOPEN = ("urllib.request", "urlopen")
_FORBIDDEN_NAMES = frozenset({"eval", "exec", "compile", "getattr", "setattr", "delattr",
                              "globals", "locals", "vars", "breakpoint", "input", "help",
                              "exit", "quit", "memoryview", "classmethod", "staticmethod"})
_WRITING_METHODS = frozenset({"write_text", "write_bytes", "unlink", "rename", "mkdir", "rmdir",
                              "chmod", "touch", "symlink_to", "hardlink_to"})
# Frame, code and generator internals lead back to builtins without a dunder.
_INTERNAL_PREFIXES = ("gi_", "cr_", "ag_", "f_", "tb_", "co_", "func_")
_READ_MODES = frozenset({"r", "rb"})
_SECRET_NAMES = (".env", "auth.json", ".ssh", "id_rsa", ".netrc", ".pgpass", "credentials",
                 "keychain")
_ENTRY_POINTS = ("VERDICTS", "gather", "assess")


def _const_str(node: Optional[ast.AST]) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class _Checker(ast.NodeVisitor):
    """Allowlist walk: every import, module attribute, call shape and name is checked."""

    def __init__(self, caps: Caps, call_funcs: Set[int], own_defs: Set[str]) -> None:
        self.caps = caps
        self.call_funcs = call_funcs          # id() of every node that is a Call's func
        self.own_defs = own_defs              # functions the tool defines and never rebinds
        self.found: List[str] = []
        self.modules: Dict[str, str] = {}     # local name -> module ("urllib" -> "urllib.request")
        self.imported: Dict[str, Tuple[str, str]] = {}  # local name -> (module, name)
        self.commands: List[List[str]] = []
        self.urls: List[str] = []

    def bad(self, node: ast.AST, why: str) -> None:
        self.found.append(f"line {getattr(node, 'lineno', '?')}: {why}")

    # imports --------------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                self.bad(node, f"import ... as is not allowed ({alias.name})")
            elif alias.name not in _ALLOWED or alias.name == "__future__":
                self.bad(node, f"import of {alias.name} is not allowed")
            else:
                self.modules[alias.name.split(".")[0]] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or ""
        if node.level or mod not in _ALLOWED:
            self.bad(node, f"import from {mod or '.'} is not allowed")
            return
        for alias in node.names:
            if alias.asname:
                self.bad(node, f"from {mod} import ... as is not allowed")
            elif alias.name not in _ALLOWED[mod]:
                self.bad(node, f"{mod}.{alias.name} is not allowed")
            else:
                self.imported[alias.name] = (mod, alias.name)

    # what a name or attribute refers to -----------------------------------
    def _qual(self, node: ast.AST) -> Optional[Tuple[str, str]]:
        if isinstance(node, ast.Name) and node.id in self.imported:
            return self.imported[node.id]
        if isinstance(node, ast.Attribute):
            base = node.value
            if isinstance(base, ast.Name) and self.modules.get(base.id) not in (None, "urllib.request"):
                return (self.modules[base.id], node.attr)
            if (isinstance(base, ast.Attribute) and base.attr == "request"
                    and isinstance(base.value, ast.Name) and self.modules.get(base.value.id) == "urllib.request"):
                return ("urllib.request", node.attr)
        return None

    def _protected(self, node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and (node.id in self.modules or node.id in self.imported)) \
            or self._qual(node) is not None

    def _call_only(self, node: ast.AST) -> None:
        q = self._qual(node)
        if (q in _COMMANDS or q == _URLOPEN) and id(node) not in self.call_funcs:
            self.bad(node, f"{q[0]}.{q[1]} may only be called directly")

    def visit_Name(self, node: ast.Name) -> None:
        if node.id.startswith("__"):
            self.bad(node, f"dunder name {node.id} is not allowed")
        elif node.id in _FORBIDDEN_NAMES:
            self.bad(node, f"{node.id} is not allowed")
        elif not isinstance(node.ctx, ast.Load) and (node.id in self.modules or node.id in self.imported):
            self.bad(node, f"rebinding the imported name {node.id} is not allowed")
        self._call_only(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        base = node.value
        attr = node.attr
        if attr.startswith("__") or attr.startswith(_INTERNAL_PREFIXES) or attr == "mro":
            self.bad(node, f"attribute {attr} is not allowed")
        elif attr in _WRITING_METHODS:
            self.bad(node, f".{attr}() writes to disk")
        elif isinstance(base, ast.Name) and base.id in self.modules:
            mod = self.modules[base.id]
            if mod == "urllib.request":
                if attr != "request":
                    self.bad(node, f"urllib.{attr} is not allowed")
            elif attr not in _ALLOWED[mod]:
                self.bad(node, f"{mod}.{attr} is not allowed")
        elif (isinstance(base, ast.Attribute) and base.attr == "request"
              and isinstance(base.value, ast.Name) and self.modules.get(base.value.id) == "urllib.request"
              and attr not in _ALLOWED["urllib.request"]):
            self.bad(node, f"urllib.request.{attr} is not allowed")
        if not isinstance(node.ctx, ast.Load) and self._protected(base):
            self.bad(node, "changing an imported module or name is not allowed")
        self._call_only(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            low = node.value.lower()
            if "__" in low:
                self.bad(node, "strings may not contain '__'")
            for name in _SECRET_NAMES:
                if name in low:
                    self.bad(node, f"names a secret file ({name})")
                    break

    def _no_dunder_def(self, node: ast.AST, name: str) -> None:
        if name.startswith("__"):
            self.bad(node, f"defining {name} is not allowed")

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._no_dunder_def(node, node.name)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._no_dunder_def(node, node.name)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._no_dunder_def(node, node.name)
        if node.keywords:
            self.bad(node, "class keywords (metaclass=...) are not allowed")
        self.generic_visit(node)

    # calls ----------------------------------------------------------------
    def visit_Call(self, node: ast.Call) -> None:
        starred = any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords)
        if starred and not (isinstance(node.func, ast.Name) and node.func.id in self.own_defs):
            self.bad(node, "*args and **kwargs are only allowed when calling the tool's own functions")
        kw: Dict[str, ast.AST] = {k.arg: k.value for k in node.keywords if k.arg is not None}
        q = self._qual(node.func)
        if q in _COMMANDS:
            self._check_command(node, kw)
        elif q == _URLOPEN:
            url = _const_str(node.args[0]) if node.args else None
            if url is None or not url.startswith(self.caps.url_prefixes):
                self.bad(node, "urlopen needs a literal URL on the allowlist")
            elif not any(k not in ("timeout",) for k in kw) and len(node.args) == 1:
                self.urls.append(url)
            if "data" in kw or len(node.args) > 1 or set(kw) - {"timeout"}:
                self.bad(node, "urlopen may only take a URL and timeout")
        else:
            self._check_open(node, kw)
        self.generic_visit(node)

    def _check_command(self, node: ast.Call, kw: Dict[str, ast.AST]) -> None:
        cmd = node.args[0] if node.args else kw.get("args")
        items = cmd.elts if isinstance(cmd, (ast.List, ast.Tuple)) else None
        words = [_const_str(e) for e in items or []]
        if not words or any(w is None for w in words) or words[0] not in self.caps.commands:
            self.bad(node, f"commands must be literal lists starting with one of {sorted(self.caps.commands)}")
        else:
            self.commands.append([w for w in words if w is not None])
        for k in set(kw) - {"args", "capture_output", "text", "check", "timeout", "stdout", "stderr",
                            "encoding", "errors", "universal_newlines"}:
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


def _check(source: str, caps: Caps) -> Tuple[List[str], "_Checker | None"]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"line {exc.lineno}: syntax error: {exc.msg}"], None
    funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    defs = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    stored = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
    stored |= {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments)
               for a in [*n.posonlyargs, *n.args, *n.kwonlyargs]}
    checker = _Checker(caps, funcs, defs - stored)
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
    return checker.found, checker


def capability_findings(source: str, caps: Caps) -> List[str]:
    """Every way ``source`` steps outside what a read-only compiled tool may do."""
    return _check(source, caps)[0]


def declared_io(source: str, caps: Caps) -> Tuple[List[List[str]], List[str]]:
    """The exact commands and URLs a tool that passed the check uses (literal by rule)."""
    found, checker = _check(source, caps)
    if found or checker is None:
        raise ValueError("tool failed the capability check")
    cmds: List[List[str]] = []
    for c in checker.commands:
        if c not in cmds:
            cmds.append(c)
    return cmds, sorted(set(checker.urls))


def verdicts_of(source: str) -> Optional[Tuple[str, ...]]:
    """The tool's VERDICTS if it is a literal tuple/list of strings at module level."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "VERDICTS"
                                                 for t in node.targets)
                and isinstance(node.value, (ast.Tuple, ast.List))):
            vals = [_const_str(e) for e in node.value.elts]
            if vals and all(v for v in vals):
                return tuple(v for v in vals if v)
    return None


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


HARNESS = Path(__file__).with_name("compile_harness.py")


def docker_runner(bundle_dir: Path, mode: str = "cases", *args: str, stdin: str = "",
                  timeout: int = 60) -> Tuple[int, str]:
    """Run Janus's harness on the bundle's tool.py in a locked-down container.

    Only tool.py and the harness are mounted (read-only); the cases arrive on
    stdin, so the tool cannot read them. Returns (exit code, output)."""
    docker_probe()
    name = f"janus-compile-{uuid.uuid4().hex[:12]}"
    cmd = ["run", "-i", "--rm", "--name", name, "--network", "none", "--read-only",
           "--memory", "256m", "--pids-limit", "64", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges",
           "-v", f"{(Path(bundle_dir) / 'tool.py').resolve()}:/w/tool.py:ro",
           "-v", f"{HARNESS.resolve()}:/h/compile_harness.py:ro",
           "-w", "/w", IMAGE, "python", "-I", "-B", "/h/compile_harness.py", mode, "/w", *args]
    try:
        p = subprocess.run(["docker", *cmd], input=stdin, capture_output=True, text=True,
                           timeout=timeout, check=False)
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
    cases = (Path(bundle_dir) / "cases.json").read_text(encoding="utf-8")
    rc, out = runner(bundle_dir, "cases", stdin=cases, timeout=timeout)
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


# ── the one live run on the host (``janus self-improve show``) ───────────────

# No network, no file writes, no new processes. Janus runs the tool's declared
# commands and URLs itself first and hands the results in on stdin.
LIVE_PROFILE = ("(version 1)(allow default)(deny network*)(deny file-write*)"
                "(allow file-write* (literal \"/dev/null\") (literal \"/dev/dtracehelper\"))"
                "(deny process-fork)")
_LIVE_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8"}
_IO_CAP = 1_000_000


def prepare_io(commands: List[List[str]], urls: List[str]) -> Dict[str, Any]:
    """Run the declared read-only commands and fetch the declared URLs, outside the sandbox."""
    import urllib.request
    out: Dict[str, Any] = {"commands": {}, "urls": {}}
    for cmd in commands:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=10, env=_LIVE_ENV,
                               check=False)
            res = {"returncode": p.returncode, "stdout": p.stdout[:_IO_CAP], "stderr": p.stderr[-10_000:]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            res = {"returncode": 127, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}
        out["commands"][json.dumps(cmd)] = res
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 - allowlisted local URL
                out["urls"][url] = {"status": r.status, "body": r.read(_IO_CAP).decode("utf-8", "replace")}
        except Exception as exc:
            out["urls"][url] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


def live_run(bundle_dir: Path, home: Path, *, caps: Caps = GATEWAY_CAPS,
             timeout: int = 30) -> Tuple[str, str]:
    """Run ``assess(gather(home))`` once on this machine, sandboxed.

    Returns (status, text): ("ok", result JSON), ("refused", why), ("unavailable", why),
    ("failed", last error line) or ("timeout", "")."""
    import sys
    source = (Path(bundle_dir) / "tool.py").read_text(encoding="utf-8")
    found = capability_findings(source, caps)
    if found:
        return "refused", "; ".join(found[:5])
    sandbox = shutil.which("sandbox-exec")
    if not sandbox:
        return "unavailable", "the live run needs the macOS sandbox (sandbox-exec)"
    commands, urls = declared_io(source, caps)
    prepared = prepare_io(commands, urls)
    cmd = [sandbox, "-p", LIVE_PROFILE, sys.executable, "-I", "-B", str(HARNESS), "live",
           str(Path(bundle_dir).resolve()), str(home)]
    try:
        p = subprocess.run(cmd, input=json.dumps(prepared), capture_output=True, text=True,
                           timeout=timeout, env=_LIVE_ENV, check=False)
    except subprocess.TimeoutExpired:
        return "timeout", ""
    if p.returncode != 0:
        return "failed", (p.stderr.strip().splitlines() or ["no output"])[-1][:500]
    return "ok", p.stdout[:_OUTPUT_CAP]
