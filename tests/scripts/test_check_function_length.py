"""scripts/check_function_length.py: new functions stay short, and the list of
long ones from before the rule can only get shorter."""
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_function_length.py"


def _function(name, lines, indent=""):
    body = [f"{indent}    x = {i}" for i in range(lines - 1)]
    return "\n".join([f"{indent}def {name}():", *body]) + "\n"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "scripts").mkdir()

    class Repo:
        known = tmp_path / "scripts" / "long_functions.txt"

        def write(self, text, path="agent/a.py"):
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

        def allow(self, *names):
            self.known.write_text("# why\n" + "".join(f"{n}\n" for n in names), encoding="utf-8")

        def check(self, *options):
            done = subprocess.run(
                [sys.executable, str(SCRIPT), "--root", str(tmp_path), *options],
                capture_output=True, text=True, encoding="utf-8",
            )
            return done.returncode, done.stdout + done.stderr

    made = Repo()
    made.allow()
    return made


def test_function_at_the_limit_passes(repo):
    repo.write(_function("fits", 200))
    assert repo.check()[0] == 0


def test_longer_function_fails_and_is_named(repo):
    repo.write(_function("grew", 201))
    code, out = repo.check()
    assert code == 1
    assert "agent/a.py:1" in out and "grew" in out and "201" in out


@pytest.mark.parametrize("text, name", [
    ("class Box:\n" + _function("run", 201, "    "), "Box.run"),
    ("def outer():\n" + _function("inner", 201, "    "), "outer.inner"),
    ("if True:\n" + _function("late", 201, "    "), "late"),
    ("async " + _function("wait", 201), "wait"),
], ids=["method", "nested", "conditional", "async"])
def test_methods_and_nested_functions_are_checked_too(repo, text, name):
    repo.write(text)
    code, out = repo.check()
    assert code == 1
    assert f"agent/a.py::{name}" in out


def test_listed_function_may_stay_long(repo):
    repo.write(_function("old", 300))
    repo.allow("agent/a.py::old")
    assert repo.check()[0] == 0


@pytest.mark.parametrize("text", [_function("old", 10), "x = 1\n"], ids=["short", "gone"])
def test_entry_that_is_no_longer_needed_fails(repo, text):
    repo.write(text)
    repo.allow("agent/a.py::old")
    code, out = repo.check()
    assert code == 1
    assert "agent/a.py::old" in out and "--prune" in out


def test_prune_removes_old_entries_but_never_adds_one(repo):
    repo.write(_function("old", 300) + _function("new", 300))
    repo.allow("agent/a.py::gone", "agent/a.py::old")
    code, out = repo.check("--prune")
    assert code == 1 and "agent/a.py::new" in out
    assert repo.known.read_text(encoding="utf-8") == "# why\nagent/a.py::old\n"


def test_tests_and_other_folders_are_not_checked(repo):
    repo.write(_function("long_test", 300), "tests/test_a.py")
    repo.write(_function("long_skill", 300), "skills/s/run.py")
    assert repo.check()[0] == 0


def test_every_shipped_package_is_checked(repo):
    settings = tomllib.loads((SCRIPT.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = settings["tool"]["setuptools"]["packages"]["find"]["include"]
    packages = {pattern.split(".")[0] for pattern in patterns} - {"plugins"}
    for package in packages:
        repo.write(_function("long", 201), f"{package}/a.py")
    out = repo.check()[1]
    assert {package for package in packages if f"{package}/a.py::long" not in out} == set()


def test_this_repository_passes():
    done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stdout + done.stderr
