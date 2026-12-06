from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from setuptools import setup


REPO_ROOT = Path(__file__).parent.resolve()


# A task folder's reference solution (``solution/`` and ``solution.md`` beside
# its ``task.yaml``) stays out of the wheel, so a pip install doesn't put it
# where an agent under test could stumble on it. A git checkout still has it
# (the tests need it); the eval worker is not a sandbox either way.
_SOLUTION_NAMES = {"solution", "solution.md"}


def _is_task_solution(path: Path, root: Path) -> bool:
    for parent in path.parents:
        if parent == root:
            return False
        if (parent / "task.yaml").is_file():
            return path.relative_to(parent).parts[0] in _SOLUTION_NAMES
    return False


def _data_file_tree(root_name: str) -> list[tuple[str, list[str]]]:
    root = REPO_ROOT / root_name
    grouped: defaultdict[str, list[str]] = defaultdict(list)
    for path in sorted(root.rglob("*")):
        if not path.is_file() or _is_task_solution(path, root):
            continue
        rel_path = path.relative_to(REPO_ROOT)
        grouped[str(rel_path.parent)].append(str(rel_path))
    return sorted(grouped.items())


setup(
    data_files=[
        *_data_file_tree("skills"),
        *_data_file_tree("optional-skills"),
        *_data_file_tree("evals"),
    ]
)
