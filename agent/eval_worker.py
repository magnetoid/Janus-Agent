"""Run one eval spec in a process of its own (plan step 0.3).

The child process gets a throwaway ``JANUS_HOME``, and the task's workspace as
its working directory, ``TERMINAL_CWD`` and ``JANUS_WRITE_SAFE_ROOT``, the way
cron runs a job in its own process (``cron/profile_job.py``). The task can't
change the real home, and the parent's working directory and environment never
change: a chdir or an ``os.environ`` change in the parent would reach every
other thread there.

``prepare_home`` makes the throwaway home: the base home's ``config.yaml``
with any overrides, and nothing else. Secrets (``.env``, ``auth.json``) are
not copied. The child inherits the parent's environment, which holds the API
keys the parent loaded. A run that uses Codex is also lent the user's Codex
access token, on the child's stdin: it is in no file, environment or command
line, and the refresh token stays behind. Other providers that sign in through
``auth.json`` (OAuth) are not available to an isolated run.

``run_spec_isolated`` copies the spec's fixture into the workspace, starts the
child, and stops waiting once the child has written its result or the timeout
has passed. Either way it then kills the child's process group, so nothing the
task started outlives the run or changes the workspace while it is graded.
Only then are the grader's files copied in, so they are not in the workspace
while the agent works.

This keeps runs apart from each other and from the real home; it is not a
sandbox. With the local terminal backend the agent runs as the user and can
read anything the user can, the grader's source included, or tamper with the
harness's files. Separating doing from grading against a task that tries to
cheat needs a sandboxed backend.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.evals import EvalSpec, _kill_process_tree

logger = logging.getLogger(__name__)

# A task still running after this long is stopped, and its run is an error.
DEFAULT_TIMEOUT_S = 1800.0

# How often the parent checks whether the child has written its result.
_RESULT_POLL_S = 0.1

# How much of a failed child's output goes into the error.
_OUTPUT_TAIL_CHARS = 2000

# Seconds the child may spend shutting down once its result is written. A
# stuck non-daemon thread would otherwise keep it alive.
EXIT_GRACE_SECONDS = 10.0

# Seconds a timed-out child gets to release its sandboxes and background
# processes after it is asked to stop, before it is killed.
STOP_GRACE_SECONDS = 15.0

# Every process of a run carries this variable, set to the run's id: the
# terminal tool starts commands in sessions of their own, out of the worker's
# process group, and this is how they are found once the run is over.
_RUN_ID_VAR = "JANUS_EVAL_RUN_ID"


# ---------------------------------------------------------------------------
# The throwaway home
# ---------------------------------------------------------------------------

def _set_dotted(config: Dict[str, Any], dotted: str, value: Any) -> None:
    parts = str(dotted).split(".")
    if not all(parts):
        raise ValueError(f"bad config key {dotted!r}")
    node = config
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = node[part] = {}
        if not isinstance(child, dict):
            raise ValueError(f"can't set {dotted!r}: {part!r} is a setting, not a section")
        node = child
    node[parts[-1]] = value


def prepare_home(base_home: Path, *, overrides: Optional[Dict[str, Any]] = None) -> Path:
    """Make a throwaway JANUS_HOME from ``base_home``'s config; the caller removes it.

    ``overrides`` maps dotted keys (``"agent.max_turns"``) to values set on top
    of the base config. It holds that ``config.yaml``, an empty ``.env``, and a
    copy of the base home's skills, so the agent is measured with what it has
    learned (links are left out: nothing outside the home comes in). No
    secrets, memories or sessions, and no external memory provider unless an
    override names one: a provider such as mem0 keys memories by account, not
    by home, so a run would read and write the user's real memories.
    """
    import yaml

    config: Dict[str, Any] = {}
    base_config = Path(base_home) / "config.yaml"
    if base_config.is_file():
        loaded = yaml.safe_load(base_config.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            config = loaded
    memory = config.get("memory")
    if isinstance(memory, dict) and memory.get("provider"):
        memory["provider"] = ""
    for dotted, value in (overrides or {}).items():
        _set_dotted(config, dotted, value)

    home = Path(tempfile.mkdtemp(prefix="janus-eval-home-"))
    try:
        # An empty .env, so the child's dotenv loading treats the home's
        # (nothing) as the user's file and a repo .env only fills gaps,
        # instead of overriding the keys the child inherited.
        (home / ".env").write_text("", encoding="utf-8")
        if config:
            (home / "config.yaml").write_text(
                yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8"
            )
        skills = Path(base_home) / "skills"
        if skills.is_dir() and not skills.is_symlink():
            _copy_plain_tree(skills, home / "skills")
    except BaseException:
        shutil.rmtree(home, ignore_errors=True)
        raise
    return home


def _copy_plain_tree(src: Path, dest: Path) -> None:
    """Copy the regular files and folders under ``src`` to ``dest``; links are skipped."""
    for dirpath, dirnames, filenames in os.walk(src):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
        target = dest / here.relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for name in filenames:
            path = here / name
            if not path.is_symlink() and path.is_file():
                shutil.copy2(path, target / name)


# ---------------------------------------------------------------------------
# The workspace
# ---------------------------------------------------------------------------

def _remove(path: Path) -> None:
    """Remove a link, file or directory; a link is removed, never followed."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    elif os.path.lexists(path):
        path.unlink()


def _plain_dir(root: Path, rel: Path) -> Path:
    """``root / rel`` as a real directory, removing any link or file in the way."""
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink() or (os.path.lexists(current) and not current.is_dir()):
            _remove(current)
        if not current.exists():
            current.mkdir()
    return current


def _copy_into(src: Path, root: Path) -> None:
    """Copy the files under ``src`` into the directory ``root``, replacing what is there.

    Each destination becomes a plain file in plain directories first. A link
    the task left where a grader file goes is removed, never written through,
    so the copy can't reach outside the workspace.
    """
    if not src.is_dir():
        raise RuntimeError(f"{src} is not a directory")
    for dirpath, _dirnames, filenames in os.walk(src):
        dest_dir = _plain_dir(root, Path(dirpath).relative_to(src))
        for name in filenames:
            dest = dest_dir / name
            if os.path.lexists(dest):
                _remove(dest)
            shutil.copy2(Path(dirpath) / name, dest)


# ---------------------------------------------------------------------------
# The parent side
# ---------------------------------------------------------------------------

def _child_argv() -> List[str]:
    """The command that starts the worker (``run``), as cron starts a job process.

    ``-P`` keeps the working directory, which is the task's workspace, off the
    child's ``sys.path``, where a file such as ``json.py`` would shadow the
    module the worker imports. The bootstrap puts the directory this package
    was loaded from first, so the child runs the same code as the parent.
    """
    package_root = str(Path(__file__).resolve().parent.parent)
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from agent.eval_worker import run; run()"
    )
    return [sys.executable, "-P", "-c", bootstrap, package_root]


def _kill_run_processes(run_id: str) -> None:
    """Kill every process that carries this run's id, wherever it is now."""
    import psutil

    me = os.getpid()
    for proc in psutil.process_iter():
        try:
            if proc.pid != me and proc.environ().get(_RUN_ID_VAR) == run_id:
                proc.kill()
        except (psutil.Error, OSError):
            continue  # gone, or not ours to read


def _ask_to_stop(proc: subprocess.Popen) -> None:
    """Ask a timed-out child to stop, so it can release what it holds."""
    if os.name == "nt" or proc.poll() is not None:
        return  # Windows: terminate() is already a kill
    try:
        proc.terminate()
        proc.wait(timeout=STOP_GRACE_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _creationflags() -> int:
    if sys.platform == "win32":
        from janus_cli._subprocess_compat import windows_hide_flags

        return windows_hide_flags()
    return 0


def _is_codex(provider: Any) -> bool:
    return str(provider or "").strip().lower() in ("openai-codex", "codex")


def _uses_codex(config: Any) -> bool:
    """Whether any ``provider`` setting in ``config`` is Codex."""
    if isinstance(config, dict):
        return _is_codex(config.get("provider")) or any(_uses_codex(v) for v in config.values())
    return isinstance(config, list) and any(_uses_codex(v) for v in config)


def codex_token_for(home: Path, what: str, provider: Any = None) -> str:
    """The user's Codex access token when a run in ``home`` uses Codex anywhere, else ""."""
    if not _is_codex(provider):
        import yaml

        try:
            config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return ""
        if not _uses_codex(config):
            return ""
    from janus_cli import auth, runtime_provider

    try:
        # As a normal session gets it, refreshed only when a session would:
        # refreshing early spends the refresh token other sessions hold.
        token = str(runtime_provider.resolve_runtime_provider(requested="openai-codex").get("api_key") or "")
    except Exception as exc:
        logger.warning("%s runs without your Codex sign-in: %s", what, exc)
        return ""
    if auth._codex_access_token_is_expiring(token, 0):
        logger.warning("%s runs without your Codex sign-in: it has expired", what)
        return ""
    return token


def run_spec_isolated(
    spec: EvalSpec,
    *,
    home: Path,
    workspace: Path,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    child_argv: Optional[List[str]] = None,
    env: Optional[Dict[str, Optional[str]]] = None,
) -> Dict[str, Any]:
    """Run ``spec`` in a child process; returns its run dict plus ``workspace`` and ``home``.

    The caller owns ``home`` and ``workspace`` (an empty directory) and removes
    them. Raises ``RuntimeError`` when the run times out, when the child ends
    without a result, or when the agent could not run. ``env`` is set on top of
    the child's environment (None removes a variable).
    """
    # Absolute, because the child starts in the workspace: a relative path
    # handed to it would name a directory inside the workspace.
    home = Path(os.path.abspath(home))
    workspace = Path(os.path.abspath(workspace))
    root = workspace.resolve()
    if spec.fixture:
        _copy_into(Path(spec.fixture), root)

    run_id = uuid.uuid4().hex
    changes = env or {}
    env = dict(os.environ)
    env.update({
        _RUN_ID_VAR: run_id,
        "JANUS_HOME": str(home),
        "TERMINAL_CWD": str(workspace),
        "JANUS_WRITE_SAFE_ROOT": str(workspace),
    })
    for key, value in changes.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    argv = list(child_argv) if child_argv is not None else _child_argv()
    message: Dict[str, Any] = {"spec": dataclasses.asdict(spec)}
    codex_token = codex_token_for(home, f"eval {spec.name!r}", spec.provider)
    if codex_token:
        message["codex_token"] = codex_token
    payload = json.dumps(message, default=str).encode("utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="janus-eval-run-"))
    result_path = tmp / "result.json"
    output_path = tmp / "output.log"
    timed_out = False
    try:
        # The output goes to a file: a pipe nobody reads once the result is
        # in would block a child that keeps logging.
        with open(output_path, "wb") as output:
            proc = subprocess.Popen(
                [*argv, str(result_path)],
                cwd=str(workspace),
                env=env,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
                # Its own process group, so one kill reaches all it started.
                start_new_session=True,
                creationflags=_creationflags(),
            )
        try:
            stdin = proc.stdin
            if stdin is not None:
                try:
                    with stdin:
                        stdin.write(payload)
                except OSError:
                    pass  # the child already exited; reported below, from its output
            deadline = time.monotonic() + timeout_s
            while not result_path.exists():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    proc.wait(timeout=min(_RESULT_POLL_S, remaining))
                except subprocess.TimeoutExpired:
                    continue
                break  # the child exited
        finally:
            if timed_out:
                _ask_to_stop(proc)
            # Whatever the task left running goes too, before the workspace
            # is graded.
            _kill_process_tree(proc)
            _kill_run_processes(run_id)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("eval worker for %r still running after kill", spec.name)
        if timed_out:
            raise RuntimeError(f"timed out after {timeout_s:g}s")
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        output_tail = output_path.read_text(encoding="utf-8", errors="replace").strip()
        output_tail = output_tail[-_OUTPUT_TAIL_CHARS:]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not isinstance(result, dict):
        detail = f":\n{output_tail}" if output_tail else ""
        raise RuntimeError(
            f"eval worker exited with code {proc.returncode} "
            f"without a result{detail}"
        )
    if "exception" in result:
        raise RuntimeError(str(result["exception"]))

    if spec.grader:
        # The task may have removed or replaced its workspace; never copy the
        # grader to wherever a link the task made now points.
        if workspace.is_symlink() or workspace.resolve() != root or not root.is_dir():
            raise RuntimeError("the task removed or replaced its workspace")
        _copy_into(Path(spec.grader), root)
    result["workspace"] = str(workspace)
    result["home"] = str(home)
    return result


# ---------------------------------------------------------------------------
# The child side
# ---------------------------------------------------------------------------

def _spec_from_payload(raw: Dict[str, Any]) -> EvalSpec:
    names = {f.name for f in dataclasses.fields(EvalSpec)}
    return EvalSpec(**{key: value for key, value in raw.items() if key in names})


def _write_result(path: Path, result: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(result, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _release_task_resources() -> None:
    """Stop the run's background processes and tear down its sandboxes.

    The parent kills this process once the result is in, which skips atexit
    handlers, so a persistent docker or cloud sandbox would be left running.
    """
    try:
        from tools.process_registry import process_registry

        process_registry.kill_all()
    except Exception as exc:
        logger.warning("eval worker: could not stop background processes: %s", exc)
    try:
        from tools.terminal_tool import cleanup_all_environments

        cleanup_all_environments()
    except Exception as exc:
        logger.warning("eval worker: could not tear down sandboxes: %s", exc)


def child_main(argv: Optional[List[str]] = None) -> int:
    """The worker: run the spec given as JSON on stdin, write the result file.

    The spec runs as ``janus evals run`` runs it in-process
    (``agent.evals._default_agent_runner``), followups included. The result
    file holds the run dict, or ``{"exception": ...}`` when the run raised.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: agent.eval_worker RESULT_PATH < payload.json", file=sys.stderr)
        return 2
    result_path = Path(args[0])
    from agent import evals

    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if payload.get("codex_token"):
            from janus_cli.auth import lend_codex_token

            lend_codex_token(payload.pop("codex_token"))
        # A fresh process: without this the agent gets only a few of its tools.
        from tools.registry import discover_builtin_tools

        discover_builtin_tools()
        run_result = evals._default_agent_runner(_spec_from_payload(payload["spec"]))
        result = run_result if isinstance(run_result, dict) else {}
    except Exception as exc:
        result = {"exception": f"{type(exc).__name__}: {exc}"}
    _release_task_resources()
    _write_result(result_path, result)
    return 0


def run() -> None:
    """Process entry point: run the worker, then make sure the process ends."""
    if os.name != "nt":
        # A timed-out run is asked to stop with SIGTERM; exiting through
        # SystemExit runs the atexit handlers that tear down sandboxes.
        signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(128 + signum))
    code = child_main()
    timer = threading.Timer(EXIT_GRACE_SECONDS, os._exit, args=(code,))
    timer.daemon = True
    timer.start()
    sys.exit(code)
