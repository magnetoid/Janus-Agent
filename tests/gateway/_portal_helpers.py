"""Shared pieces for the portal-mode tests: keys, passes and a valid config."""

from __future__ import annotations

import time
import uuid

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ISSUER = "https://portal.example.test"
AUDIENCE = "janus-portal"
API_KEY = "test-api-key-0123456789abcdef"


class Signer:
    """A portal's key pair. ``pem`` is what Janus may see."""

    def __init__(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        self.pem = self._key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode()
        self.private_pem = self._key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()

    def claims(self, user="alice", org="org-1", ttl=600, **overrides) -> dict:
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": AUDIENCE, "sub": user, "org_id": org,
            "jti": uuid.uuid4().hex, "iat": now, "exp": now + ttl,
        }
        claims.update(overrides)
        return {k: v for k, v in claims.items() if v is not None}

    def issue(self, user="alice", org="org-1", ttl=600, **overrides) -> str:
        return jwt.encode(self.claims(user, org, ttl, **overrides), self._key, algorithm="ES256")


def portal_section(tmp_path, signer: Signer, **changes) -> dict:
    """A complete ``portal:`` section. ``changes`` replaces whole sub-sections."""
    key_file = tmp_path / "portal_public.pem"
    key_file.write_text(signer.pem, encoding="utf-8")
    section = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 0,
        "pass": {
            "issuer": ISSUER, "audience": AUDIENCE, "algorithms": ["ES256"],
            "public_key_files": [str(key_file)],
        },
        "mcp": {"url": "http://127.0.0.1:9/mcp", "tools": ["list_orders"]},
    }
    section.update(changes)
    return section
