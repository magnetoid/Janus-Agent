"""Runs in progress, and those that ended a short while ago."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional

from gateway.portal.passes import Owner, UserPass

_KEEP_FINISHED_SECONDS = 3600
FINAL = frozenset({"completed", "failed", "cancelled", "waiting_for_approval"})


@dataclass(frozen=True)
class Outcome:
    """How a run ended. ``messages`` is what the model has seen by then."""

    status: str
    output: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    error: Optional[dict[str, str]] = None
    approval: Optional[dict[str, Any]] = None


class Run:
    def __init__(self, user_pass: UserPass, message: str, history: list[dict[str, Any]],
                 instructions: str = "", session_id: Optional[str] = None,
                 loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        self.id = f"run_{uuid.uuid4().hex}"
        self.owner: Owner = user_pass.owner
        self.user_pass = user_pass
        self.message, self.history, self.instructions = message, history, instructions
        self.session_id = session_id
        self.status = "queued"
        self.created_at = self.updated_at = time.time()
        self.outcome: Optional[Outcome] = None
        self.stop_reason: Optional[str] = None
        self.working = True  # until its thread is really gone
        self.hidden = False  # its session was deleted
        self.tokens = 0  # used so far
        self.over_daily_limit: Callable[[], bool] = lambda: False
        self.acted = False  # a tool was called
        self.listeners = 0  # requests that wait for the answer
        self._on_stop: Optional[Callable[[], None]] = None
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []
        self._loop = loop  # the one its readers wait on
        self._changed = asyncio.Event()

    # Called from the run's own thread.

    def emit(self, name: str, **data: Any) -> None:
        self._events.append({"event": name, "run_id": self.id, "timestamp": time.time(), **data})
        self._wake()

    def on_stop(self, callback: Callable[[], None]) -> None:
        """What to call when the run must stop. Called at once if it already must."""
        with self._lock:
            self._on_stop = callback
            stopped = self.stop_reason is not None
        if stopped:
            callback()

    # Called from any thread.

    def stop(self, reason: str) -> None:
        """Ask the run to stop. The first reason given is the one that counts."""
        with self._lock:
            if self.stop_reason is not None or self.outcome is not None:
                return
            self.stop_reason, callback = reason, self._on_stop
        if callback is not None:
            callback()

    def finish(self, outcome: Outcome) -> None:
        with self._lock:
            self.outcome = outcome
        self.status, self.updated_at = outcome.status, time.time()
        self.emit(f"run.{outcome.status}", **self.result())

    def result(self) -> dict[str, Any]:
        done = self.outcome
        if done is None:
            return {}
        parts = {"output": done.output, "usage": done.usage, "error": done.error, "approval": done.approval}
        return {key: value for key, value in parts.items() if value}

    def describe(self) -> dict[str, Any]:
        view = {"object": "janus.run", "run_id": self.id, "status": self.status,
                "created_at": self.created_at, "updated_at": self.updated_at, **self.result()}
        if self.session_id:
            view["session_id"] = self.session_id
        return view

    # Called on the event loop.

    def _wake(self) -> None:
        def wake() -> None:
            self._changed.set()
            self._changed = asyncio.Event()
        if self._loop is None:
            return
        try:
            self._loop.call_soon_threadsafe(wake)
        except RuntimeError:
            pass  # the server is shutting down; nobody is listening

    async def events(self) -> AsyncIterator[Optional[dict[str, Any]]]:
        """Every event from the first one. Yields None now and then while idle."""
        position = 0
        while True:
            changed = self._changed
            while position < len(self._events):
                event = self._events[position]
                position += 1
                yield event
                if event["event"].removeprefix("run.") in FINAL:
                    return
            try:
                await asyncio.wait_for(changed.wait(), timeout=15)
            except asyncio.TimeoutError:
                yield None

    async def done(self) -> Outcome:
        async for _ in self.events():
            pass
        assert self.outcome is not None
        return self.outcome


def whole_characters(value: Any) -> Any:
    """Replace halves of characters, such as a cut emoji, that can't be stored."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, list):
        return [whole_characters(item) for item in value]
    if isinstance(value, dict):
        return {whole_characters(key): whole_characters(item) for key, item in value.items()}
    return value


def _failed() -> Outcome:
    return Outcome("failed", error={"code": "run_failed", "message": "The run failed."})


class RunRegistry:
    """Finds runs by owner. Lives on the event loop; only ``_work`` does not."""

    def __init__(self, engine: Callable[[Run], Outcome], on_end: Callable[[Run, Outcome], None],
                 on_error: Callable[[str, BaseException], None]) -> None:
        self._engine = engine
        self._on_end = on_end
        self._on_error = on_error
        self._runs: dict[str, Run] = {}
        self._keys: dict[tuple[Owner, str, str], tuple[str, Run]] = {}
        self.stopping = False

    def get(self, owner: Owner, run_id: str) -> Optional[Run]:
        run = self._runs.get(run_id)
        return run if run is not None and run.owner == owner and not run.hidden else None

    def active_count(self, owner: Optional[Owner] = None) -> int:
        """Runs whose thread still works, of one person or of everyone. A run
        that was told to stop counts until it has."""
        return sum(run.working and owner in (None, run.owner) for run in list(self._runs.values()))

    def tokens_in_progress(self, owner: Owner) -> int:
        """What this person's working runs have used. From any thread."""
        return sum(run.tokens for run in list(self._runs.values()) if run.working and run.owner == owner)

    def busy(self, owner: Owner, session_id: str) -> bool:
        return any(run.working and run.owner == owner and run.session_id == session_id
                   for run in self._runs.values())

    def start(self, run: Run, save: Callable[[Run, Outcome], None]) -> None:
        self._forget_old()
        self._runs[run.id] = run
        try:
            threading.Thread(target=self._work, args=(run, save), name=f"portal-{run.id[:12]}", daemon=True).start()
        except BaseException:
            del self._runs[run.id]
            run.user_pass.wipe()
            raise

    def _work(self, run: Run, save: Callable[[Run, Outcome], None]) -> None:
        # A thread per run, never a pooled one: nothing that a run leaves in
        # thread or context variables can meet the next person's run.
        run.status = "running"
        try:
            try:
                outcome = self._engine(run)
            except Exception as exc:
                self._on_error("run", exc)
                outcome = _failed()
            self._on_end(run, outcome)
            save(run, outcome)
        except BaseException as exc:
            self._on_error("run", exc)
            outcome = _failed()
        finally:
            run.user_pass.wipe()
            run.working = False
        run.finish(outcome)

    def stop_session(self, owner: Owner, session_id: str) -> None:
        """Stop and forget the runs of a session that is being deleted."""
        for run in list(self._runs.values()):
            if run.owner == owner and run.session_id == session_id:
                run.stop("session_deleted")
                run.hidden = True

    def stop_all(self, reason: str) -> None:
        """Stop every run, for good: the caller must start no more."""
        self.stopping = True
        for run in self._runs.values():
            run.stop(reason)

    # -- idempotency keys -------------------------------------------------

    def recall(self, owner: Owner, route: str, key: str) -> Optional[tuple[str, Run]]:
        """The fingerprint and run that this person's key was used for."""
        found = self._keys.get((owner, route, key))
        if found is None or found[1].hidden:
            return None
        if found[1].stop_reason == "abandoned" and not found[1].acted:
            return None  # nobody got its answer, and it did nothing yet
        return found

    def remember(self, owner: Owner, route: str, key: str, fingerprint: str, run: Run) -> None:
        self._keys[(owner, route, key)] = (fingerprint, run)

    def _forget_old(self) -> None:
        limit = time.time() - _KEEP_FINISHED_SECONDS
        old = {run_id for run_id, run in self._runs.items() if not run.working and run.updated_at < limit}
        for run_id in old:
            del self._runs[run_id]
        self._keys = {key: value for key, value in self._keys.items() if value[1].id not in old}
