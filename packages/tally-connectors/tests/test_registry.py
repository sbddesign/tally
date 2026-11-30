"""Connector registry: built-ins load once, safely, however lookups are interleaved."""

import sys
import threading

import pytest
from tally_connectors import registry

KINDS = ("bitcoin", "filedrop", "simplefin", "strike")


@pytest.fixture
def fresh_registry(monkeypatch):
    """A process that has imported nothing yet: empty registry, and the connector modules evicted so that
    importing them registers again (monkeypatch puts the originals back afterwards)."""
    monkeypatch.setattr(registry, "_REGISTRY", {})
    monkeypatch.setattr(registry, "_BUILTIN_LOADED", False)
    names = [m for m in sys.modules if any(m.startswith(f"tally_connectors.{k}") for k in KINDS)]
    # Re-importing rebinds each module on its parent package, which sys.modules alone doesn't undo. Without this,
    # a later patch by dotted path ("tally_connectors.strike.connector.dt") lands on the re-imported copy.
    for name in names:
        parent, _, child = name.rpartition(".")
        monkeypatch.setattr(sys.modules[parent], child, sys.modules[name], raising=False)
    for name in names:
        monkeypatch.delitem(sys.modules, name)
    return registry


def test_direct_import_of_one_kind_does_not_hide_the_others(fresh_registry):
    from tally_connectors.simplefin import connector as sf  # noqa: F401  (registers only simplefin)

    assert list(registry._REGISTRY) == ["simplefin"]
    assert registry.get_connector_class("filedrop").kind == "filedrop"
    assert registry.known_kinds() == list(KINDS)


def test_concurrent_first_lookups_all_succeed(fresh_registry):
    errors: list[BaseException] = []
    start = threading.Barrier(16)

    def lookup(kind: str):
        try:
            start.wait()
            assert registry.get_connector_class(kind).kind == kind
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [
        threading.Thread(target=lookup, args=(k,)) for k in ("filedrop", "simplefin", "strike") * 5 + ("strike",)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_flag_flips_only_after_every_import(fresh_registry, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def boom(name, globals=None, locals=None, fromlist=(), level=0):
        # the loader says `from .strike import connector`: name "strike", level 1
        if (level and name.startswith("strike")) or name.startswith("tally_connectors.strike"):
            raise ImportError("strike unavailable")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", boom)
    with pytest.raises(ImportError):
        registry.get_connector_class("filedrop")
    monkeypatch.setattr(builtins, "__import__", real_import)
    assert registry._BUILTIN_LOADED is False
    assert registry.get_connector_class("strike").kind == "strike"  # the next caller loads everything
