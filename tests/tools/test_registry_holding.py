"""``ToolRegistry.holding``: tool changes open conversations need not follow."""

import threading

from tools.registry import ToolRegistry


def _add(registry, name):
    registry.register(name=name, toolset="t", schema={"name": name}, handler=lambda args: "")


def test_held_changes_move_only_the_registrys_own_generation():
    registry = ToolRegistry()
    _add(registry, "a")
    seen, own = registry.agent_generation, registry._generation

    with registry.holding():
        _add(registry, "b")
        registry.deregister("a")

    assert registry.agent_generation == seen
    assert registry._generation > own


def test_a_change_from_elsewhere_still_counts_meanwhile():
    registry = ToolRegistry()
    seen = registry.agent_generation

    with registry.holding():
        other = threading.Thread(target=_add, args=(registry, "from_mcp"))
        other.start()
        other.join()
    assert registry.agent_generation > seen

    seen = registry.agent_generation
    _add(registry, "later")
    assert registry.agent_generation > seen


def test_held_since_names_only_later_held_toolsets():
    registry = ToolRegistry()
    start = registry.generation
    _add(registry, "not_held")
    assert registry.held_since(start) == set()

    with registry.holding():
        _add(registry, "b")
        assert registry.held_since(start) == {"t"}
    assert registry.held_since(registry.generation) == set()
