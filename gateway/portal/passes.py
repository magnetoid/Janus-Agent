"""Checks the pass that the portal signs for each person."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

import jwt

from gateway.portal.config import PassSettings

_MAX_TOKEN_CHARS = 8192
_MAX_CLAIM_CHARS = 200
_SCRUBBED = "[removed]"


class PassError(Exception):
    """A pass that may not be used. Never carries the pass or a claim."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _invalid() -> PassError:
    return PassError("user_pass_invalid", "The user pass is not valid.")


@dataclass(frozen=True)
class Owner:
    """One person in one organisation. The same user id elsewhere is someone else."""

    org_id: str
    user_id: str


class UserPass:
    """A checked pass. The token comes out only through ``reveal``."""

    __slots__ = ("owner", "token_id", "scope_id", "expires_at", "_token")

    def __init__(self, token: str, owner: Owner, token_id: str, scope_id: Optional[str], expires_at: float) -> None:
        self.owner = owner
        self.token_id = token_id
        self.scope_id = scope_id
        self.expires_at = expires_at
        self._token: Optional[str] = token

    def __repr__(self) -> str:
        return "<UserPass>"

    def __reduce_ex__(self, protocol: Any) -> Any:
        raise TypeError("a user pass cannot be copied or stored")

    def expired(self, now: Optional[float] = None) -> bool:
        return (time.time() if now is None else now) >= self.expires_at

    def reveal(self) -> str:
        """The token itself, for the one request to the portal's MCP server."""
        if self._token is None:
            raise PassError("user_pass_missing", "The user pass is no longer held.")
        return self._token

    def scrub(self, text: str) -> str:
        """``text`` without the token, whole or in parts."""
        if self._token is None:
            return text
        _, body, signature = self._token.split(".")
        for secret in (self._token, signature, body):
            text = text.replace(secret, _SCRUBBED)
        return text

    def wipe(self) -> None:
        self._token = None


class PassVerifier:
    def __init__(self, settings: PassSettings) -> None:
        self._settings = settings

    def verify(self, token: Optional[str]) -> UserPass:
        """The person a token speaks for. Raises PassError if any check fails."""
        token = (token or "").strip()
        if not token:
            raise PassError("user_pass_missing", "This request needs a user pass.")
        if len(token) > _MAX_TOKEN_CHARS or token.count(".") != 2:
            raise _invalid()
        claims = self._decode(token)
        names = self._settings.claims
        expires_at = float(claims["exp"])
        if expires_at > time.time() + self._settings.max_lifetime_seconds + self._settings.leeway_seconds:
            raise _invalid()
        scope = claims.get(names.scope_id)
        return UserPass(
            token,
            Owner(org_id=_name(claims, names.org_id), user_id=_name(claims, names.user_id)),
            token_id=_name(claims, names.token_id),
            scope_id=None if scope is None else _name(claims, names.scope_id),
            expires_at=expires_at + self._settings.leeway_seconds,
        )

    def _decode(self, token: str) -> dict[str, Any]:
        settings, names = self._settings, self._settings.claims
        expired = False
        for key in settings.public_keys:
            try:
                return jwt.decode(
                    token, key, algorithms=list(settings.algorithms),
                    issuer=settings.issuer, audience=settings.audience,
                    leeway=settings.leeway_seconds,
                    options={"require": ["exp", "iss", "aud", names.user_id, names.org_id, names.token_id]},
                )
            except jwt.ExpiredSignatureError:
                expired = True  # the signature was good, so say what is wrong
            except Exception:
                continue
        # Raised here, outside the handlers, so that no library error travels along.
        if expired:
            raise PassError("user_pass_expired", "The user pass has expired.")
        raise _invalid()


def _name(claims: dict[str, Any], key: str) -> str:
    value = claims.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_CLAIM_CHARS or not value.isprintable():
        raise _invalid()
    return value
