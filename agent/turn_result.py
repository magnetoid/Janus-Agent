"""What every turn reports, whichever way it ended.

The loop's error exits return early with only some of the result's fields.
``finalize_turn`` fills in the rest and, when ``learning.track_outcomes`` is
on, stores one row per turn in ``$JANUS_HOME/learning/turns.jsonl``. Those
rows are what learning reads to see which work was checked.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_MAX_BYTES = 2_000_000
_MAX_LATEST = 256
_latest: Dict[Any, Dict[str, Any]] = {}  # session id -> the verification of its last turn
# Who may set criteria that count for learning.
_CREDITED = ("user", "parent", "grader")
# Result key -> the agent's attribute.
_FROM_AGENT = {
    "session_id": "session_id",
    "model": "model",
    "provider": "provider",
    "input_tokens": "session_input_tokens",
    "output_tokens": "session_output_tokens",
    "cache_read_tokens": "session_cache_read_tokens",
    "cache_write_tokens": "session_cache_write_tokens",
    "estimated_cost_usd": "session_estimated_cost_usd",
    "cost_status": "session_cost_status",
    "cost_source": "session_cost_source",
    "cost_unpriced_calls": "session_cost_unpriced_calls",
}


def store_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "turns.jsonl"


def finalize_turn(agent: Any, result: Any) -> Any:
    """Complete a turn's result in place and record its outcome. Never raises."""
    if not isinstance(result, dict):
        return result
    reviewing = getattr(agent, "_memory_write_origin", "") == "background_review"
    try:
        _keep_reply(agent, result)
        _check_criteria(agent, result)
        checked = "verification" in result
        _fill(agent, result)
        if reviewing:  # under the session id of the conversation it reviews
            return result
        _latest.pop(result.get("session_id"), None)
        _latest[result.get("session_id")] = {**result["verification"], **_work(agent)}
        while len(_latest) > _MAX_LATEST:
            _latest.pop(next(iter(_latest)), None)
    except Exception as exc:
        logger.warning("turn result: could not be completed: %s", exc)
        return result
    try:
        from agent.environment_card import note_turn

        note_turn(agent)
    except Exception as exc:
        logger.debug("turn result: the environment card was not updated: %s", exc)
    try:
        _record(result, checked)
    except Exception as exc:
        logger.debug("turn result: the outcome was not recorded: %s", exc)
    _note_curiosity(agent, result, checked)
    return result


def _note_curiosity(agent: Any, result: Dict[str, Any], checked: bool) -> None:
    """Tell curiosity mode how a turn that had a look ended."""
    if not getattr(agent, "_curiosity_look_id", None):
        return
    status = (result.get("verification") or {}).get("status") if checked else None
    try:
        from agent.curiosity import finish_turn

        finish_turn(agent, status if status in ("pass", "fail") else "none")
    except Exception as exc:
        logger.debug("turn result: curiosity outcome not logged: %s", exc)


def _work(agent: Any) -> Dict[str, Any]:
    """What a standing goal needs to know about the turn besides how the check went."""
    evidence = getattr(agent, "_turn_evidence", None)
    spent = getattr(agent, "session_estimated_cost_usd", 0.0)
    before = getattr(agent, "_turn_start_cost", spent)
    priced = isinstance(spent, (int, float)) and isinstance(before, (int, float))
    fingerprint = evidence.fingerprint() if evidence is not None else ""
    return {
        "fingerprint": fingerprint if isinstance(fingerprint, str) else "",
        "cost_usd": max(0.0, spent - before) if priced else 0.0,
    }


def _keep_reply(agent: Any, result: Dict[str, Any]) -> None:
    """When the turn died before answering the completion check, the reply it was about stands."""
    gate = getattr(agent, "_completion_gate", None)
    if gate is None:
        return
    if "verification" not in result and (found := gate.result()) is not None:
        result["verification"] = found
    messages = result.get("messages")
    if result.get("turn_exit_reason") or not isinstance(messages, list):
        return  # the loop's own exit has seen to it
    reply = gate.unanswered(messages)
    if reply is None:
        return
    result["final_response"] = reply
    if not result.get("interrupted"):
        result.update(completed=True, failed=False, partial=False)
        result.pop("error", None)


def _check_criteria(agent: Any, result: Dict[str, Any]) -> None:
    """With criteria set, the work is checked against them even when the gate is off; no model is called."""
    criteria = getattr(agent, "_completion_criteria", None)
    evidence = getattr(agent, "_turn_evidence", None)
    if "verification" in result or not isinstance(criteria, list) or not criteria or evidence is None:
        return
    if not evidence.did_work() and not any(c.source in ("parent", "grader") for c in criteria):
        return  # talk, not work
    from agent.verifier import verify

    v = verify(task="", criteria=criteria, evidence=evidence, final_response=result.get("final_response") or "")
    result["verification"] = {"status": v.status, "gaps": list(v.gaps), "source": v.source,
                              "criteria_source": v.criteria_source, "rounds": 0}


def _fill(agent: Any, result: Dict[str, Any]) -> None:
    if not result.get("turn_exit_reason"):
        if result.get("interrupted"):
            reason = "interrupted_by_user"
        elif result.get("completed"):
            reason = "text_response(early_return)"
        else:
            reason = "error"
        result["turn_exit_reason"] = reason
    for key, attribute in _FROM_AGENT.items():
        if key not in result and hasattr(agent, attribute):
            result[key] = getattr(agent, attribute)
    result.setdefault("verification", {
        "status": "unverified", "gaps": [], "source": "", "criteria_source": "", "rounds": 0,
    })


def _record(result: Dict[str, Any], checked: bool) -> None:
    from agent.feature_flags import flag_enabled

    if not flag_enabled("learning", "track_outcomes"):
        return
    verification = result["verification"]
    _append({
        "session_id": result.get("session_id") or "",
        "model": result.get("model") or "",
        "reason": result["turn_exit_reason"],
        "checked": checked,  # whether the completion gate looked at this turn's work
        **{key: verification.get(key) for key in ("status", "gaps", "source", "criteria_source", "rounds")},
        **({"sent_back_gaps": verification["sent_back_gaps"]} if verification.get("sent_back_gaps") else {}),
    })


def record_grade(session_id: str, passed: bool) -> None:
    """A grader outside the agent judged a session's work."""
    _append({"session_id": session_id, "model": "", "reason": "graded", "checked": True,
             "status": "pass" if passed else "fail", "gaps": [], "source": "grader", "criteria_source": "grader",
             "rounds": 0})


def _append(row: Dict[str, Any]) -> None:
    from agent.store_lock import atomic_write_text, locked_store
    from janus_time import now

    row = {"ts": now().isoformat(), **row}
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked_store(path):
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if path.stat().st_size > _MAX_BYTES:
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            atomic_write_text(path, "".join(lines[len(lines) // 2:]))


def take_verification(session_id: str) -> Optional[Dict[str, Any]]:
    """What checking the last turn of a session in this process showed; handed over once."""
    if session_id in _latest:
        return _latest.pop(session_id)
    # The turn may have compressed, and so ended under a newer id than its caller holds.
    for newer in reversed(_continuations(session_id) if session_id and _latest else []):
        if newer in _latest:
            return _latest.pop(newer)
    return None


def _continuations(session_id: str) -> List[str]:
    """A session and those that continue its conversation after compression."""
    try:
        from janus_state import SessionDB
        db = SessionDB()
        try:
            return db.get_compression_chain(session_id)
        finally:
            db.close()
    except Exception as exc:
        logger.debug("turn result: no continuations of %s: %s", session_id, exc)
        return [session_id]


def session_turns(session_id: str) -> List[Dict[str, Any]]:
    """A conversation's recorded turns from this session on, oldest first."""
    rows = []
    if not session_id or not store_path().is_file():
        return rows
    ids = set(_continuations(session_id))
    try:
        for line in store_path().read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("session_id") in ids:
                rows.append(row)
    except OSError:
        return []
    return rows


def _verdicts(rows: List[Dict[str, Any]]) -> List[str]:
    """The passes and fails among checked turns that learning may count, oldest first.

    Criteria the agent set for itself earn it nothing, either way; failing
    evidence (a failed test or edit) counts whoever set the criteria.
    """
    found = []
    for row in rows:
        status = row.get("status")
        counts = row.get("criteria_source") in _CREDITED or (status == "fail" and row.get("source") == "evidence")
        if row.get("checked") and counts and status in ("pass", "fail"):
            if status == "pass" and row.get("sent_back_gaps"):
                found.append("fail")  # the completion gate had it repaired within the turn
            found.append(status)
    return found


def session_verdict(session_id: str) -> str:
    """What checking a session's work showed: "pass", "fail", "unverified", or "" if none was checked.

    The last turn with a verdict speaks for the session.
    """
    rows = session_turns(session_id)
    verdicts = _verdicts(rows)
    if verdicts:
        return verdicts[-1]
    return "unverified" if any(row.get("checked") for row in rows) else ""


def session_result(session_id: str) -> str:
    """Like ``session_verdict``, with "fixed" for a pass after a fail; "unverified" if none was checked."""
    verdicts = _verdicts(session_turns(session_id))
    if not verdicts:
        return "unverified"
    return "fixed" if verdicts[-1] == "pass" and "fail" in verdicts else verdicts[-1]
