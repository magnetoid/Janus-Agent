"""What the wheel ships from evals/: task folders, but not their reference solutions."""
import runpy
import shutil
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _data_files(root: Path) -> list:
    captured = {}
    fake = types.ModuleType("setuptools")
    fake.setup = lambda **kw: captured.update(kw)
    saved = sys.modules.get("setuptools")
    sys.modules["setuptools"] = fake
    try:
        runpy.run_path(str(root / "setup.py"))
    finally:
        if saved is not None:
            sys.modules["setuptools"] = saved
        else:
            del sys.modules["setuptools"]
    return [f for _dest, files in captured["data_files"] for f in files]


def test_the_wheel_ships_tasks_without_their_solutions(tmp_path):
    shutil.copy(REPO / "setup.py", tmp_path / "setup.py")
    (tmp_path / "skills").mkdir()
    (tmp_path / "optional-skills").mkdir()
    task = tmp_path / "evals" / "tasks" / "t"
    for rel in ("task.yaml", "fixture/app.py", "grader/.grader/check.py",
                "solution/app.py", "solution.md"):
        (task / rel).parent.mkdir(parents=True, exist_ok=True)
        (task / rel).write_text("x", encoding="utf-8")

    shipped = {Path(f).as_posix() for f in _data_files(tmp_path)}

    assert shipped == {
        "evals/tasks/t/task.yaml",
        "evals/tasks/t/fixture/app.py",
        "evals/tasks/t/grader/.grader/check.py",
    }
