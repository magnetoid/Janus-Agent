"""scripts/check_type_errors.py: files that pass the type check must keep
passing, and the list of files that do not can only get shorter."""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_type_errors.py"
ERROR = "{}:3:5: error[invalid-argument-type] Argument is incorrect: Expected `Path`, found `str`"


@pytest.fixture
def repo(tmp_path):
    class Repo:
        known = tmp_path / "scripts" / "type_errors.txt"

        def allow(self, *files):
            self.known.parent.mkdir(exist_ok=True)
            self.known.write_text("# why\n" + "".join(f"{f}\n" for f in files), encoding="utf-8")

        def check(self, *report, options=(), end="Found 1 diagnostic"):
            output = tmp_path / "ty.txt"
            output.write_text("\n".join([*report, end]) + "\n", encoding="utf-8")
            done = subprocess.run(
                [sys.executable, str(SCRIPT), str(output), "--root", str(tmp_path), *options],
                capture_output=True, text=True, encoding="utf-8",
            )
            return done.returncode, done.stdout + done.stderr

    made = Repo()
    made.allow()
    return made


def test_no_errors_passes(repo):
    assert repo.check(end="All checks passed!")[0] == 0


def test_error_in_a_file_that_passed_fails_and_is_shown(repo):
    code, out = repo.check(ERROR.format("agent/a.py"))
    assert code == 1
    assert ERROR.format("agent/a.py") in out


def test_listed_file_may_have_errors_but_its_neighbour_may_not(repo):
    repo.allow("agent/old.py")
    assert repo.check(ERROR.format("agent/old.py"))[0] == 0
    code, out = repo.check(ERROR.format("agent/old.py"), ERROR.format("agent/new.py"))
    assert code == 1
    assert "agent/new.py:3:5" in out and "agent/old.py:3:5" not in out


def test_warning_does_not_fail(repo):
    assert repo.check("agent/a.py:3:5: warning[unknown-argument] Argument `x` does not match")[0] == 0


def test_listed_file_without_errors_fails_until_it_is_removed(repo):
    repo.allow("agent/fixed.py", "agent/old.py")
    code, out = repo.check(ERROR.format("agent/old.py"))
    assert code == 1
    assert "agent/fixed.py" in out and "--prune" in out

    assert repo.check(ERROR.format("agent/old.py"), options=["--prune"])[0] == 0
    assert repo.known.read_text(encoding="utf-8") == "# why\nagent/old.py\n"


def test_prune_never_adds_a_file(repo):
    code, out = repo.check(ERROR.format("agent/new.py"), options=["--prune"])
    assert code == 1 and "agent/new.py" in out
    assert "agent/new.py" not in repo.known.read_text(encoding="utf-8")


MISSING = "agent/a.py:1:8: error[unresolved-import] Cannot resolve imported module `{}`"


def test_optional_package_that_is_not_installed_is_no_error(repo):
    assert repo.check(MISSING.format("boto3"), MISSING.format("botocore.config"))[0] == 0


@pytest.mark.parametrize("line", [
    MISSING.format("agent.gone"),
    MISSING.format("utils"),
    "agent/a.py:1:8: error[unresolved-import] Module `agent.config` has no member `gone`",
], ids=["module", "top-level file", "member"])
def test_wrong_import_of_our_own_code_is_an_error(repo, line):
    root = repo.known.parents[1]
    (root / "agent").mkdir()
    (root / "utils.py").write_text("", encoding="utf-8")
    code, out = repo.check(line)
    assert code == 1 and line in out


@pytest.mark.parametrize("report", [
    ([], ""),
    ([ERROR.format("agent/old.py"), "thread panicked at src/lib.rs"], "Found 1 diagnostic"),
], ids=["empty", "panic"])
def test_incomplete_output_is_not_taken_for_a_clean_result(repo, report):
    """Pruning on it would empty the list."""
    repo.allow("agent/old.py", "agent/other.py")
    lines, end = report
    assert repo.check(*lines, end=end, options=["--prune"])[0] not in (0, 1)
    assert "agent/other.py" in repo.known.read_text(encoding="utf-8")


def test_the_list_names_only_files_that_exist():
    root = SCRIPT.parents[1]
    listed = [
        line for line in (root / "scripts" / "type_errors.txt").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    assert [f for f in listed if not (root / f).is_file()] == []
    assert listed == sorted(set(listed))
