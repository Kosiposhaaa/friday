"""Declarative FacadeActionRegistry for dispatching Friday facade tool actions."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any
from collections.abc import Callable, Iterable

ActionHandler = Callable[..., dict[str, Any]]


@dataclass(frozen=True)
class ActionEntry:
    """Registered handler for a (facade, action) pair with optional module gates."""

    facade: str
    action: str
    handler: ActionHandler
    plugin_ids: tuple[str, ...] = ()
    is_alias: bool = False


def _normalize_plugin_ids(plugin_id: str | Iterable[str] | None) -> tuple[str, ...]:
    if not plugin_id:
        return ()
    if isinstance(plugin_id, str):
        clean = plugin_id.strip().lower()
        return (clean,) if clean else ()
    out: list[str] = []
    for item in plugin_id:
        clean = str(item or "").strip().lower()
        if clean and clean not in out:
            out.append(clean)
    return tuple(out)


class FacadeActionRegistry:
    """Thread-safe registry mapping (facade, action) -> handler and plugin dependencies."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: dict[tuple[str, str], ActionEntry] = {}

    def register(
        self,
        facade: str,
        actions: str | Iterable[str],
        handler: ActionHandler,
        *,
        plugin_id: str | Iterable[str] | None = None,
    ) -> None:
        fac = (facade or "").strip().lower()
        if not fac:
            raise ValueError("Facade name must not be empty.")
        act_list = [actions] if isinstance(actions, str) else list(actions)
        pids = _normalize_plugin_ids(plugin_id)
        with self._lock:
            for idx, raw_act in enumerate(act_list):
                act = str(raw_act or "").strip().lower()
                if not act:
                    continue
                self._entries[(fac, act)] = ActionEntry(
                    facade=fac,
                    action=act,
                    handler=handler,
                    plugin_ids=pids,
                    is_alias=(idx > 0),
                )

    def unregister(self, facade: str, action: str) -> bool:
        key = ((facade or "").strip().lower(), (action or "").strip().lower())
        with self._lock:
            return self._entries.pop(key, None) is not None

    def dispatch(
        self,
        facade: str,
        action: str,
        tf: Any,
        args: dict[str, Any],
    ) -> tuple[bool, dict[str, Any]]:
        key = ((facade or "").strip().lower(), (action or "").strip().lower())
        with self._lock:
            entry = self._entries.get(key)
        if entry is None:
            return False, {}
        for pid in entry.plugin_ids:
            blocked = tf._gate_plugin(pid)
            if blocked is not None:
                return True, blocked
        return True, entry.handler(tf, **args)

    def list_actions(self, facade: str | None = None) -> dict[str, list[str]]:
        fac_filter = (facade or "").strip().lower()
        with self._lock:
            grouped: dict[str, list[str]] = {}
            for (fac, act) in sorted(self._entries.keys()):
                if fac_filter and fac != fac_filter:
                    continue
                grouped.setdefault(fac, []).append(act)
            return grouped

    def list_entries(self, facade: str | None = None) -> dict[str, list[ActionEntry]]:
        fac_filter = (facade or "").strip().lower()
        with self._lock:
            grouped: dict[str, list[ActionEntry]] = {}
            for (fac, _act), entry in self._entries.items():
                if fac_filter and fac != fac_filter:
                    continue
                grouped.setdefault(fac, []).append(entry)
            return grouped


_ACTION_REGISTRY = FacadeActionRegistry()


def get_action_registry() -> FacadeActionRegistry:
    """Return the global FacadeActionRegistry singleton."""
    return _ACTION_REGISTRY


def register_facade_action(
    facade: str,
    actions: str | Iterable[str],
    handler: ActionHandler,
    *,
    plugin_id: str | Iterable[str] | None = None,
) -> None:
    """Register one or more action names under a facade tool."""
    _ACTION_REGISTRY.register(facade, actions, handler, plugin_id=plugin_id)


def unregister_facade_action(facade: str, action: str) -> bool:
    """Unregister a facade action name (used in tests or dynamic extensions)."""
    return _ACTION_REGISTRY.unregister(facade, action)


def dispatch_facade_action(
    facade: str,
    action: str,
    tf: Any,
    args: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Dispatch a facade action through the global registry."""
    return _ACTION_REGISTRY.dispatch(facade, action, tf, args)


def list_facade_actions(facade: str | None = None) -> dict[str, list[str]]:
    """Return registered action names grouped by facade."""
    return _ACTION_REGISTRY.list_actions(facade=facade)


def list_facade_entries(facade: str | None = None) -> dict[str, list[ActionEntry]]:
    """Return registered ActionEntry objects grouped by facade in registration order."""
    return _ACTION_REGISTRY.list_entries(facade=facade)
