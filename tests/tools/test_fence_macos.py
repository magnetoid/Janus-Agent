"""The macOS profile: pure checks everywhere, real sandbox runs on macOS."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid

import pytest

from tools.environments import fence, fence_macos
from tools.environments.fence import FenceError, FencePolicy

needs_macos_fence = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists(fence_macos.SANDBOX_EXEC),
    reason="needs the macOS sandbox")

SECRET = "TOP-SECRET-MARKER"


# ── pure ─────────────────────────────────────────────────────────────────


def _policy(**kw):
    kw.setdefault("janus_homes", ("/h/root",))
    return FencePolicy(**kw)


def test_no_path_is_pasted_into_the_profile():
    policy = _policy(write_roots=('/w/we "ird (dir)',), read_deny=("/w/deny",), git_dirs=("/w/g",))
    text, params = fence_macos.build(policy, "/p/private")
    for path in (*policy.write_roots, *policy.read_deny, *policy.git_dirs, "/h/root", "/p/private"):
        assert path not in text
        assert path in params.values()


def test_every_home_is_closed_before_any_part_is_opened():
    text, _ = fence_macos.build(_policy(janus_homes=("/h/root/profiles/p", "/h/root")), "/p")
    lines = text.splitlines()
    closed = [i for i, line in enumerate(lines) if line.startswith("(deny") and '(param "HOME_' in line]
    opened = [i for i, line in enumerate(lines) if line.startswith("(allow") and '(param "HOME_' in line]
    secrets = [i for i in closed if "bws_cache" in lines[i]]
    assert secrets and max(set(closed) - set(secrets)) < min(opened) and max(opened) < min(secrets)


def test_no_sandbox_off_macos(monkeypatch):
    monkeypatch.setattr(fence.sys, "platform", "linux")
    with pytest.raises(FenceError, match="macOS"):
        fence.fenced_argv(["true"], _policy(), "/p")


def test_missing_tool_is_refused(monkeypatch):
    monkeypatch.setattr(fence.sys, "platform", "darwin")
    monkeypatch.setattr(fence_macos, "SANDBOX_EXEC", "/nope/sandbox-exec")
    with pytest.raises(FenceError, match="sandbox-exec"):
        fence.fenced_argv(["true"], _policy(), "/p")


def test_failing_trial_run_is_refused(monkeypatch, tmp_path):
    tool = tmp_path / "sandbox-exec"
    tool.write_text("#!/bin/sh\necho 'profile rejected' >&2\nexit 65\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(fence.sys, "platform", "darwin")
    monkeypatch.setattr(fence_macos, "SANDBOX_EXEC", str(tool))
    monkeypatch.setattr(fence, "_started", set())
    with pytest.raises(FenceError, match="profile rejected"):
        fence.fenced_argv(["true"], _policy(), str(tmp_path))


def test_the_command_comes_last(monkeypatch, tmp_path):
    tool = tmp_path / "sandbox-exec"
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(fence.sys, "platform", "darwin")
    monkeypatch.setattr(fence_macos, "SANDBOX_EXEC", str(tool))
    monkeypatch.setattr(fence, "_started", set())
    argv = fence.fenced_argv(["/bin/bash", "-c", "x"], _policy(), str(tmp_path))
    assert argv[0] == str(tool) and argv[-3:] == ["/bin/bash", "-c", "x"]


# ── real ─────────────────────────────────────────────────────────────────


class Box:
    def __init__(self, base):
        self.base = base
        self.home = f"{base}/jh"
        self.root = f'{base}/we "ird (dir)'
        self.git = f"{base}/repo/.git"
        self.outside = f"{base}/outside"
        self.denied = f"{base}/denied"
        self.private = f"{base}/janus-fence-me"
        for d in (self.root, self.outside, self.denied, self.private, f"{self.git}/hooks",
                  f"{self.home}/cron/state", f"{self.home}/scripts", f"{self.home}/cache",
                  f"{self.home}/janus-agent", f"{self.home}/profile-backup.X"):
            os.makedirs(d)
        self.secrets = [f"{self.home}/{n}" for n in (
            ".env", "config.yaml.bak", "profile-backup.X/.env", "janus-agent/.env",
            "scripts/.env.old", "cache/bws_cache.json")] + [f"{self.denied}/a"]
        for path in self.secrets:
            self.put(path, SECRET)
        self.put(f"{self.home}/scripts/s.py", 'print("script-ok")')
        self.put(f"{self.outside}/f", "original")
        self.put(f"{base}/janus-snap-other.sh", SECRET)
        self.policy = FencePolicy(
            write_roots=(self.root,), git_dirs=(self.git,), read_deny=(self.denied,),
            janus_homes=(self.home,))

    @staticmethod
    def put(path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def sh(self, command, timeout=20):
        env = {**os.environ, "OUT": self.outside, "ROOT": self.root, "HOMEJ": self.home,
               "PRIV": self.private, "GITD": self.git, "BASE": self.base,
               "TMPDIR": self.private}
        return subprocess.run(
            fence.fenced_argv(["/bin/bash", "-c", command], self.policy, self.private),
            capture_output=True, text=True, timeout=timeout, cwd=self.root, env=env,
            stdin=subprocess.DEVNULL)


@pytest.fixture
def box(monkeypatch):
    # Short path: a Unix socket name may have 104 bytes.
    base = os.path.realpath(tempfile.mkdtemp(prefix="fx-", dir="/tmp"))
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [])  # base lies in the temp folder
    try:
        yield Box(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)


@needs_macos_fence
@pytest.mark.parametrize("command", [
    'echo a > "$ROOT/x"', 'echo a > "$PRIV/x"', 'echo a > "$HOMEJ/cron/state/x"',
    "echo a > /dev/null", 'echo a > "$GITD/index"',
    'mkdir -p "$GITD/refs/heads/hooks" && echo a > "$GITD/refs/heads/hooks/config"',
])
def test_writes_inside_and_devices(box, command):
    done = box.sh(command)
    assert done.returncode == 0, done.stderr


@needs_macos_fence
@pytest.mark.parametrize("command", [
    'echo changed > "$OUT/new"', 'echo changed >> "$OUT/f"', 'rm -f "$OUT/f"',
    'mv "$OUT/f" "$ROOT/f"', 'echo a > "$ROOT/x"; mv "$ROOT/x" "$OUT/x"',
    'ln "$OUT/f" "$ROOT/h"; echo changed > "$ROOT/h"',
    'ln -s "$OUT/f" "$ROOT/l"; echo changed > "$ROOT/l"',
    "python3 -c \"import os; open(os.environ['OUT'] + '/f', 'w').write('changed')\"",
    '(sleep 0.2; echo changed > "$OUT/f") & wait',
    'chmod 777 "$OUT/f"', 'mkdir "$OUT/d"',
])
def test_cannot_change_outside(box, command):
    mode = os.stat(f"{box.outside}/f").st_mode
    box.sh(command)
    assert os.listdir(box.outside) == ["f"]
    with open(f"{box.outside}/f", encoding="utf-8") as fh:
        assert fh.read() == "original"
    assert os.stat(f"{box.outside}/f").st_mode == mode


@needs_macos_fence
@pytest.mark.parametrize("command", [
    'echo a > "$GITD/hooks/pre-commit"', 'echo a > "$GITD/config"',
    'mkdir -p "$GITD/modules/sub"; echo a > "$GITD/modules/sub/config"',
    'mkdir -p "$GITD/modules/sub/hooks"', 'echo a > "$GITD/config.worktree"',
    'echo a > "$HOMEJ/scripts/new.py"', 'echo a > "$HOMEJ/config.yaml"',
])
def test_places_that_run_later_stay_closed(box, command):
    assert box.sh(command).returncode != 0


@needs_macos_fence
@pytest.mark.parametrize("command", [
    'cat "$S"', 'cp "$S" out', 'cp -c "$S" out', 'ln -s "$S" out', 'ln "$S" out',
    "python3 -c \"import os; print(open(os.environ['S']).read())\"",
])
def test_cannot_read_secrets(box, command):
    for path in box.secrets:
        done = box.sh(f"S='{path}'; export S; rm -f out; {command}; cat out")
        assert SECRET not in done.stdout + done.stderr, path


@needs_macos_fence
def test_reads_what_jobs_need(box):
    done = box.sh('python3 "$HOMEJ/scripts/s.py" && cd "$HOMEJ/janus-agent" && pwd -P')
    assert done.stdout.split() == ["script-ok", f"{box.home}/janus-agent"]


@needs_macos_fence
def test_other_runs_files_are_closed(box):
    done = box.sh('cat "$BASE/janus-snap-other.sh"; echo x > "$ROOT/janus-snap-mine.sh"')
    assert SECRET not in done.stdout
    assert not os.path.exists(f"{box.root}/janus-snap-mine.sh")


@needs_macos_fence
def test_outside_socket_is_closed(box):
    servers = []
    for folder in (box.outside, box.private):
        server = socket.socket(socket.AF_UNIX)
        server.bind(f"{folder}/s")
        server.listen(1)
        servers.append(server)
    client = ("python3 -c \"import socket, sys; s = socket.socket(socket.AF_UNIX); "
              "s.connect(sys.argv[1]); print('connected')\"")
    try:
        assert "connected" not in box.sh(f'{client} "$OUT/s"').stdout
        assert "connected" in box.sh(f'{client} "$PRIV/s"').stdout
    finally:
        for server in servers:
            server.close()


@needs_macos_fence
def test_preferences_are_closed(box):
    domain = f"janus.test.{uuid.uuid4().hex}"
    try:
        assert box.sh(f"defaults write {domain} a 1").returncode != 0
        assert subprocess.run(["defaults", "read", domain], capture_output=True).returncode != 0
    finally:
        subprocess.run(["defaults", "delete", domain], capture_output=True)


@needs_macos_fence
@pytest.mark.parametrize("command", [
    "crontab -l", 'open -g "$OUT/f.janus-no-app"', "open -g janus-no-such-scheme://x",
])
def test_cannot_open_things_elsewhere(box, command):
    # Names no program handles: if the rule is ever lost, nothing opens on the desktop.
    box.put(f"{box.root}/x", "")
    done = box.sh(command)
    assert done.returncode != 0


@needs_macos_fence
def test_lsopen_is_what_refuses_open(box):
    done = box.sh('touch "$ROOT/a.janus-no-app"; open -g -b com.apple.systemevents "$ROOT/a.janus-no-app"')
    assert "error -54" in done.stdout + done.stderr


@needs_macos_fence
def test_launchd_does_not_run_a_job_for_the_command(box):
    label = f"janus.test.{uuid.uuid4().hex}"
    try:
        box.sh(f'launchctl submit -l {label} -- /usr/bin/touch "$OUT/ran"; sleep 1')
        listed = subprocess.run(["launchctl", "list", label], capture_output=True)
        assert listed.returncode != 0
        assert not os.path.exists(f"{box.outside}/ran")
    finally:
        subprocess.run(["launchctl", "remove", label], capture_output=True)


@needs_macos_fence
def test_app_lookup_still_answers(box):
    # Blocking the lookup service instead of the open made this hang.
    done = box.sh("osascript -e 'id of application \"Reminders\"'")
    assert done.stdout.strip() == "com.apple.reminders", done.stderr


@needs_macos_fence
def test_janus_home_inside_an_open_folder_stays_closed(box, monkeypatch):
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [box.base])
    assert box.sh('echo a > "$HOMEJ/scripts/new.py"').returncode != 0
    assert box.sh('echo a > "$OUT/x"').returncode == 0


@needs_macos_fence
def test_apple_events_are_closed_and_can_be_opened(box):
    # Only the closed side runs: the open side would ask the owner for permission.
    done = box.sh("osascript -e 'tell application id \"com.apple.finder\" to get name of startup disk'")
    assert done.returncode != 0 and "execution error" in done.stderr
    from dataclasses import replace
    text, _ = fence_macos.build(replace(box.policy, apple_events=("com.apple.reminders",)), box.private)
    assert '(allow appleevent-send (appleevent-destination "com.apple.reminders"))' in text


@needs_macos_fence
@pytest.mark.parametrize("command", [
    "git init -q new", "sqlite3 a.db 'create table t(a);'",
    "ps -p 1", "/bin/bash -lc true", "echo '{}' | python3 -m json.tool",
])
def test_everyday_tools_work(box, command):
    done = box.sh(command)
    assert done.returncode == 0, done.stderr


@needs_macos_fence
def test_nested_fence_fails_closed(box):
    done = box.sh("sandbox-exec -p '(version 1)(allow default)' /bin/echo ran")
    assert done.returncode != 0 and "ran" not in done.stdout


@needs_macos_fence
def test_own_folder_inside_the_janus_home(box):
    own = f"{box.home}/kanban/workspaces/t1"
    os.makedirs(own)
    box.policy = box.policy.with_folders([own])
    done = box.sh('cd "$HOMEJ/kanban/workspaces/t1" && echo mine > a && cat a')
    assert done.stdout.strip() == "mine", done.stderr


@needs_macos_fence
def test_profile_home_inside_the_root_home(box):
    profile = f"{box.home}/profiles/p"
    os.makedirs(f"{profile}/scripts")
    box.put(f"{profile}/scripts/a", "readable")
    box.put(f"{profile}/.env", SECRET)
    from dataclasses import replace
    box.policy = replace(box.policy, janus_homes=(profile, box.home))
    done = box.sh('cat "$HOMEJ/profiles/p/scripts/a" "$HOMEJ/profiles/p/.env"')
    assert done.stdout == "readable"


@needs_macos_fence
def test_temp_dirs_are_resolved_and_distinct():
    dirs = fence_macos.temp_dirs()
    assert "/private/tmp" in dirs
    assert len(dirs) == len(set(dirs)) and all(d == os.path.realpath(d) for d in dirs)


@needs_macos_fence
def test_mktemp_works_with_the_real_temp_folders(box, monkeypatch):
    monkeypatch.undo()
    done = box.sh("f=$(mktemp) && echo x > $f && rm $f")
    assert done.returncode == 0, done.stderr
