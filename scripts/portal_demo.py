#!/usr/bin/env python3
"""Two people ask portal mode the same question and get different answers.

Starts the real ``janus gateway run`` in a temporary profile, next to a fake
portal and a scripted model on this machine. Nothing leaves the computer and
no paid model is called.

    python scripts/portal_demo.py
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.gateway._portal_fakes import FakeWorld  # noqa: E402
from tests.gateway._portal_helpers import API_KEY, Signer, portal_section  # noqa: E402

QUESTION = "What are my orders?"


def scripted_model(messages: list, tools: list) -> Any:
    """Looks up the orders, then repeats what the portal said."""
    if messages[-1]["role"] != "tool":
        return [("list_orders", {})]
    found = [line for line in messages[-1]["content"].splitlines() if line.startswith("order ")]
    return f"Your orders: {' '.join(found)}"


def run_demo(folder: Path, say: Callable[[str], None] = print,
             stop_with: int = signal.SIGTERM) -> dict[str, Any]:
    signer = Signer()
    home = folder / "home"
    home.mkdir()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with FakeWorld(signer, scripted_model) as world:
        (home / "config.yaml").write_text(yaml.safe_dump({
            "portal": portal_section(folder, signer, port=port, mcp={
                "url": f"{world.url}/mcp", "tools": ["list_orders", "cancel_order"]}),
            "model": {"default": "test-model", "provider": "custom", "base_url": f"{world.url}/v1",
                      "api_key": "model-key-123456", "context_length": 200_000},
        }), encoding="utf-8")
        env = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "SYSTEMROOT", "LANG") if name in os.environ}
        env |= {"JANUS_HOME": str(home), "API_SERVER_KEY": API_KEY, "PYTHONPATH": str(ROOT)}
        with open(folder / "output.txt", "w", encoding="utf-8") as output:
            process = subprocess.Popen([sys.executable, "-m", "janus_cli.main", "gateway", "run"],
                                       cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL)
            try:
                url = f"http://127.0.0.1:{port}"
                _wait(url, process, folder / "output.txt")
                passes = {user: signer.issue(user) for user in ("alice", "bob")}

                def ask(user: Optional[str], method: str, path: str, body: Any = None) -> httpx.Response:
                    headers = {"Authorization": f"Bearer {API_KEY}"}
                    if user:
                        headers["X-Janus-User-Pass"] = passes[user]
                    return httpx.request(method, url + path, json=body, headers=headers, timeout=60, trust_env=False)

                answers, sessions = {}, {}
                for user in passes:
                    session = ask(user, "POST", "/api/sessions", {}).json()
                    sessions[user] = session.get("id") or session["session"]["id"]
                    reply = ask(user, "POST", f"/api/sessions/{sessions[user]}/chat", {"message": QUESTION})
                    answers[user] = reply.json()["message"]["content"]
                    say(f"{user} asks: {QUESTION}\n  {reply.status_code} {answers[user]}\n")
                foreign = ask("bob", "GET", f"/api/sessions/{sessions['alice']}").status_code
                say(f"bob opens alice's session: {foreign}")
                no_pass = ask(None, "GET", "/api/sessions").status_code
                say(f"API key without a user pass: {no_pass}")
                malformed = _send_raw(port, f"GET /api/sessions HTTP/1.1\r\nHost: x\r\n"
                                            f"X-Janus-User-Pass: {passes['alice']}\x01\r\n\r\n")
                state = _state(home)
            finally:
                process.send_signal(stop_with)
                try:
                    process.wait(20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        files = {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        leaked = [name for name, data in files.items()
                  for token in passes.values() if token.split(".")[2].encode() in data]
        say(f"files that hold a pass: {leaked or 'none'}\n\naudit log:")
        audit = (home / "logs" / "portal-audit.jsonl").read_text(encoding="utf-8")
        say(audit)
        return {"answers": answers, "foreign": foreign, "no_pass": no_pass, "leaked": leaked, "audit": audit,
                "files": files, "exit_code": process.returncode, "malformed": malformed,
                "state_while_serving": state, "state_after": _state(home), "calls": world.calls(),
                "model_requests": world.model_requests, "passes": passes}


def _send_raw(port: int, text: str) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(text.encode())
        return b"".join(iter(lambda: connection.recv(4096), b""))


def _state(home: Path) -> Any:
    path = home / "gateway_state.json"
    return json.loads(path.read_text(encoding="utf-8")).get("gateway_state") if path.exists() else None


def _wait(url: str, process: subprocess.Popen, output: Path) -> None:
    for _ in range(300):
        try:
            httpx.get(f"{url}/health", timeout=1, trust_env=False)
            return
        except httpx.HTTPError:
            if process.poll() is not None:
                break
            time.sleep(0.1)
    raise RuntimeError(f"the server did not start:\n{output.read_text(encoding='utf-8')[-3000:]}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        run_demo(Path(temporary))
