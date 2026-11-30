"""kind -> connector class. Connectors register themselves on import."""

from __future__ import annotations

import threading

_REGISTRY: dict[str, type] = {}
_BUILTIN_LOADED = False
_LOAD_LOCK = threading.Lock()


def register(cls: type) -> type:
    _REGISTRY[cls.kind] = cls
    return cls


def get_connector_class(kind: str) -> type:
    _load_builtin()
    try:
        return _REGISTRY[kind]
    except KeyError as e:
        raise KeyError(f"unknown connector kind {kind!r}; known: {', '.join(sorted(_REGISTRY))}") from e


def known_kinds() -> list[str]:
    _load_builtin()
    return sorted(_REGISTRY)


def setups() -> list[tuple[str, object]]:
    """(kind, ConnectorSetup | None) for every kind: what a browser can connect, and what needs the CLI."""
    _load_builtin()
    return [(kind, getattr(_REGISTRY[kind], "setup", None)) for kind in sorted(_REGISTRY)]


def _load_builtin() -> None:
    # Importing one connector module registers only that kind, so "registry non-empty" is no proof the built-ins
    # are all loaded; import them exactly once. Concurrent first lookups (FastAPI runs sync routes on a thread
    # pool) wait on the lock, and the flag flips only once every import succeeded.
    global _BUILTIN_LOADED
    if _BUILTIN_LOADED:
        return
    with _LOAD_LOCK:
        if _BUILTIN_LOADED:
            return
        from .bitcoin import connector as _bitcoin  # noqa: F401
        from .filedrop import connector as _filedrop  # noqa: F401
        from .paypal import connector as _paypal  # noqa: F401
        from .simplefin import connector as _sf  # noqa: F401
        from .strike import connector as _strike  # noqa: F401
        from .stripe import connector as _stripe  # noqa: F401

        _BUILTIN_LOADED = True
