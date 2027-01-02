"""Which of the user's AI providers really answer, checked now and then.

A key that is set can still be refused or out of credit, and a provider can list
models it no longer has. ``check()`` asks each provider one tiny question. One
that refuses is switched off for calls from other models until it answers again;
its key is never touched, and the main model is not affected.
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

REFUSED = "the key or login is refused"
NO_CREDIT = "no credit or quota left"
NO_MODELS = "it refuses every model it lists"
_TRIES = 3  # unclear answers before a provider's state is left as it was
_NO_SUCH_MODEL = re.compile(
    r"model(?!.{0,120} via ).{0,120}(deprecated|no longer|not found|not exist|not supported|not available|unavailable|retired)"
    r"|(unknown|invalid|no such) model|model_not_found", re.I | re.S)


def _path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "cache" / "model_health.json"


def state() -> dict[str, Any]:
    """``off``: provider → why. ``gone``: "provider:model" → why. ``checked_at``: last check."""
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {"off": {}, "gone": {}, "checked_at": 0, **(saved if isinstance(saved, dict) else {})}


def _change(edit: Callable[[dict], Any]) -> Any:
    """Apply *edit* to the saved state; the gateway, chats and jobs all write it."""
    from agent.store_lock import locked_store
    from utils import atomic_json_write

    _path().parent.mkdir(parents=True, exist_ok=True)
    with locked_store(_path()):
        now = state()
        result = edit(now)
        atomic_json_write(_path(), now)
    return result


def judge(exc: Exception) -> tuple[str, str]:
    """("off", why) for the whole provider, ("gone", why) for one model, or ("", "") when unclear."""
    from agent.auxiliary_client import _is_auth_error, _is_payment_error

    if _is_payment_error(exc):
        return "off", NO_CREDIT
    if _is_auth_error(exc):
        return "off", REFUSED
    if getattr(exc, "status_code", None) in (400, 403, 404) and _NO_SUCH_MODEL.search(str(exc)):
        return "gone", "the provider refuses this model"
    return "", ""  # a timeout, a busy server: says nothing about the key


def note(provider: str, model: str, exc: Exception) -> None:
    """Remember what a failed call showed. Never raises."""
    kind, why = judge(exc)
    if not kind:
        return
    try:
        _change(lambda now: now[kind].update({provider if kind == "off" else f"{provider}:{model}": why}))
    except Exception as err:
        logger.debug("the state of %s was not saved: %s", provider, err)


def works(provider: str, model: str) -> None:
    """*model* answered: list it again if it was left out. Never raises."""
    name = f"{provider}:{model}"
    try:
        if name in state()["gone"]:
            _change(lambda now: now["gone"].pop(name, None))
    except Exception as err:
        logger.debug("the state of %s was not saved: %s", name, err)


def usable(rows: list[dict]) -> list[dict]:
    """*rows* without the providers that are off and the models that are gone."""
    now = state()
    kept = []
    for row in rows:
        name = row["provider"]
        if name in now["off"] or f"{name}-oauth" in now["off"]:  # an image backend shares the login
            continue
        models = [m for m in row["models"] if f"{name}:{m}" not in now["gone"]]
        if models:
            kept.append({**row, "models": models})
    return kept


def _try(row: dict, every: bool, allow: Callable[[], None]) -> dict[str, Any]:
    from agent.model_calls import ModelCallError
    from agent.auxiliary_client import call_llm
    from agent.cost_ledger import record_auxiliary_call

    provider = row["provider"]
    found: dict[str, Any] = {"provider": provider, "ok": False, "off": "", "gone": {}, "works": []}
    unclear = 0
    for model in row["models"]:
        try:
            allow()
        except ModelCallError as exc:
            found["stopped"] = str(exc)
            break
        try:
            response = call_llm(
                "model_calls", provider=provider, model=model, allow_fallback=False, timeout=45.0,
                max_tokens=16, messages=[{"role": "user", "content": "Reply with OK."}])
        except Exception as exc:
            kind, why = judge(exc)
            logger.debug("check of %s:%s: %s", provider, model, exc)
            if kind == "off":
                found["off"] = why
                break
            if kind == "gone":
                found["gone"][f"{provider}:{model}"] = why
                continue
            unclear += 1
            if unclear >= _TRIES:
                break
            continue
        record_auxiliary_call(response, "model_calls", provider=provider)
        found["ok"] = True
        found["works"].append(f"{provider}:{model}")
        if not every:
            break
    if len(found["gone"]) == len(row["models"]):
        found["off"] = NO_MODELS
    return found


def check(*, every_model: bool = False, allow: Callable[[], None] = lambda: None) -> dict[str, Any]:
    """Ask every provider, or every model, one tiny question and save who answered.

    *allow* runs before each question and may raise ``ModelCallError`` to stop.
    """
    from agent import model_calls

    rows = model_calls.text_rows()
    gone = state()["gone"]
    if not every_model:  # do not spend the tries on models known to be gone
        rows = [{**row, "models": [m for m in row["models"] if f"{row['provider']}:{m}" not in gone]
                 or row["models"]} for row in rows]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda row: _try(row, every_model, allow), rows))

    def edit(now: dict) -> None:
        before = now["off"]
        now["off"] = {}
        for found in results:
            name = found["provider"]
            if found["off"]:
                now["off"][name] = found["off"]
            elif not found["ok"] and name in before:
                now["off"][name] = before[name]  # unclear: as it was
            for model in found["works"]:
                now["gone"].pop(model, None)
            now["gone"].update(found["gone"])
        now["unclear"] = sorted(f["provider"] for f in results if not f["ok"] and not f["off"])
        now["providers"] = sorted(f["provider"] for f in results)
        now["checked_at"] = int(time.time())

    _change(edit)
    model_calls.available()  # a fresh list for the next chat
    stopped = next((found["stopped"] for found in results if "stopped" in found), "")
    return {**state(), **({"stopped": stopped} if stopped else {})}


def report() -> str:
    """What answers and what does not, for the owner."""
    from agent import model_calls

    now = state()
    lines = ["AI models Janus can use:"]
    for kind, rows in model_calls.saved_rows().items():
        for row in usable(rows):
            names = ", ".join(row["models"][:4]) + (f" (+{len(row['models']) - 4} more)" if len(row["models"]) > 4 else "")
            unclear = " (no clear answer at the last check)" if row["provider"] in now.get("unclear", ()) else ""
            lines.append(f"  ✓ {row['provider']}{' images' if kind == 'image' else ''}: {names}{unclear}")
    if len(lines) == 1:
        lines.append("  none")
    if now["off"]:
        lines.append("Switched off until they answer again:")
        lines += [f"  ✗ {name}: {why}" for name, why in sorted(now["off"].items())]
    gone = sorted(name for name in now["gone"] if not any(name.startswith(f"{off}:") for off in now["off"]))
    if gone:
        lines.append(f"Listed by the provider, but refused: {', '.join(gone)}")
    return "\n".join(lines)


def _news(now: dict) -> dict:
    return {"providers": now.get("providers", []), "off": now["off"]}


def maybe_check(tell: Optional[Callable[[str], bool]] = None) -> bool:
    """Check when ``model_calls.check_hours`` have passed, and *tell* the owner what changed.

    *tell* returns whether the message arrived; if not, the next round tries again.
    """
    from agent import model_calls
    from agent.autonomy_guard import frozen
    from agent.cost_ledger import spend_cap_exceeded

    if not model_calls.enabled():
        return False
    hours = model_calls.settings().get("check_hours", 24)
    if not isinstance(hours, (int, float)) or isinstance(hours, bool) or hours <= 0:
        return False

    def claim(now: dict) -> bool:
        if time.time() - max(now["checked_at"], now.get("started_at", 0)) < hours * 3600:
            return False
        now["started_at"] = int(time.time())
        return True

    checked = False
    if not frozen() and not spend_cap_exceeded() and _change(claim):
        check()
        checked = True
    now = state()
    if tell and now["checked_at"] and now.get("told") != _news(now) and tell(report()):
        _change(lambda saved: saved.update(told=_news(now)))
    return checked
