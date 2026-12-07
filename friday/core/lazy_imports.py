"""Lightweight PEP 562 lazy attribute resolution helpers for facade modules."""

from __future__ import annotations

import importlib
from typing import Any


def build_lazy_map(groups: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, str]]:
    """Expand ``{module_path: (attr1, attr2, ...)}`` into ``{attr: (module_path, attr)}``."""
    mapping: dict[str, tuple[str, str]] = {}
    for mod_path, names in groups.items():
        for name in names:
            mapping[name] = (mod_path, name)
    return mapping


def resolve_lazy_attr(
    module_globals: dict[str, Any],
    lazy_map: dict[str, tuple[str, str]],
    name: str,
) -> Any:
    """Resolve and cache a lazily imported attribute on first access."""
    spec = lazy_map.get(name)
    if spec is None:
        mod_name = module_globals.get("__name__", "<module>")
        raise AttributeError(f"module '{mod_name}' has no attribute '{name}'")
    mod_path, attr_name = spec
    mod = importlib.import_module(mod_path)
    val = getattr(mod, attr_name)
    module_globals[name] = val
    return val


def list_lazy_dir(
    module_globals: dict[str, Any],
    lazy_map: dict[str, tuple[str, str]],
) -> list[str]:
    """Return sorted attribute list combining live globals and deferred exports."""
    return sorted(set(module_globals.keys()) | set(lazy_map.keys()))
