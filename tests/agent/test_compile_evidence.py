"""Gateway snapshots for the procedure compiler, from real-shaped log lines."""
import json
from datetime import datetime

from agent.compile_evidence import gateway_snapshots

TOKEN = "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw0"
LOG = [
    "2026-12-19 17:30:43,719 INFO gateway.runner: Starting Janus Gateway...",
    "2026-12-19 17:30:50,192 INFO gateway.runner: ✓ telegram connected",
    "2026-12-19 17:30:50,300 INFO gateway.runner: ✓ api_server connected",
    f"2026-12-19 18:00:00,000 INFO httpx: POST https://api.telegram.org/bot1234567890:{TOKEN}/getUpdates",
    "2026-12-19 20:35:19,014 INFO gateway.runner: Gateway stopped (total teardown 0.65s)",
    "2026-12-19 20:35:38,951 INFO gateway.runner: Starting Janus Gateway...",
    "2026-12-19 20:35:42,419 INFO gateway.runner: ✓ telegram connected",
    "2026-12-19 20:35:43,699 INFO gateway.runner: Cron ticker started (interval=60s)",
]
DIAG = [
    {"ts": "2026-12-19T17:30:40+00:00", "tag": "gateway.start", "pid": 48269},
    {"ts": "2026-12-19T20:35:19.6+00:00", "tag": "asyncio.run.returned", "pid": 48269,
     "traceback": "File /secret/path"},
    {"ts": "2026-12-19T20:35:19.7+00:00", "tag": "atexit.hook", "pid": 48269},
    {"ts": "2026-12-19T20:35:30+00:00", "tag": "gateway.start", "pid": 94480},
]


def _home(tmp_path, log=LOG, diag=DIAG):
    logs = tmp_path / "logs"
    logs.mkdir(parents=True)
    (logs / "gateway.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    (logs / "gateway-exit-diag.log").write_text(
        "\n".join(json.dumps(d) for d in diag) + "\n", encoding="utf-8")
    return tmp_path


def _at(s):
    return datetime.fromisoformat(s["at"])


def test_snapshot_after_each_start_sees_that_run_only_up_to_its_moment(tmp_path):
    snaps = gateway_snapshots(_home(tmp_path))
    # one per start (2), one per "Gateway stopped" (1), one per clean exit (1)
    assert len(snaps) == 4
    for s in snaps:
        for ln in s["log_lines"]:
            assert datetime.strptime(ln[:19], "%Y-%m-%d %H:%M:%S") <= _at(s)
        for d in s["exit_diag"]:
            assert datetime.fromisoformat(d["ts"]).replace(tzinfo=None) <= _at(s)
    assert _at(snaps[0]) >= _at(snaps[-1])  # newest first


def test_clean_exit_record_gives_a_snapshot_with_live_pid(tmp_path):
    snaps = gateway_snapshots(_home(tmp_path))
    hung = [s for s in snaps if s["exit_diag"] and s["exit_diag"][-1]["tag"] == "asyncio.run.returned"]
    assert hung and hung[0]["processes"][0]["pid"] == 48269
    assert "gateway run" in hung[0]["processes"][0]["command"]
    assert "traceback" not in hung[0]["exit_diag"][-1]


def test_new_run_snapshot_has_new_pid_and_no_api(tmp_path):
    snaps = gateway_snapshots(_home(tmp_path))
    newest = snaps[0]
    assert newest["processes"][0]["pid"] == 94480 == newest["pidfile_pid"]
    assert newest["api_status"] is None          # this run never logged api_server
    first_run = [s for s in snaps if s["processes"] and s["processes"][0]["pid"] == 48269]
    assert first_run[-1]["api_status"] == 200


def test_bot_token_is_redacted(tmp_path):
    snaps = gateway_snapshots(_home(tmp_path))
    assert TOKEN not in json.dumps(snaps)


def test_missing_logs_give_no_snapshots(tmp_path):
    assert gateway_snapshots(tmp_path) == []


def test_cap_keeps_newest(tmp_path):
    assert len(gateway_snapshots(_home(tmp_path), max_snapshots=1)) == 1


def _as_json(line):
    ts, rest = line[:23], line[24:]
    level, rest = rest.split(" ", 1)
    logger, msg = rest.split(": ", 1)
    return json.dumps({"ts": ts, "level": level, "logger": logger, "message": msg}, ensure_ascii=False)


def test_json_log_format_gives_the_same_moments(tmp_path):
    text = gateway_snapshots(_home(tmp_path / "t"))
    js = gateway_snapshots(_home(tmp_path / "j", log=[_as_json(ln) for ln in LOG]))
    assert [s["at"] for s in js] == [s["at"] for s in text]
    assert all(_at(s).year == 2026 for s in js)
    assert [len(s["log_lines"]) for s in js] == [len(s["log_lines"]) for s in text]
