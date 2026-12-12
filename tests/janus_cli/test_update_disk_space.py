"""``janus update`` on a nearly full disk.

It copies the state database before it pulls. With no room for the copy, the
disk filled up, the pull then failed, and the install was left half updated.
"""
import sqlite3
import subprocess
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from janus_cli import main
from janus_cli.backup import create_quick_snapshot, list_quick_snapshots, quick_snapshot_size

GB = 1024 ** 3
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def update(monkeypatch):
    """Run the update with this much free space; returns the git commands it ran."""
    monkeypatch.setattr("janus_cli.backup.quick_snapshot_size", lambda _home=None: 2 * GB)
    commands, snapshots = [], []

    def run(cmd, **kwargs):
        joined = " ".join(map(str, cmd))
        commands.append(joined)
        out = "main\n" if "--abbrev-ref" in joined else "3\n" if "rev-list" in joined else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    def go(free, **flags):
        monkeypatch.setattr("shutil.disk_usage", lambda _path: Usage(100 * GB, 0, free))
        monkeypatch.setattr("janus_cli.backup.create_quick_snapshot",
                            lambda **kw: snapshots.append(kw) or "snap")
        with patch("subprocess.run", side_effect=run), patch("shutil.which", return_value=None):
            main.cmd_update(SimpleNamespace(**flags))

    return SimpleNamespace(go=go, commands=commands, snapshots=snapshots)


def _changed_something(commands):
    return [c for c in commands if any(w in c for w in (" stash", " pull", " reset", " checkout"))]


def test_update_stops_before_changing_anything_without_room_for_the_copy(update, capsys):
    with pytest.raises(SystemExit) as stopped:
        update.go(free=1 * GB)
    assert stopped.value.code == 1
    assert not _changed_something(update.commands) and not update.snapshots
    out = capsys.readouterr().out
    assert "1.0 GB" in out  # free
    assert "2.5 GB" in out  # needed
    assert "--no-backup" in out


def test_no_backup_goes_on_without_the_copy(update, capsys):
    update.go(free=1 * GB, no_backup=True)
    assert any(" pull" in c for c in update.commands)
    assert not update.snapshots
    assert "without" in capsys.readouterr().out


def test_no_backup_does_not_help_when_the_update_itself_has_no_room(update, capsys):
    with pytest.raises(SystemExit):
        update.go(free=GB // 10, no_backup=True)
    assert not _changed_something(update.commands)
    assert "--no-backup" not in capsys.readouterr().out.split("Not enough", 1)[1]


def test_with_room_the_copy_is_made_as_before(update):
    update.go(free=50 * GB, no_backup=True)
    assert update.snapshots and any(" pull" in c for c in update.commands)


def test_unknown_free_space_does_not_block_the_update(monkeypatch):
    def unknown(_path):
        raise OSError("not supported here")

    monkeypatch.setattr("shutil.disk_usage", unknown)
    assert main._check_update_disk_space(no_backup=False) is True


def test_a_failed_database_copy_leaves_the_last_good_snapshot(tmp_path, monkeypatch):
    (tmp_path / "state.db").write_bytes(b"")
    (tmp_path / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    good = create_quick_snapshot(label="good", janus_home=tmp_path, keep=1)

    def out_of_space(_src, dst):
        dst.write_bytes(b"half")
        return False

    monkeypatch.setattr("janus_cli.backup._safe_copy_db", out_of_space)
    assert create_quick_snapshot(label="bad", janus_home=tmp_path, keep=1) is None
    assert [s["id"] for s in list_quick_snapshots(janus_home=tmp_path)] == [good]
    assert [d.name for d in (tmp_path / "state-snapshots").iterdir()] == [good]


def test_snapshot_size_counts_files_and_folders_of_the_state(tmp_path):
    (tmp_path / "state.db").write_bytes(b"x" * 1000)
    (tmp_path / "pairing").mkdir()
    (tmp_path / "pairing" / "telegram.json").write_bytes(b"x" * 30)
    (tmp_path / "cache.bin").write_bytes(b"x" * 5000)  # not part of a snapshot
    assert quick_snapshot_size(tmp_path) == 1030


def test_snapshot_size_counts_database_pages_still_in_the_wal(tmp_path):
    """The copy holds them, though state.db itself has not grown yet."""
    db = sqlite3.connect(tmp_path / "state.db")
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE t (b BLOB)")
        db.execute("INSERT INTO t VALUES (zeroblob(2000000))")
        db.commit()
        assert (tmp_path / "state.db").stat().st_size < 100_000
        estimate = quick_snapshot_size(tmp_path)
        snap = create_quick_snapshot(janus_home=tmp_path)
        assert estimate >= (tmp_path / "state-snapshots" / snap / "state.db").stat().st_size
    finally:
        db.close()
