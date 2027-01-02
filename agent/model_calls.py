"""Any model may ask any other model the user has set up: ``model_calls``.

Off by default. ``available()`` is the list, ``ask()`` one question to one model,
and ``summary()`` the short text that goes into the tool descriptions, so the
agent knows what it has without looking it up. Building the list can take
seconds and use the network, so the text comes from a saved copy.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_FRESH_S = 24 * 3600
_MOST_PER_PROVIDER = 60
_SUMMARY_MODELS = 4
_TIMEOUT_S = 300.0  # a model that thinks can take minutes
# Listed by chat providers, but they do not answer a question with text.
_NOT_TEXT = re.compile(r"image|imagine|video|embed|tts|whisper|transcri|audio|realtime|moderation", re.I)

_calls: deque[float] = deque()
_lock = threading.Lock()
_refreshing = threading.Lock()


class ModelCallError(RuntimeError):
    """The other model was not asked, or did not answer; the text says why."""


def settings() -> dict:
    from janus_cli.config import load_config

    section = load_config().get("model_calls")
    return section if isinstance(section, dict) else {}


def enabled() -> bool:
    try:
        return settings().get("enabled") is True
    except Exception as exc:
        logger.debug("model_calls cannot be read: %s", exc)
        return False


def take_call() -> None:
    """Count one call against ``model_calls.max_per_hour`` or raise."""
    limit = settings().get("max_per_hour", 30)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise ModelCallError("model_calls.max_per_hour in config.yaml must be a whole number")
    now = time.monotonic()
    with _lock:
        while _calls and now - _calls[0] >= 3600:
            _calls.popleft()
        if 0 < limit <= len(_calls):
            raise ModelCallError(
                f"{limit} calls to other models were made in the last hour, which is the limit the "
                "user set. Go on without one.")
        _calls.append(now)


# ── what there is ────────────────────────────────────────────────────────


def _text_models() -> list[dict]:
    from janus_cli.inventory import build_models_payload, load_picker_context

    rows = build_models_payload(load_picker_context(), max_models=_MOST_PER_PROVIDER)["providers"]
    return [{"provider": row["slug"],
             "models": _newest_first(row["slug"], [m for m in row["models"] if not _NOT_TEXT.search(m)])}
            for row in rows]


def _newest_first(provider: str, models: list[str]) -> list[str]:
    """Only the first few are named to the agent, and providers often list old ones first."""
    from agent.models_dev import get_model_info

    def released(model: str) -> str:
        info = get_model_info(provider, model)
        return info.release_date if info else ""

    return sorted(models, key=released, reverse=True)


def _image_models() -> list[dict]:
    from agent.image_gen_registry import list_providers
    from janus_cli.plugins import _ensure_plugins_discovered

    _ensure_plugins_discovered()
    found = []
    for provider in list_providers():
        try:
            if provider.is_available():
                found.append({"provider": provider.name,
                              "models": [str(m["id"]) for m in provider.list_models()][:_MOST_PER_PROVIDER]})
        except Exception as exc:
            logger.debug("image provider %s skipped: %s", getattr(provider, "name", "?"), exc)
    return found


def _saved_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "cache" / "model_calls.json"


def available() -> dict[str, list[dict]]:
    """``{"text": [...], "image": [...]}``, each a provider and its models. Saves a copy.

    Providers that do not answer (``agent.model_health``) are left out of what is returned.
    """
    from agent.model_health import usable

    found = {"text": text_rows(), "image": _image_models()}
    try:
        from utils import atomic_json_write

        _saved_path().parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(_saved_path(), {"at": int(time.time()), **found})
    except OSError as exc:
        logger.debug("the list of models was not saved: %s", exc)
    return {kind: usable(rows) for kind, rows in found.items()}


def text_rows() -> list[dict]:
    """Every provider with a key or login, also those that do not answer."""
    return [row for row in _text_models() if row["models"]]


def saved_rows() -> dict[str, list[dict]]:
    saved = _saved()
    return {kind: saved.get(kind) or [] for kind in ("text", "image")}


def _saved() -> dict:
    try:
        data = json.loads(_saved_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _refresh_later() -> None:
    """Update the saved copy on a thread of its own, one at a time."""
    if not _refreshing.acquire(blocking=False):
        return
    import contextvars

    context = contextvars.copy_context()  # the profile of this run

    def work() -> None:
        try:
            context.run(available)
        except Exception as exc:
            logger.debug("the list of models was not updated: %s", exc)
        finally:
            _refreshing.release()

    threading.Thread(target=work, name="model-calls-list", daemon=True).start()


def summary(kind: str) -> str:
    """The models of *kind* ("text" or "image") in a few words, from the saved copy."""
    from agent.model_health import usable

    saved = _saved()
    if time.time() - saved.get("at", 0) > _FRESH_S:
        _refresh_later()
    parts = []
    for row in usable(saved.get(kind) or []):
        names = [f"{row['provider']}:{model}" for model in row["models"][:_SUMMARY_MODELS]]
        more = len(row["models"]) - len(names)
        parts.append(", ".join(names) + (f" (+{more} more)" if more > 0 else ""))
    return "; ".join(parts)


# ── one call ─────────────────────────────────────────────────────────────


def split(name: str, rows: list[dict]) -> tuple[str, str]:
    """Provider and model of "provider:model", or of a model only one provider has."""
    name = name.strip()
    known = sorted((row["provider"] for row in rows), key=len, reverse=True)
    for provider in known:
        if name.lower().startswith(provider.lower() + ":") and len(name) > len(provider) + 1:
            return provider, name[len(provider) + 1:].strip()
    having = [row["provider"] for row in rows if name in row["models"]]
    if len(having) == 1:
        return having[0], name
    if having:
        raise ModelCallError(f"{name} is offered by {', '.join(having)}. Name one, such as {having[0]}:{name}")
    raise ModelCallError(
        f"{name!r} is not available. Write it as provider:model. Providers set up here: "
        f"{', '.join(known) or 'none'}. list_models shows their models.")


def image_rows() -> list[dict]:
    """The image providers that work now; cheap enough to ask every time."""
    from agent.model_health import usable

    return usable(_image_models())


def ask(name: str, prompt: str, *, session_id: str = "") -> dict[str, Any]:
    """One question to one model, without tools or history. Raises ``ModelCallError``."""
    from agent import model_health
    from agent.auxiliary_client import call_llm
    from agent.cost_ledger import record_auxiliary_call
    from agent.untrusted_content import fence_untrusted

    provider, model = split(name, _saved().get("text") or text_rows())
    if why := model_health.state()["off"].get(provider):
        raise ModelCallError(f"{provider} is switched off: {why}. Use another one. If the user "
                             "has fixed it, list_models with check=true asks it again.")
    take_call()
    try:
        response = call_llm(
            "model_calls", provider=provider, model=model, allow_fallback=False, timeout=_TIMEOUT_S,
            messages=[{"role": "user", "content": prompt}])
    except Exception as exc:
        from agent.redact import redact_sensitive_text

        model_health.note(provider, model, exc)
        raise ModelCallError(
            f"{provider}:{model} did not answer: {redact_sensitive_text(str(exc))[:500]}") from exc
    cost = record_auxiliary_call(response, "model_calls", session_id=session_id, provider=provider)
    text = str(response.choices[0].message.content or "").strip()
    if not text:
        raise ModelCallError(f"{provider}:{model} gave an empty answer")
    model_health.works(provider, model)
    result: dict[str, Any] = {"model": f"{provider}:{model}", "answer": fence_untrusted(text, source=f"{provider}:{model}")}
    answered: Optional[str] = getattr(response, "model", None)
    if isinstance(answered, str) and answered != model and re.fullmatch(r"[\w./:@-]{1,100}", answered):
        result["answered_by"] = answered
    if cost:
        result["cost_usd"] = round(cost, 6)
    return result
