"""The ``portal:`` section of config.yaml.

Everything here fails closed: a section that is misspelled, misplaced or
incomplete is an error, never "off" and never a default.
"""

from __future__ import annotations

import ipaddress
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional
from urllib.parse import urlsplit

import yaml
from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

# Only algorithms where Janus holds a public key. No HMAC: whoever can check
# an HMAC can also make one.
_KEY_TYPES: dict[str, tuple[type, ...]] = {
    **dict.fromkeys(("RS256", "RS384", "RS512", "PS256", "PS384", "PS512"), (rsa.RSAPublicKey,)),
    **dict.fromkeys(("ES256", "ES384", "ES512"), (ec.EllipticCurvePublicKey,)),
    "EdDSA": (ed25519.Ed25519PublicKey, ed448.Ed448PublicKey),
}
_CURVES = {"ES256": "secp256r1", "ES384": "secp384r1", "ES512": "secp521r1"}
_MIN_RSA_BITS = 2048
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class PortalConfigError(ValueError):
    """Portal mode is asked for, but its settings cannot be used."""


@dataclass(frozen=True)
class ClaimNames:
    user_id: str = "sub"
    org_id: str = "org_id"
    token_id: str = "jti"
    scope_id: str = "scope_id"


@dataclass(frozen=True)
class PassSettings:
    issuer: str
    audience: str
    algorithms: tuple[str, ...]
    public_keys: tuple[Any, ...] = field(repr=False)
    claims: ClaimNames = ClaimNames()
    leeway_seconds: int = 0
    max_lifetime_seconds: int = 3600


@dataclass(frozen=True)
class McpSettings:
    url: str
    tools: tuple[str, ...]
    timeout_seconds: int = 60


@dataclass(frozen=True)
class LimitSettings:
    concurrent_runs_per_user: int = 2
    concurrent_runs_total: int = 20
    run_seconds: int = 300
    tokens_per_run: int = 200_000
    tokens_per_user_per_day: int = 1_000_000


@dataclass(frozen=True)
class PortalConfig:
    passes: PassSettings
    mcp: McpSettings
    limits: LimitSettings
    host: str = "127.0.0.1"
    port: int = 8642
    instructions: str = ""

    @classmethod
    def parse(cls, section: Any) -> "PortalConfig":
        reader = _Reader(section, "portal")
        reader.only("enabled", "host", "port", "instructions", "pass", "mcp", "limits")
        host = reader.text("host", default=cls.host)
        port = reader.number("port", default=cls.port, low=0, high=65535)
        instructions = reader.text("instructions", default="")
        passes = _parse_pass(reader.section("pass"))
        mcp = _parse_mcp(reader.section("mcp"))
        limits = _parse_limits(reader.section("limits", required=False))
        if reader.problems:
            raise PortalConfigError("portal settings: " + "; ".join(reader.problems))
        return cls(passes=passes, mcp=mcp, limits=limits, host=host, port=port, instructions=instructions)


class _Reader:
    """Reads one mapping and collects what is wrong with it."""

    def __init__(self, data: Any, where: str, problems: Optional[list[str]] = None) -> None:
        self.where = where
        self.problems = [] if problems is None else problems
        self.data: Mapping[str, Any] = data if isinstance(data, Mapping) else {}
        if not isinstance(data, Mapping):
            self.problems.append(f"{where} must be a mapping")

    def problem(self, key: str, text: str) -> None:
        self.problems.append(f"{self.where}.{key} {text}")

    def only(self, *known: str) -> None:
        for key in self.data:
            if key not in known:
                self.problem(str(key), "is not a known setting")

    def section(self, key: str, required: bool = True) -> "_Reader":
        value = self.data.get(key)
        if value is None and not required:
            value = {}
        if value is None:
            self.problem(key, "is missing")
            value = {}
        return _Reader(value, f"{self.where}.{key}", self.problems)

    def text(self, key: str, default: Optional[str] = None) -> str:
        value = self.data.get(key, default)
        if value is None:
            self.problem(key, "is missing")
            return ""
        if not isinstance(value, str) or (default is None and not value.strip()):
            self.problem(key, "must be a non-empty string")
            return ""
        return value.strip()

    def number(self, key: str, default: int, low: int = 1, high: int = 10**12) -> int:
        value = self.data.get(key, default)
        if type(value) is not int or not low <= value <= high:
            self.problem(key, f"must be a whole number from {low} to {high}")
            return default
        return value

    def texts(self, key: str) -> tuple[str, ...]:
        value = self.data.get(key)
        if value is None:
            self.problem(key, "is missing")
            return ()
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
            self.problem(key, "must be a list with at least one name")
            return ()
        if len(set(value)) != len(value):
            self.problem(key, "names something twice")
        return tuple(value)


def _parse_pass(reader: _Reader) -> PassSettings:
    reader.only("issuer", "audience", "algorithms", "public_key_files", "claims",
                "leeway_seconds", "max_lifetime_seconds")
    issuer, audience = reader.text("issuer"), reader.text("audience")
    algorithms = reader.texts("algorithms")
    for name in algorithms:
        if name not in _KEY_TYPES:
            reader.problem("algorithms", f"allows {name!r}; use one of {', '.join(_KEY_TYPES)}")
    keys = tuple(
        key for path in reader.texts("public_key_files")
        if (key := _load_key(reader, path, algorithms)) is not None
    )
    names = reader.section("claims", required=False)
    names.only("user_id", "org_id", "token_id", "scope_id")
    defaults = ClaimNames()
    claims = ClaimNames(**{
        key: names.text(key, default=getattr(defaults, key))
        for key in ("user_id", "org_id", "token_id", "scope_id")
    })
    chosen = (claims.user_id, claims.org_id, claims.token_id, claims.scope_id)
    if not all(chosen) or len(set(chosen)) != len(chosen):
        reader.problem("claims", "must give four different names")
    return PassSettings(
        issuer=issuer, audience=audience, algorithms=algorithms, public_keys=keys, claims=claims,
        leeway_seconds=reader.number("leeway_seconds", 0, low=0, high=60),
        max_lifetime_seconds=reader.number("max_lifetime_seconds", 3600, high=86_400),
    )


def _load_key(reader: _Reader, path: str, algorithms: tuple[str, ...]) -> Any:
    try:
        pem = Path(path).expanduser().read_bytes()
    except OSError:
        reader.problem("public_key_files", f"cannot read {path}")
        return None
    if b"PRIVATE KEY" in pem:
        reader.problem("public_key_files", f"{path} is a private key; Janus must only hold the public one")
        return None
    try:
        key = load_pem_public_key(pem)
    except Exception:
        reader.problem("public_key_files", f"{path} is not a PEM public key")
        return None
    if isinstance(key, rsa.RSAPublicKey) and key.key_size < _MIN_RSA_BITS:
        reader.problem("public_key_files", f"{path} is shorter than {_MIN_RSA_BITS} bits")
        return None
    if not any(_fits(key, name) for name in algorithms):
        reader.problem("public_key_files", f"{path} fits none of the allowed algorithms")
        return None
    return key


def _fits(key: Any, algorithm: str) -> bool:
    if not isinstance(key, _KEY_TYPES.get(algorithm, ())):
        return False
    curve = _CURVES.get(algorithm)
    return curve is None or key.curve.name == curve


def _parse_mcp(reader: _Reader) -> McpSettings:
    reader.only("url", "tools", "timeout_seconds")
    url = reader.text("url")
    if url and not _is_safe_url(url):
        reader.problem("url", "must be https (http only to this computer), without a user or password in it")
    tools = reader.texts("tools")
    for name in tools:
        if not _TOOL_NAME.fullmatch(name):
            reader.problem("tools", f"has {name!r}; list exact tool names")
    return McpSettings(url=url, tools=tools, timeout_seconds=reader.number("timeout_seconds", 60, high=600))


def _is_safe_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname or "", parts.port
    except ValueError:
        return False
    if not host or parts.username is not None or parts.password is not None or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and _is_loopback(host))


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _parse_limits(reader: _Reader) -> LimitSettings:
    defaults = LimitSettings()
    names = tuple(LimitSettings.__dataclass_fields__)
    reader.only(*names)
    return LimitSettings(**{name: reader.number(name, getattr(defaults, name)) for name in names})


_NAMES = frozenset({"portal", "portal_mode", "portal-mode", "portalmode", "portal.enabled"})
_SERVER_PARENTS = frozenset({"gateway", "platforms", "api_server", "extra"})
# The name as a key, in a file that cannot be parsed.
_MENTION = re.compile(r"(?:^|[{,\-])[ \t\ufeff]*(?:[?!]\S*[ \t]+)*['\"]?portal(?:[_-]?mode|\.enabled)?['\"]?\s*:",
                      re.IGNORECASE | re.MULTILINE)


def _is_name(key: Any) -> bool:
    return isinstance(key, str) and key.strip().casefold() in _NAMES


def _strays(data: Any, parents: tuple[str, ...] = ()) -> Iterator[str]:
    """Where a portal section stands in a place, or under a name, that is not read."""
    if isinstance(data, list):
        for item in data:
            yield from _strays(item, (*parents, "a list"))
    elif isinstance(data, Mapping):
        for key, value in data.items():
            path = (*parents, str(key))
            if _is_name(key) and path != ("portal",):
                # An MCP server may well be called "portal": elsewhere in the
                # file the section must also look like one.
                settings = value if isinstance(value, Mapping) else {"enabled": value}
                likely = _SERVER_PARENTS.issuperset(parents) or "pass" in settings or "mcp" in settings
                if likely and settings.get("enabled") is not False:
                    yield ".".join(path)
            yield from _strays(value, path)


def _repeated(node: Optional[yaml.Node], inside: bool = False) -> bool:
    """True when ``portal``, or a setting in it, is given twice. YAML itself
    keeps the last one without a word."""
    if isinstance(node, yaml.SequenceNode):
        return any(_repeated(item, inside) for item in node.value)
    if not isinstance(node, yaml.MappingNode):
        return False
    names = [str(key.value) for key, _ in node.value]
    if inside:
        return len(set(names)) != len(names) or any(_repeated(value, True) for _, value in node.value)
    ours = [value for key, value in node.value if _is_name(key.value)]
    return len(ours) > 1 or any(_repeated(value, True) for value in ours)


def _mentions(raw: bytes) -> Counter[str]:
    """The lines that may hold the portal key, whatever is wrong with the file."""
    text = raw.lstrip(b"\xff\xfe\xef\xbb\xbf").replace(b"\0", b"").decode("utf-8", "replace")
    text = re.sub(r"(?m)^[ \t]*#.*$", "", text)
    return Counter(text[text.rfind("\n", 0, found.end()) + 1:].partition("\n")[0].rstrip()
                   for found in _MENTION.finditer(text))


def _may_ask(path: Path, raw: bytes) -> bool:
    """Whether a file that cannot be parsed may ask for portal mode. The normal
    loaders go on with the last copy that parsed, so that copy counts too."""
    from janus_cli.config import _last_good_path

    known: Counter[str] = Counter()
    copy = _last_good_path(path)
    try:
        if copy.is_file() and copy != path:
            good = copy.read_bytes()
            yaml.safe_load(good.decode("utf-8"))
            if load_portal_config(copy) is not None:
                return True
            known = _mentions(good)  # harmless there, such as an MCP server's name
    except PortalConfigError:
        return True
    except Exception:
        pass  # no usable copy: only this file can tell
    return bool(_mentions(raw) - known)


def load_portal_config(path: Optional[Path] = None) -> Optional[PortalConfig]:
    """The portal settings, or None when portal mode is off.

    Raises PortalConfigError when the file asks for portal mode, or may be
    asking for it, and cannot be followed. The normal config loaders fall back
    to defaults on a broken file; here that would start the full agent, with
    every tool, in place of the locked one.
    """
    if path is None:
        from janus_cli.config import get_config_path
        path = get_config_path()
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PortalConfigError(f"cannot read {path}: {type(exc).__name__}") from None
    try:
        text = raw.decode("utf-8")
        data = yaml.safe_load(text)
        repeated = _repeated(yaml.compose(text, Loader=yaml.SafeLoader))
    except Exception:  # as wide as the normal loaders: an impossible date is a ValueError
        if _may_ask(Path(path), raw):
            raise PortalConfigError(f"{path} cannot be read as YAML in UTF-8, and it or its last good copy "
                                    "may ask for portal mode") from None
        return None
    if repeated:
        raise PortalConfigError(f"{path} gives the portal section, or a setting in it, twice")
    strays = list(_strays(data))
    if strays:
        raise PortalConfigError(f"found {strays[0]}; the section must be called portal, at the top level of {path}")
    if not isinstance(data, Mapping):
        return None
    section = data.get("portal")
    if section is None:
        if "portal" in data and not {"enabled", "pass", "mcp", "limits"}.isdisjoint(data):
            raise PortalConfigError(f"the settings under portal: must be indented in {path}")
        return None
    if not isinstance(section, Mapping) or type(section.get("enabled")) is not bool:
        raise PortalConfigError("portal.enabled must be true or false")
    return PortalConfig.parse(section) if section["enabled"] else None
