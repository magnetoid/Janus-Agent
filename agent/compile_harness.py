"""Runs a compiled tool. Janus owns this file; the tool's writer never sees or edits it.

Stand-alone and stdlib-only. Usage (input JSON always arrives on stdin, read in
full before the tool is imported, so the tool can neither read it nor see it):

    python -I -B compile_harness.py cases <tool_dir>        stdin: [cases]
    python -I -B compile_harness.py live  <tool_dir> <home> stdin: {"commands", "urls"}

Before the tool loads, ``subprocess`` and ``urllib.request`` are replaced by
stand-ins that answer only from what Janus prepared (``live``: the outputs of
the exact commands and URLs the tool declares, run by Janus outside the
sandbox; ``cases``: nothing). The real modules are never reachable by the tool.
Output goes through references bound before the import, the tool's own prints
are discarded, and a verdict counts only if it is a plain ``str``.

``cases`` checks, for every ``{"evidence": {...}, "expected": "<verdict>"}``:
the tool returns the expected verdict; the expected verdict is one of the
tool's ``VERDICTS`` and there are at least two (pinned); emptying at least one
top-level evidence field changes the verdict or makes the tool fail. The suite
also needs at least two distinct expected verdicts.
"""
import contextlib
import importlib.util
import io
import sys
import types
from json import dumps as _dumps
from json import loads as _loads
from pathlib import Path

_write = sys.stdout.write
_OUT_CAP = 200_000


class _Sink(io.TextIOBase):
    """Where the tool's own prints go: nowhere, at no memory cost."""

    def write(self, s):
        return len(s)


class _Done:
    def __init__(self, args, out):
        self.args, self.returncode, self.stdout, self.stderr = args, out["returncode"], out["stdout"], out["stderr"]


class _CalledProcessError(Exception):
    pass


class _TimeoutExpired(Exception):
    pass


class _Response:
    def __init__(self, out):
        self.status, self._body = out["status"], out["body"]

    def read(self):
        return self._body.encode("utf-8")

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _install_stubs(prepared):
    commands = prepared.get("commands", {})
    urls = prepared.get("urls", {})

    def run(args, **kwargs):
        out = commands.get(_dumps(list(args)))
        if out is None:
            raise PermissionError(f"command not prepared by Janus: {args!r}")
        if kwargs.get("check") and out["returncode"]:
            raise _CalledProcessError(out["returncode"])
        done = _Done(args, out)
        if not (kwargs.get("text") or kwargs.get("encoding") or kwargs.get("universal_newlines")):
            done.stdout, done.stderr = done.stdout.encode(), done.stderr.encode()
        return done

    def check_output(args, **kwargs):
        return run(args, check=True, **kwargs).stdout

    def urlopen(url, timeout=None):
        out = urls.get(url)
        if out is None:
            raise PermissionError(f"URL not prepared by Janus: {url}")
        if out.get("error"):
            raise OSError(out["error"])
        return _Response(out)

    sub = types.ModuleType("subprocess")
    for name, value in {"run": run, "check_output": check_output, "PIPE": -1, "DEVNULL": -3,
                        "CalledProcessError": _CalledProcessError,
                        "TimeoutExpired": _TimeoutExpired}.items():
        setattr(sub, name, value)
    req = types.ModuleType("urllib.request")
    setattr(req, "urlopen", urlopen)
    pkg = types.ModuleType("urllib")
    setattr(pkg, "request", req)
    sys.modules.update({"subprocess": sub, "urllib": pkg, "urllib.request": req})


def _load_tool(tool_dir):
    spec = importlib.util.spec_from_file_location("compiled_tool", Path(tool_dir) / "tool.py")
    if spec is None or spec.loader is None:
        raise SystemExit("tool.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules["compiled_tool"] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def _verdict(tool, evidence):
    try:
        convert = getattr(tool, "evidence_from_dict", None)
        ev = convert(evidence) if convert else evidence
        result = tool.assess(ev)
        v = result["verdict"] if type(result) is dict else None
        return v if type(v) is str else "error: verdict is not a plain string"
    except Exception as exc:  # a crash is an answer too: it is not the expected verdict
        return f"error: {type(exc).__name__}: {exc}"


def _emptied(value):
    if isinstance(value, list):
        return []
    if isinstance(value, dict):
        return {}
    return None


def _sensitive(tool, evidence, got):
    if type(evidence) is not dict:
        return False
    for key in list(evidence):
        changed = dict(evidence)
        changed[key] = _emptied(evidence[key])
        if _verdict(tool, changed) != got:
            return True
    return False


def check_cases(tool, cases):
    verdicts = getattr(tool, "VERDICTS", ())
    verdicts = tuple(v for v in verdicts if type(v) is str) if type(verdicts) in (tuple, list) else ()
    report: dict = {"cases": [], "pinned": [], "sensitive": [], "ok": False}
    for i, case in enumerate(cases):
        expected = str(case.get("expected", ""))
        evidence = case.get("evidence")
        got = _verdict(tool, evidence)
        report["cases"].append({"i": i, "expected": expected, "got": got, "ok": got == expected})
        report["pinned"].append({"i": i, "ok": expected in verdicts and len(verdicts) >= 2})
        report["sensitive"].append({"i": i, "ok": _sensitive(tool, evidence, got)})
    distinct = {c["expected"] for c in report["cases"]}
    report["ok"] = bool(cases) and len(distinct) >= 2 and all(
        r["ok"] for part in ("cases", "pinned", "sensitive") for r in report[part])
    return report


def main(argv):
    if len(argv) < 3 or argv[1] not in ("cases", "live") or (argv[1] == "live" and len(argv) < 4):
        raise SystemExit("usage: compile_harness.py cases <tool_dir> | live <tool_dir> <home>")
    mode, tool_dir = argv[1], argv[2]
    data = _loads(sys.stdin.read() or ("[]" if mode == "cases" else "{}"))
    if mode == "cases" and type(data) is not list:
        raise SystemExit("cases must be a list")
    _install_stubs(data if mode == "live" else {})
    with contextlib.redirect_stdout(_Sink()):
        tool = _load_tool(tool_dir)
        result = check_cases(tool, data) if mode == "cases" else tool.assess(tool.gather(Path(argv[3])))
    _write(_dumps(result, indent=2, default=str, ensure_ascii=False)[:_OUT_CAP] + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
