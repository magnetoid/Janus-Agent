"""Auto-fire session-end mining (memory + procedures) — opt-in, best-effort.

When a session ends (e.g. ``/new``), if the user has opted in via config
(``memory.session_mining`` / ``skills.session_mining``), distill the just-ended
transcript into memory facts and/or draft skills — in a background thread so it
never blocks the UI, swallowing all errors.

OFF by default: flip the flags on only after eyeballing a manual
``janus memory mine`` / ``janus skills mine`` run, so quality is checked before
it runs unattended. A short session is skipped (nothing worth mining).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_MIN_MESSAGES = 6  # don't mine trivial sessions


def _flag(section: str, key: str, *, default: bool = False) -> bool:
    from agent.feature_flags import flag_enabled
    return flag_enabled(section, key, default=default)


def maybe_automine(
    messages: List[Dict[str, Any]], *, run_in_thread: bool = True,
    active_persona: Optional[str] = None, model: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Optional[threading.Thread]:
    """Mine the just-ended session for memory/skills if opted in.

    ``session_id`` (the rotated-out session's id, from the agent) is preferred;
    it must be threaded through so the move-4 lesson-efficacy join in
    record_outcome matches the id log_recall keyed on. In-memory conversation
    messages don't carry a per-message session_id, so the fallback below usually
    yields "" — pass it explicitly. Returns the worker thread (or None). Fully
    best-effort — never raises, never blocks meaningful work.
    """
    from agent import isolation
    if isolation.active():
        return None
    try:
        if not messages or len(messages) < _MIN_MESSAGES:
            return None
        mine_memory = _flag("memory", "session_mining")
        mine_skills = _flag("skills", "session_mining")
        track_outcomes = _flag("learning", "track_outcomes")
        if not (mine_memory or mine_skills or track_outcomes):
            return None
        snapshot = list(messages)
        session_id = str(session_id) if session_id else next(
            (str(m["session_id"]) for m in reversed(snapshot) if m.get("session_id")), ""
        )

        def _work():
            # Governor freeze (gap G7): when the loop looks unhealthy, keep
            # RECORDING outcomes (the recovery signal) but pause every durable
            # write-back that teaches future behavior — model-strengths, reflexion
            # lessons, memory facts, skill drafts. Only active when the governor is
            # enabled (default off → no change). Computed once per session.
            try:
                from agent.self_improvement_governor import learning_frozen
                _frozen = learning_frozen()
            except Exception:
                _frozen = False
            if track_outcomes:
                try:
                    from agent.outcome_tracker import (
                        classify_session, record_outcome, skills_used_in,
                        tool_failure_rate,
                    )
                    from agent.turn_result import session_verdict
                    # Checked work decides; the classifier reads only the rest.
                    checked = session_verdict(session_id)
                    if checked:
                        verdict = {"pass": True, "fail": False}.get(checked)
                    else:
                        verdict = classify_session(snapshot)
                    if verdict is not None:  # skip UNCLEAR sessions
                        # Cheap topic (first user turn) so failures can be clustered
                        # into knowledge gaps later — no extra model call.
                        topic = next(
                            (str(m.get("content", "")).strip()[:120]
                             for m in snapshot
                             if m.get("role") == "user" and str(m.get("content", "")).strip()),
                            "",
                        )
                        # Secondary reward penalty: a success reached only after
                        # many failed tool calls is a weaker positive signal.
                        record_outcome(session_id, verdict,
                                       skills=skills_used_in(snapshot), note=topic,
                                       active_persona=active_persona,
                                       tool_failure_rate=tool_failure_rate(snapshot),
                                       source="verified" if checked else "classifier",
                                       verification=checked)
                        # Live model-strengths signal: attribute this session's
                        # outcome to the model that ran it, so learned routing draws
                        # on real performance, not just web-seeded research.
                        # Move 6-remainder: key by the CANONICAL task category
                        # routing actually queries (not raw first-message text),
                        # accumulate via record_outcome (EWMA, not a clobbering
                        # set), and join the session's cost so routing can weigh
                        # quality against price.
                        if model and not _frozen:
                            try:
                                from agent.model_strengths import (
                                    record_outcome as _record_outcome, canonical_category,
                                )
                                _cost = None
                                try:
                                    from agent.cost_ledger import session_total_usd
                                    _cost = session_total_usd(session_id) if session_id else None
                                except Exception:
                                    _cost = None
                                _record_outcome(canonical_category(topic), model, bool(verdict),
                                                source="live", cost=_cost)
                            except Exception as exc:
                                logger.debug("model_strengths live sink failed: %s", exc)
                        # Reflexion write-back: a failed session becomes a
                        # retrievable "do X instead" lesson keyed to the task
                        # type, so the next similar attempt starts smarter.
                        if verdict is False and not _frozen and _flag("learning", "reflexion", default=True):
                            try:
                                from agent.lessons import (
                                    record_lesson, reflect_on_failure, screen_lesson,
                                )
                                r = reflect_on_failure(snapshot)
                                if r:
                                    # Red-team screen before persisting (gap G3):
                                    # a reflexion lesson is pushed into every future
                                    # similar turn, so an injection that survives
                                    # distillation would persist unless vetted here.
                                    from agent.memory_miner import _render_transcript
                                    _tx = ""
                                    try:
                                        _tx = _render_transcript(snapshot, max_chars=8000)
                                    except Exception:
                                        pass
                                    _text, _screened = screen_lesson(
                                        r["lesson"], task_type=r.get("task_type", ""),
                                        transcript=_tx)
                                    if _text is not None:
                                        record_lesson(_text, task_type=r.get("task_type", ""),
                                                      session_id=session_id, screened=_screened)
                                # Self-growing benchmark: draft a quarantined
                                # regression-pin eval from the same failure.
                                if _flag("evals", "autopin", default=False):
                                    from agent.eval_miner import (
                                        draft_eval_from_failure, write_eval_draft,
                                    )
                                    spec = draft_eval_from_failure(
                                        snapshot, lesson=(r or {}).get("lesson", ""))
                                    if spec:
                                        write_eval_draft(spec)
                            except Exception as exc:
                                logger.debug("reflexion/autopin write-back failed: %s", exc)
                except Exception as exc:
                    logger.debug("auto outcome tracking failed: %s", exc)
            if mine_memory and not _frozen:
                try:
                    from tools.memory_tool import MemoryStore
                    from agent.memory_miner import mine_session_memory

                    store = MemoryStore()
                    store.load_from_disk()
                    mine_session_memory(snapshot, store)
                except Exception as exc:
                    logger.debug("auto memory mining failed: %s", exc)
            if mine_skills and not _frozen:
                try:
                    from agent.skill_miner import mine_session_skills

                    mine_session_skills(snapshot)
                except Exception as exc:
                    logger.debug("auto skill mining failed: %s", exc)

        if run_in_thread:
            t = threading.Thread(target=_work, daemon=True, name="auto-mine")
            t.start()
            return t
        _work()
        return None
    except Exception as exc:  # the session boundary must never break
        logger.debug("maybe_automine failed: %s", exc)
        return None


# --- at exit ---

_EXIT_SECONDS = 20.0
_MAX_REMEMBERED = 500


def _exit_argv() -> List[str]:
    """Runs the code of this process, and nothing from the current folder (``-P``)."""
    bootstrap = "import sys; sys.path.insert(0, sys.argv.pop(1)); from agent.auto_mine import exit_main; exit_main()"
    return [sys.executable, "-P", "-c", bootstrap, str(Path(__file__).resolve().parent.parent)]


def _mined_path() -> Path:
    from janus_constants import get_janus_home
    return get_janus_home() / "learning" / "mined_at_exit.json"


def _load_mined() -> Dict[str, int]:
    try:
        data = json.loads(_mined_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _mark_mined(sessions: List[Dict[str, Any]]) -> None:
    from agent.store_lock import atomic_write_text, locked_store
    with locked_store(_mined_path()):
        mined = {**_load_mined(), **{s["session_id"]: len(s["messages"]) for s in sessions}}
        atomic_write_text(_mined_path(), json.dumps(dict(list(mined.items())[-_MAX_REMEMBERED:])))


def wants_exit_mining() -> bool:
    return _flag("learning", "at_exit") and any(
        _flag(*key) for key in (("memory", "session_mining"), ("skills", "session_mining"),
                                ("learning", "track_outcomes")))


def mine_at_exit(sessions: List[Dict[str, Any]], *, seconds: float = _EXIT_SECONDS) -> None:
    """Learn from sessions as the process ends (``learning.at_exit``), for at most ``seconds``.

    ``sessions``: ``{messages, session_id, model?, active_persona?}``. The work is
    done in a child process, which is killed when time is up: a thread couldn't
    be, and one still running at interpreter exit can crash it. Never raises.
    """
    try:
        if not wants_exit_mining():
            return
        mined = _load_mined()
        todo = [s for s in sessions
                if s.get("session_id") and len(s.get("messages") or []) >= _MIN_MESSAGES
                and mined.get(s["session_id"]) != len(s["messages"])]
        if not todo:
            return
        from janus_constants import get_janus_home
        subprocess.run(
            _exit_argv(), input=json.dumps(todo, default=str).encode("utf-8"), timeout=seconds, check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(Path(__file__).resolve().parents[1]),
            env={**os.environ, "JANUS_HOME": str(get_janus_home())})
        _mark_mined(todo)
    except (Exception, KeyboardInterrupt) as exc:
        logger.debug("learning at exit ended early: %s", exc)


def exit_main() -> None:
    """The child side of ``mine_at_exit``."""
    for session in json.loads(sys.stdin.buffer.read().decode("utf-8")):
        maybe_automine(session["messages"], run_in_thread=False, session_id=session["session_id"],
                       model=session.get("model"), active_persona=session.get("active_persona"))
        _mark_mined([session])


def exit_session(agent: Any) -> Dict[str, Any]:
    """What ``mine_at_exit`` needs of an agent whose session is ending."""
    messages = getattr(agent, "_session_messages", None)
    return {"messages": messages if isinstance(messages, list) else [],
            "session_id": getattr(agent, "session_id", "") or "", "model": getattr(agent, "model", None),
            "active_persona": getattr(agent, "_active_persona", None)}
