"""Regression tests for _wait_for_process subprocess cleanup on exception exit.

When the poll loop exits via KeyboardInterrupt or SystemExit (SIGTERM via
cli.py signal handler, SIGINT on the main thread in non-interactive -q mode,
or explicit sys.exit from some caller), the child subprocess must be killed
before the exception propagates — otherwise the local backend's use of
os.setsid leaves an orphan with PPID=1.

The live repro that motivated this: janus chat -q ... 'sleep 300', SIGTERM
to the python process, sleep 300 survived with PPID=1 for the full 300 s
because _wait_for_process never got to call _kill_process before python
died.  See commit message for full context.
"""
import os
import signal
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from tools.environments.local import LocalEnvironment


@pytest.fixture(autouse=True)
def _isolate_janus_home(tmp_path, monkeypatch):
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    (tmp_path / "logs").mkdir(exist_ok=True)


def _pgid_still_alive(pgid: int) -> bool:
    """Return True if any process in the given process group is still alive."""
    try:
        os.killpg(pgid, 0)  # signal 0 = existence check
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS answers EPERM for a group whose only member is a zombie.
        # The group still exists, as LocalEnvironment._kill_process also assumes.
        return True


def _process_group_snapshot(pgid: int) -> str:
    """Return a process-table snapshot for diagnostics."""
    return subprocess.run(
        ["ps", "-o", "pid,ppid,pgid,stat,cmd", "-g", str(pgid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


def _wait_for_pgid_exit(pgid: int, timeout: float = 30.0) -> bool:
    """Wait for a process group to disappear under loaded xdist hosts.

    The cleanup chain is: SIGTERM → 3s TimeoutStopSec → SIGKILL → reap.
    Under heavy xdist load (40 parallel workers, 6-shard CI), the full
    sequence can exceed 10s. Default timeout is generous to avoid CI
    flakes; in practice the wait returns in <1s on quiet hosts.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pgid_still_alive(pgid):
            return True
        time.sleep(0.1)
    return not _pgid_still_alive(pgid)


def test_kill_process_uses_cached_pgid_if_wrapper_already_exited(monkeypatch):
    """If the shell wrapper exits before cleanup, still kill its process group.

    Without the cached pgid fallback, ``os.getpgid(proc.pid)`` raises for the
    dead wrapper and cleanup falls back to ``proc.kill()``, which cannot reach
    orphaned grandchildren still running in the original process group.
    """
    env = object.__new__(LocalEnvironment)
    proc = SimpleNamespace(
        pid=12345,
        _janus_pgid=67890,
        poll=lambda: 0,
        kill=lambda: None,
    )
    killpg_calls = []

    def fake_getpgid(_pid):
        raise ProcessLookupError

    def fake_killpg(pgid, sig):
        killpg_calls.append((pgid, sig))
        if sig == 0:
            raise ProcessLookupError

    monkeypatch.setattr(os, "getpgid", fake_getpgid)
    monkeypatch.setattr(os, "killpg", fake_killpg)

    env._kill_process(proc)

    assert killpg_calls == [(67890, signal.SIGTERM), (67890, 0)]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups only")
def test_kill_process_reaps_wrapper_when_popen_waitpid_lock_is_stuck():
    """Cleanup must reap the killed wrapper even when ``Popen.poll()`` cannot.

    ``Popen.poll()`` takes an internal lock before it calls ``waitpid``. A
    KeyboardInterrupt delivered right after that lock is taken, before
    ``poll()`` enters its ``try``, leaves the lock held for good. From then on
    ``poll()`` and ``wait()`` return without calling ``waitpid``. The killed
    wrapper then stays a zombie, and a zombie still makes ``killpg(pgid, 0)``
    report its process group alive. Seen as a CI flake in
    ``test_wait_for_process_kills_subprocess_on_keyboardinterrupt``.
    """
    proc = subprocess.Popen(["bash", "-c", "sleep 30; true"], start_new_session=True)
    pgid = os.getpgid(proc.pid)
    lock = getattr(proc, "_waitpid_lock", None)
    try:
        if lock is None:
            pytest.skip("this Python's Popen has no _waitpid_lock")
        # Stand in for the interrupt that left the lock held.
        assert lock.acquire(blocking=False)

        env = object.__new__(LocalEnvironment)
        env._kill_process(proc)

        assert not _pgid_still_alive(pgid), (
            f"process group {pgid} still exists after _kill_process\n"
            f"{_process_group_snapshot(pgid)}"
        )
    finally:
        if lock is not None and lock.locked():
            lock.release()
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=5)


# Its own waits add up to 50 s (find the subprocess 5 s, worker join 15 s,
# group exit 30 s). Above the global --timeout=30 so that a regression fails
# on the assertion below, with its process snapshot, not on pytest-timeout.
@pytest.mark.timeout(60)
def test_wait_for_process_kills_subprocess_on_keyboardinterrupt():
    """When KeyboardInterrupt arrives mid-poll, the subprocess group must be
    killed before the exception is re-raised."""
    env = LocalEnvironment(cwd="/tmp")
    try:
        result_holder = {}
        proc_holder = {}
        started = threading.Event()
        raise_at = [None]  # set by the main thread to tell worker when

        # Drive execute() on a separate thread so we can SIGNAL-interrupt it
        # via a thread-targeted exception without killing our test process.
        def worker():
            # Spawn a subprocess that will definitely be alive long enough
            # to observe the cleanup, via env.execute(...) — the normal path
            # that goes through _wait_for_process.
            try:
                result_holder["result"] = env.execute("sleep 30", timeout=60)
            except BaseException as e:  # noqa: BLE001 — we want to observe it
                result_holder["exception"] = type(e).__name__

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        # Wait until the subprocess actually exists.  LocalEnvironment.execute
        # does init_session() (one spawn) before the real command, so we need
        # to wait until a sleep 30 is visible.  Use pgrep-style lookup via
        # /proc to find the bash process running our sleep.
        deadline = time.monotonic() + 5.0
        target_pid = None
        while time.monotonic() < deadline:
            # Walk our children and grand-children to find one running 'sleep 30'
            try:
                import psutil  # optional — fall back if absent
                for p in psutil.Process(os.getpid()).children(recursive=True):
                    try:
                        if "sleep 30" in " ".join(p.cmdline()):
                            target_pid = p.pid
                            break
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
            except ImportError:
                # Fall back to ps
                ps = subprocess.run(
                    ["ps", "-eo", "pid,ppid,pgid,cmd"], capture_output=True, text=True,
                )
                for line in ps.stdout.splitlines():
                    if "sleep 30" in line and "grep" not in line:
                        parts = line.split()
                        if parts and parts[0].isdigit():
                            target_pid = int(parts[0])
                            break
            if target_pid:
                break
            time.sleep(0.1)

        assert target_pid is not None, (
            "test setup: couldn't find 'sleep 30' subprocess after 5 s"
        )
        pgid = os.getpgid(target_pid)
        assert _pgid_still_alive(pgid), "sanity: subprocess should be alive"

        # Now inject a KeyboardInterrupt into the worker thread the same
        # way CPython's signal machinery would.  We use ctypes.PyThreadState_SetAsyncExc
        # which is how signal delivery to non-main threads is simulated.
        import ctypes
        # py-thread-state exception targets need the ident, not the Thread
        tid = t.ident
        assert tid is not None
        # Fire KeyboardInterrupt into the worker thread
        ret = ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(tid), ctypes.py_object(KeyboardInterrupt),
        )
        assert ret == 1, f"SetAsyncExc returned {ret}, expected 1"

        # Give the worker a moment to: hit the exception at the next poll,
        # run the except-block cleanup (_kill_process), and exit.  Under
        # xdist load the SIGTERM → 3s wait → SIGKILL chain can take longer
        # than 5s before the worker's join() returns; bumped to 15s.
        t.join(timeout=15.0)
        assert not t.is_alive(), "worker didn't exit within 15 s of the interrupt"

        # The critical assertion: the subprocess GROUP must be dead.  Not
        # just the bash wrapper — the 'sleep 30' child too. Under xdist load,
        # process-group disappearance can lag briefly after the worker exits,
        # especially if the process is already dying or waiting to be reaped.
        assert _wait_for_pgid_exit(pgid), (
            f"subprocess group {pgid} is STILL ALIVE after worker received "
            f"KeyboardInterrupt — orphan bug regressed.  This is the "
            f"sleep-300-survives-SIGTERM scenario from Physikal's Apr 2026 "
            f"report.  See tools/environments/base.py _wait_for_process "
            f"except-block.\n{_process_group_snapshot(pgid)}"
        )
        # And the worker should have observed the KeyboardInterrupt (i.e.
        # it re-raised cleanly, not silently swallowed).
        assert result_holder.get("exception") == "KeyboardInterrupt", (
            f"worker result: {result_holder!r} — expected KeyboardInterrupt "
            f"propagation after cleanup"
        )
    finally:
        try:
            env.cleanup()
        except Exception:
            pass


def _kill_group_quietly(pgid):
    """Stop a group a failing test left behind, so a red run leaks nothing."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


@pytest.mark.parametrize("debug_interrupt", [False, True], ids=["plain", "debug-tracing"])
def test_wait_for_process_kills_subprocess_when_interrupted_before_polling(
    monkeypatch, debug_interrupt
):
    """An interrupt during _wait_for_process's setup must still kill the group.

    Before its poll loop, _wait_for_process starts a drain thread.  Starting
    a thread hands the GIL to another thread, which is where an asynchronous
    KeyboardInterrupt is most likely to land; raising it from Thread.start
    reproduces that window deterministically.  With JANUS_DEBUG_INTERRUPT
    tracing on, the handler must not read setup state that was never bound.
    """
    import tools.environments.base as base_env

    monkeypatch.setattr(base_env, "_DEBUG_INTERRUPT", debug_interrupt)
    env = LocalEnvironment(cwd="/tmp")
    pgid = None
    try:
        proc = env._run_bash("sleep 30")
        pgid = os.getpgid(proc.pid)

        class _InterruptedOnStart(threading.Thread):
            def start(self):
                raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(threading, "Thread", _InterruptedOnStart)
            with pytest.raises(KeyboardInterrupt):
                env._wait_for_process(proc, timeout=60)

        assert _wait_for_pgid_exit(pgid, timeout=10.0), (
            f"subprocess group {pgid} outlived an interrupt that arrived "
            f"before the poll loop started\n{_process_group_snapshot(pgid)}"
        )
    finally:
        if pgid is not None:
            _kill_group_quietly(pgid)
        try:
            env.cleanup()
        except Exception:
            pass


def test_run_bash_kills_subprocess_when_interrupted_while_piping_stdin(monkeypatch):
    """An interrupt after the spawn but before _run_bash returns must kill the group.

    The caller never receives the Popen in that window, so _run_bash is the
    only place that can still reach the new process group.
    """
    import tools.environments.local as local_env

    env = LocalEnvironment(cwd="/tmp")
    spawned = {}

    def _interrupted_pipe_stdin(proc, data):
        spawned["pgid"] = os.getpgid(proc.pid)
        raise KeyboardInterrupt

    try:
        with monkeypatch.context() as patch:
            patch.setattr(local_env, "_pipe_stdin", _interrupted_pipe_stdin)
            with pytest.raises(KeyboardInterrupt):
                env._run_bash("sleep 30", stdin_data="unused")

        pgid = spawned["pgid"]
        assert _wait_for_pgid_exit(pgid, timeout=10.0), (
            f"subprocess group {pgid} outlived an interrupt that arrived "
            f"while _run_bash was piping stdin\n{_process_group_snapshot(pgid)}"
        )
    finally:
        if "pgid" in spawned:
            _kill_group_quietly(spawned["pgid"])
        try:
            env.cleanup()
        except Exception:
            pass
