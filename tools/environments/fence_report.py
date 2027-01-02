"""What ``terminal.sandbox`` in ``mode: report`` would have blocked.

In that mode the macOS profile allows everything and the kernel writes a line to
the system log for each action ``enforce`` would deny, with the run's tag. The
first command of a run starts a follower: a small process of its own that reads
those lines as they come. Reading the log afterwards is no option: an hour of it
can take longer than a minute.

Files in ``<janus root>/cron/sandbox_report``, all named after the tag, since a
run's commands can run under another profile than the one it belongs to: ``.json``
the run and its findings, ``.gap`` why they may be incomplete, and while a
follower works ``.lock``, ``.ready`` and ``.end``.

This file is also the follower's program, so it imports only the standard library.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

TAG = re.compile(r"janus-run-[0-9a-f]{16}")
NO_RUN = f"janus-run-{0:016x}"
KEEP_DAYS = 30
# Different paths kept for one run. Counting goes on beyond it.
_MOST_TARGETS = 2000
_READY_S = 10.0
_LOG = "/usr/bin/log"
_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_LINE = re.compile(r"(?:(\d+) duplicate reports? for )?Sandbox: .*?\(\d+\) allow (\S+)(?: (.*))?", re.DOTALL)
_KINDS = (("file-write", "write"), ("file-read", "read"), ("appleevent-send", "app"),
          ("process-exec", "program"), ("network-outbound", "socket"))

_followers: dict[str, subprocess.Popen] = {}
_finished: set[str] = set()
# Background work that outlives its run: how much there is, and the runs that wait for it.
_held: dict[str, int] = {}
_ending: set[str] = set()
_lock = threading.Lock()


def is_janus_temp(path: str) -> bool:
    """A file Janus keeps in a temp folder; no setting opens those."""
    from tools.environments.fence_macos import _JANUS_TEMP_FILES

    return re.search(_JANUS_TEMP_FILES, path) is not None


def new_tag() -> str:
    return f"janus-run-{secrets.token_hex(8)}"


def folder() -> Path:
    from janus_constants import get_default_janus_root

    return get_default_janus_root() / "cron" / "sandbox_report"


def _write(path: Path, data: dict) -> None:
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(part, path)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _home(path: Any = None) -> str:
    from janus_constants import get_janus_home

    return os.path.realpath(path or get_janus_home())


def begin(tag: str, label: str, home: Optional[str] = None) -> None:
    """Say whose run *tag* is, and of which profile (this one). The first caller decides."""
    place = folder()
    place.mkdir(parents=True, exist_ok=True)
    path = place / f"{tag}.json"
    if path.exists():
        return
    oldest = time.time() - KEEP_DAYS * 86400
    for old in place.iterdir():
        try:
            if old.stat().st_mtime < oldest:
                old.unlink()
        except OSError:
            pass
    _write(path, {"tag": tag, "label": label, "home": _home(home), "started": int(time.time()), "state": "idle", "findings": {}})


def _add_gap(place: Path, tag: str, reason: str) -> None:
    path = place / f"{tag}.gap"
    line = " ".join(reason.split())[:300] + "\n"
    if not path.exists() or line not in path.read_text(encoding="utf-8"):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)


def gap(tag: str, reason: str) -> None:
    """Something of this run was not recorded."""
    begin(tag, "chat")
    _add_gap(folder(), tag, reason)


def _alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)  # windows-footgun: ok — runs are recorded only on macOS
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _take_lock(path: Path) -> bool:
    """Whether this process starts the follower. One left by a dead follower is taken over."""
    for _ in range(2):
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            return True
        except FileExistsError:
            pid = _read(path.with_suffix(".json")).get("follower")
            try:
                fresh = time.time() - path.stat().st_mtime < _READY_S
            except OSError:
                continue  # just removed
            if fresh or _alive(pid):
                return False
            _add_gap(path.parent, path.stem, "the recording stopped for a while during the run")
            for left in (path, path.with_suffix(".ready"), path.with_suffix(".end")):
                left.unlink(missing_ok=True)
    return False


def follow(tag: str) -> None:
    """Make sure the records of *tag* are being read, before a command runs."""
    with _lock:
        if tag in _finished or (folder() / f"{tag}.gap").exists():
            return  # over, or already known to be incomplete: do not wait again
        running = _followers.get(tag)
        if running is not None and running.poll() is None:
            pass
        else:
            begin(tag, "chat")
            place = folder()
            if _take_lock(place / f"{tag}.lock"):
                # No settings or keys: it needs none.
                _followers[tag] = subprocess.Popen(
                    [sys.executable, "-I", os.path.abspath(__file__), tag, str(place), str(os.getpid())],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={"PATH": "/usr/bin:/bin"}, cwd="/", start_new_session=True)
    ready = folder() / f"{tag}.ready"
    until = time.monotonic() + _READY_S + 2
    while not ready.exists():
        if not ready.with_suffix(".lock").exists():
            return  # the follower gave up and has said why
        if time.monotonic() > until:
            _add_gap(folder(), tag, "the records started late, so the first commands may be missing")
            return
        time.sleep(0.05)


def hold(tag: str) -> Callable[[], None]:
    """Keep recording after ``finish`` until the returned function is called."""
    with _lock:
        _held[tag] = _held.get(tag, 0) + 1
    held = [tag]

    def release() -> None:
        with _lock:
            if not held:
                return
            held.clear()
            _held[tag] -= 1
            over = _held[tag] == 0 and tag in _ending
            if not _held[tag]:
                del _held[tag]
        if over:
            finish(tag)

    return release


def finish(tag: str) -> None:
    """The run is over. The follower reads what is left and stops; nobody waits for it."""
    with _lock:
        if tag in _held:
            _ending.add(tag)
            return
        _ending.discard(tag)
        _finished.add(tag)
        _followers.pop(tag, None)
    place = folder()
    if (place / f"{tag}.lock").exists():
        (place / f"{tag}.end").touch()


def runs() -> list[dict]:
    """The runs of this profile that ran commands, oldest first, each with its ``gaps``."""
    found = []
    home = _home()
    place = folder()
    for path in place.glob("janus-run-*.json") if place.is_dir() else ():
        run = _read(path)
        try:
            gaps = path.with_suffix(".gap").read_text(encoding="utf-8").splitlines()
        except OSError:
            gaps = []
        if run.get("home") != home or (run.get("state") == "idle" and not gaps):
            continue
        if run.get("state") == "open" and not _alive(run.get("follower")):
            gaps.append("the recording stopped before the run ended")
        found.append({**run, "gaps": gaps})
    return sorted(found, key=lambda run: run.get("started", 0))


def parse(message: str, tag: str) -> Optional[tuple[str, str, int]]:
    """Kind, target and count of one record, or ``None`` when it is not one of *tag*."""
    text, _, end = message.rpartition("\n")
    match = _LINE.fullmatch(text) if end == tag else None
    if match is None:
        return None
    count, operation, target = match.groups()
    kind = next((kind for start, kind in _KINDS if operation.startswith(start)), "other")
    if kind == "other":
        target = f"{operation} {target or ''}".strip()
    return kind, target or operation, int(count or 1)


class _Follower:
    def __init__(self, tag: str, place: Path, owner: int):
        self.tag, self.place, self.owner = tag, place, owner
        self.path = place / f"{tag}.json"
        self.run: dict[str, Any] = {**_read(self.path), "state": "open", "follower": os.getpid()}
        self.findings: dict[str, dict[str, int]] = self.run.setdefault("findings", {})
        self.lock = threading.Lock()
        self.changed = False
        self.checks: set[str] = set()

    def read(self, stream) -> None:
        for line in stream:
            try:
                message = json.loads(line).get("eventMessage", "")
            except ValueError:
                continue  # the line that says what is filtered
            check = message.rpartition("\n")[2]
            if check.startswith(f"{self.tag}-check-"):
                self.checks.add(check)
                continue
            record = parse(message, self.tag)
            if record is None:
                continue
            kind, target, count = record
            with self.lock:
                targets = self.findings.setdefault(kind, {})
                if target not in targets and sum(map(len, self.findings.values())) >= _MOST_TARGETS:
                    target = "(more)"
                targets[target] = targets.get(target, 0) + count
                self.changed = True

    def seen(self, name: str) -> bool:
        """Cause a record and wait for it: everything before it has then arrived."""
        check = f"{self.tag}-check-{name}"
        profile = ('(version 1)(allow default)(allow (with report) '
                   f'(with message "{check}") file-write-data (literal "/dev/null"))')
        until = time.monotonic() + _READY_S
        while check not in self.checks:
            if time.monotonic() > until:
                return False
            subprocess.run([_SANDBOX_EXEC, "-p", profile, "/bin/sh", "-c", ": > /dev/null"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=_READY_S, check=False)
            time.sleep(0.1)
        return True

    def save(self) -> None:
        with self.lock:
            self.changed = False
            _write(self.path, self.run)

    def work(self) -> None:
        self.save()
        stream = subprocess.Popen(
            [_LOG, "stream", "--style", "ndjson", "--predicate",
             f'process == "kernel" AND eventMessage CONTAINS "{self.tag}"'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace")
        try:
            threading.Thread(target=self.read, args=(stream.stdout,), daemon=True).start()
            if not self.seen("start"):
                _add_gap(self.place, self.tag, "the system log could not be read "
                         "(this needs an administrator account)")
                return
            (self.place / f"{self.tag}.ready").touch()
            saved = time.monotonic()
            while not (self.place / f"{self.tag}.end").exists() and _alive(self.owner):
                if stream.poll() is not None:
                    _add_gap(self.place, self.tag, "reading the system log stopped early")
                    return
                time.sleep(0.3)
                if self.changed and time.monotonic() - saved > 5:
                    self.save()
                    saved = time.monotonic()
            if not self.seen("end"):
                _add_gap(self.place, self.tag, "the last records may be missing")
        finally:
            stream.terminate()
            stream.wait()

    def close(self) -> None:
        self.run["state"] = "done"
        self.save()
        # A command that waits must not wait for a follower that is gone.
        for suffix in (".ready", ".end", ".lock"):
            (self.place / f"{self.tag}{suffix}").unlink(missing_ok=True)


def main(tag: str, place: str, owner: str) -> None:
    follower = _Follower(tag, Path(place), int(owner))
    try:
        follower.work()
    except (OSError, subprocess.SubprocessError) as exc:
        _add_gap(follower.place, tag, f"the recording failed ({exc})")
    finally:
        follower.close()


if __name__ == "__main__":
    main(*sys.argv[1:4])
