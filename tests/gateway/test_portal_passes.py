"""A user pass is accepted only when every check on it holds."""

from __future__ import annotations

import base64
import copy
import json
import pickle

import jwt
import pytest

from gateway.portal.config import PortalConfig
from gateway.portal.passes import PassError, PassVerifier
from tests.gateway._portal_helpers import Signer, portal_section


@pytest.fixture(scope="module")
def signer():
    return Signer()


@pytest.fixture
def verifier(tmp_path, signer):
    return PassVerifier(PortalConfig.parse(portal_section(tmp_path, signer)).passes)


def _refused(verifier, token) -> str:
    with pytest.raises(PassError) as caught:
        verifier.verify(token)
    return caught.value.code


def test_valid_pass_names_its_owner(verifier, signer):
    user_pass = verifier.verify(signer.issue("alice", "org-1", scope_id="s-9"))
    assert (user_pass.owner.user_id, user_pass.owner.org_id) == ("alice", "org-1")
    assert user_pass.scope_id == "s-9"
    assert not user_pass.expired()


@pytest.mark.parametrize("token", [None, "", "   "])
def test_missing_pass(verifier, token):
    assert _refused(verifier, token) == "user_pass_missing"


def test_expired_pass_has_its_own_code(verifier, signer):
    assert _refused(verifier, signer.issue(ttl=-60)) == "user_pass_expired"


def test_pass_signed_by_another_key(verifier):
    assert _refused(verifier, Signer().issue()) == "user_pass_invalid"


@pytest.mark.parametrize("change", [
    {"aud": "someone-else"}, {"iss": "https://evil.test"},
    {"aud": None}, {"iss": None}, {"exp": None}, {"sub": None}, {"org_id": None}, {"jti": None},
    {"sub": ""}, {"org_id": "  "}, {"sub": 7}, {"org_id": ["org-1"]}, {"sub": "a\nb"},
    {"sub": "x" * 300}, {"scope_id": {"admin": True}}, {"nbf": 4102444800},
])
def test_wrong_or_missing_claim(verifier, signer, change):
    assert _refused(verifier, signer.issue(**change)) == "user_pass_invalid"


def test_pass_valid_for_too_long(verifier, signer):
    assert _refused(verifier, signer.issue(ttl=30 * 86400)) == "user_pass_invalid"


def _unsigned(claims, alg="none") -> str:
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()
    return f"{part({'alg': alg, 'typ': 'JWT'})}.{part(claims)}."


@pytest.mark.parametrize("alg", ["none", "None", "NONE", "ES256"])
def test_unsigned_pass(verifier, signer, alg):
    assert _refused(verifier, _unsigned(signer.claims(), alg)) == "user_pass_invalid"


def test_public_key_used_as_a_shared_secret(verifier, signer):
    """The classic HS256 trick: sign with the public key, which anyone may know."""
    import hashlib
    import hmac

    head, body, _ = _unsigned(signer.claims(), "HS256").split(".")
    mac = hmac.new(signer.pem.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    forged = f"{head}.{body}." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    assert _refused(verifier, forged) == "user_pass_invalid"


def test_changed_payload(verifier, signer):
    head, _, signature = signer.issue("alice").split(".")
    body = _unsigned(signer.claims("bob")).split(".")[1]
    assert _refused(verifier, f"{head}.{body}.{signature}") == "user_pass_invalid"


def test_second_key_file_lets_the_portal_rotate_keys(tmp_path, signer):
    new = Signer()
    section = portal_section(tmp_path, signer)
    extra = tmp_path / "next.pem"
    extra.write_text(new.pem, encoding="utf-8")
    section["pass"]["public_key_files"].append(str(extra))
    verifier = PassVerifier(PortalConfig.parse(section).passes)
    assert verifier.verify(signer.issue("alice")).owner.user_id == "alice"
    assert verifier.verify(new.issue("bob")).owner.user_id == "bob"


def test_refusal_never_repeats_the_token(verifier, signer):
    token = signer.issue(aud="someone-else")
    with pytest.raises(PassError) as caught:
        verifier.verify(token)
    chain, error = [], caught.value
    while error is not None:
        chain.append(f"{error!r} {error}")
        error = error.__cause__ or error.__context__
    assert not any(part in text for text in chain for part in token.split("."))


def test_pass_object_does_not_give_up_its_token(verifier, signer):
    token = signer.issue()
    user_pass = verifier.verify(token)
    assert token not in f"{user_pass!r} {user_pass} {vars(user_pass) if hasattr(user_pass, '__dict__') else ''}"
    assert user_pass.reveal() == token
    with pytest.raises(TypeError):
        pickle.dumps(user_pass)
    with pytest.raises(TypeError):
        copy.deepcopy(user_pass)
    with pytest.raises(TypeError):
        json.dumps(user_pass)


def test_scrub_removes_the_token_and_its_parts(verifier, signer):
    token = signer.issue()
    user_pass = verifier.verify(token)
    head, body, signature = token.split(".")
    cleaned = user_pass.scrub(f"a {token} b Bearer {body}.{signature} c {signature} d")
    assert body not in cleaned and signature not in cleaned
    assert cleaned.startswith("a ") and cleaned.endswith(" d")


def test_wiped_pass_cannot_be_used(verifier, signer):
    user_pass = verifier.verify(signer.issue())
    user_pass.wipe()
    with pytest.raises(PassError):
        user_pass.reveal()


def test_expiry_is_read_from_the_clock(verifier, signer):
    user_pass = verifier.verify(signer.issue(ttl=60))
    assert not user_pass.expired(now=user_pass.expires_at - 1)
    assert user_pass.expired(now=user_pass.expires_at)
    assert jwt.__version__


def test_leeway_counts_for_the_whole_life_of_a_pass(tmp_path):
    signer = Signer()
    section = portal_section(tmp_path, signer)
    section["pass"]["leeway_seconds"] = 60
    checked = PassVerifier(PortalConfig.parse(section).passes).verify(signer.issue(ttl=-20))
    assert not checked.expired()
