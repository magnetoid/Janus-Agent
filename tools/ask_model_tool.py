"""``list_models`` and ``ask_model``: any model can use the user's other models.

Both are hidden until ``model_calls.enabled`` is on. Their descriptions are made
when a session starts, so turning it on or off never changes a running chat.
"""
import json

from agent import model_calls, model_health
from tools.registry import registry, tool_error


def _list_models(args: dict, **_kw) -> str:
    wanted = str(args.get("provider") or "").strip().lower()
    if args.get("check") is True:
        try:
            model_calls.take_call()
        except model_calls.ModelCallError as exc:
            return tool_error(str(exc))
        model_health.check()
    found = model_calls.available()
    shown = {
        kind: {row["provider"]: row["models"] for row in rows
               if not wanted or row["provider"].lower() == wanted}
        for kind, rows in found.items()
    }
    return json.dumps({
        "text": shown["text"], "image": shown["image"],
        "switched_off": model_health.state()["off"],
        "how": "ask_model(model='provider:model', prompt=...) for text, "
               "image_generate(model='provider:model', ...) for an image",
    }, ensure_ascii=False)


def _ask_model(args: dict, **kw) -> str:
    model, prompt = (str(args.get(name) or "").strip() for name in ("model", "prompt"))
    if not model or not prompt:
        return tool_error("model and prompt are required")
    try:
        return json.dumps(model_calls.ask(model, prompt, session_id=str(kw.get("session_id") or "")),
                          ensure_ascii=False)
    except model_calls.ModelCallError as exc:
        return tool_error(str(exc))


_ASK = (
    "Ask another AI model one question and get its answer. Use it whenever another model "
    "would help: a second opinion, a check of your own work, a language or field it is better "
    "at, or a cheap model for simple bulk text. It sees only this prompt: no history, files or "
    "tools, so include everything it needs. It is another company's service, so leave out keys "
    "and private data it does not need. Its answer can be wrong: judge it yourself."
)


def _ask_overrides() -> dict:
    models = model_calls.summary("text")
    return {"description": f"{_ASK} Available: {models}." if models else
            f"{_ASK} Call list_models to see what is available."}


registry.register(
    name="list_models",
    toolset="model_calls",
    schema={
        "name": "list_models",
        "description": "List every AI model the user has set up that you can use, for text and for images, "
                       "and the providers that are switched off because they do not answer.",
        "parameters": {
            "type": "object",
            "properties": {"provider": {"type": "string", "description": "Only this provider."},
                           "check": {"type": "boolean", "description": "Ask every provider now whether it "
                                     "answers. Only when the user wants it or has fixed a key."}},
        },
    },
    handler=_list_models,
    check_fn=model_calls.enabled,
    emoji="🗂️",
)

registry.register(
    name="ask_model",
    toolset="model_calls",
    schema={
        "name": "ask_model",
        "description": _ASK,
        "parameters": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "provider:model, as list_models shows it. "
                          "A provider's other models work too, also when they are not listed."},
                "prompt": {"type": "string", "description": "The whole question with all it needs."},
            },
            "required": ["model", "prompt"],
        },
    },
    handler=_ask_model,
    check_fn=model_calls.enabled,
    dynamic_schema_overrides=_ask_overrides,
    emoji="💬",
)
