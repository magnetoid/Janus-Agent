"""Images through OpenRouter's image API: many makers, one key.

``POST /api/v1/images`` takes a model, a prompt and an aspect ratio and answers
with ``data[0].b64_json``. The models come from ``GET /api/v1/images/models``.
Docs: https://openrouter.ai/docs/guides/overview/multimodal/image-generation
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from agent.image_gen_provider import (
    DEFAULT_ASPECT_RATIO,
    ImageGenProvider,
    error_response,
    requested_image_model,
    resolve_aspect_ratio,
    save_b64_image,
    success_response,
)

logger = logging.getLogger(__name__)

_URL = "https://openrouter.ai/api/v1/images"
_RATIOS = {"landscape": "16:9", "square": "1:1", "portrait": "9:16"}
_LIST_S = 3600
# Shown while the list cannot be read.
_KNOWN = ("google/gemini-nano-banana-3", "black-forest-labs/flux-3-1-image", "bytedance-seed/seedream-4.5")

_listed: tuple[float, list[str]] = (0.0, [])
_lock = threading.Lock()


def _key() -> str:
    from janus_cli.models import _resolve_openrouter_api_key

    return (_resolve_openrouter_api_key() or "").strip()


def _headers(key: str) -> Dict[str, str]:
    from agent.auxiliary_client import build_or_headers

    return {**build_or_headers(), "Authorization": f"Bearer {key}"}


def _models() -> list[str]:
    """Models that make an image from text; some only edit one."""
    global _listed
    with _lock:
        at, ids = _listed
        if ids and time.monotonic() - at < _LIST_S:
            return ids
        try:
            answer = requests.get(f"{_URL}/models", timeout=10)
            answer.raise_for_status()
            ids = [str(m["id"]) for m in answer.json()["data"]
                   if "aspect_ratio" in (m.get("supported_parameters") or ())]
        except Exception as exc:
            logger.debug("OpenRouter's image models could not be listed: %s", exc)
            ids = []
        if not ids:
            return list(_KNOWN)
        _listed = (time.monotonic(), ids)
        return ids


def _configured_model() -> Optional[str]:
    from janus_cli.config import load_config

    section = load_config().get("image_gen")
    own = section.get("openrouter") if isinstance(section, dict) else None
    model = own.get("model") if isinstance(own, dict) else None
    if not model and isinstance(section, dict) and section.get("provider") == "openrouter":
        model = section.get("model")
    return model if isinstance(model, str) and model.strip() else None


class OpenRouterImageGenProvider(ImageGenProvider):
    @property
    def name(self) -> str:
        return "openrouter"

    @property
    def display_name(self) -> str:
        return "OpenRouter"

    def is_available(self) -> bool:
        return bool(_key())

    def list_models(self) -> List[Dict[str, Any]]:
        return [{"id": model, "display": model} for model in _models()]

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": "OpenRouter (image)",
            "badge": "paid",
            "tag": "Gemini, FLUX, Seedream and others with one key",
            "env_vars": [{"key": "OPENROUTER_API_KEY", "prompt": "OpenRouter API key",
                          "url": "https://openrouter.ai/keys"}],
        }

    def generate(self, prompt: str, aspect_ratio: str = DEFAULT_ASPECT_RATIO, **kwargs: Any) -> Dict[str, Any]:
        aspect = resolve_aspect_ratio(aspect_ratio)
        model = requested_image_model() or _configured_model() or _KNOWN[0]

        def failed(error: str, kind: str) -> Dict[str, Any]:
            return error_response(error=error, error_type=kind, provider=self.name,
                                  model=model, prompt=prompt, aspect_ratio=aspect)

        key = _key()
        if not key:
            return failed("No OpenRouter key. Set OPENROUTER_API_KEY.", "missing_api_key")
        try:
            answer = requests.post(
                _URL, headers=_headers(key), timeout=180,
                json={"model": model, "prompt": prompt, "aspect_ratio": _RATIOS[aspect]})
        except requests.RequestException as exc:
            return failed(f"OpenRouter could not be reached: {type(exc).__name__}", "connection_error")
        try:
            body = answer.json()
        except ValueError:
            body = {}
        if not answer.ok:
            detail = body.get("error") if isinstance(body, dict) else None
            text = detail.get("message") if isinstance(detail, dict) else detail
            return failed(f"OpenRouter refused the image ({answer.status_code}): "
                          f"{str(text or answer.text)[:300]}", "api_error")
        data = body.get("data") if isinstance(body, dict) else None
        first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
        image = first.get("b64_json")
        if not image:
            return failed("OpenRouter sent no image", "empty_response")
        extension = str(first.get("media_type") or "image/png").rpartition("/")[2].replace("jpeg", "jpg")
        if extension not in ("png", "jpg", "webp"):
            return failed(f"OpenRouter sent an unknown image type ({extension[:20]})", "invalid_response")
        try:
            path = save_b64_image(image, prefix="openrouter", extension=extension)
        except (OSError, ValueError) as exc:
            return failed(f"The image could not be saved: {exc}", "io_error")
        return success_response(image=str(path), model=model, prompt=prompt,
                                aspect_ratio=aspect, provider=self.name)


def register(ctx: Any) -> None:
    ctx.register_image_gen_provider(OpenRouterImageGenProvider())
