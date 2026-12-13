"""Two gateways must not run on the same IRC or LINE identity.

Uses the real lock file, because the adapters once ignored its answer."""
import hashlib
import json
import subprocess
import sys

import pytest

from gateway import status
from gateway.config import PlatformConfig
from tests.gateway._plugin_adapter_loader import load_plugin_adapter

ADAPTERS = {
    "irc": ("IRCAdapter", {"server": "localhost", "port": 6667, "nickname": "bot", "channel": "#c", "use_tls": False},
            "localhost:bot"),
    "line": ("LineAdapter", {"channel_access_token": "tok", "channel_secret": "sec", "port": 0},
             hashlib.sha256(b"tok").hexdigest()[:16]),
}


@pytest.fixture
def other_gateway(tmp_path, monkeypatch):
    """Gives a lock to another live process; returns the lock's file."""
    monkeypatch.setenv("JANUS_GATEWAY_LOCK_DIR", str(tmp_path))
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(status, "_looks_like_gateway_process", lambda pid: pid == process.pid)

    def take(scope, identity):
        assert status.acquire_scoped_lock(scope, identity)[0]
        path = status._get_scope_lock_path(scope, identity)
        record = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**record, "pid": process.pid, "start_time": None}), encoding="utf-8")
        return path

    yield take
    process.kill()
    process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", list(ADAPTERS))
async def test_identity_used_by_another_gateway_is_refused(platform, other_gateway, monkeypatch):
    module = load_plugin_adapter(platform)
    class_name, extra, identity = ADAPTERS[platform]
    lock = other_gateway(platform, identity)
    before = lock.read_text(encoding="utf-8")

    def went_on(*args, **kwargs):
        raise OSError("connected although the identity is in use")

    monkeypatch.setattr(module.asyncio, "open_connection", went_on)
    if platform == "line":
        monkeypatch.setattr(module, "_LineClient", went_on)

    adapter = getattr(module, class_name)(PlatformConfig(enabled=True, extra=extra))
    assert await adapter.connect() is False
    assert adapter.fatal_error_code == "lock_conflict"
    await adapter.disconnect()
    assert lock.read_text(encoding="utf-8") == before
