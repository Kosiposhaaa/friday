"""Priority-ordered FastRouteRegistry for modular voice/text fast-path handlers."""

from __future__ import annotations

from dataclasses import dataclass
import threading
from typing import Any
from collections.abc import Callable

from friday.core.fast_helpers import StepCallback

FastRouteHandler = Callable[[Any, str, StepCallback | None], str | None]


@dataclass(frozen=True)
class RouteEntry:
    """Registered fast-path route ordered by ascending priority."""

    name: str
    priority: int
    handler: FastRouteHandler
    plugin_id: str = ""
    description: str = ""


class FastRouteRegistry:
    """Thread-safe priority-ordered registry of deterministic fast-path routes."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: list[RouteEntry] = []

    def register(
        self,
        name: str,
        priority: int,
        handler: FastRouteHandler,
        *,
        plugin_id: str = "",
        description: str = "",
    ) -> None:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Route name must not be empty.")
        entry = RouteEntry(
            name=clean_name,
            priority=int(priority),
            handler=handler,
            plugin_id=(plugin_id or "").strip(),
            description=(description or "").strip(),
        )
        with self._lock:
            self._entries = [e for e in self._entries if e.name != clean_name]
            self._entries.append(entry)
            self._entries.sort(key=lambda e: e.priority)

    def unregister(self, name: str) -> bool:
        clean_name = (name or "").strip()
        with self._lock:
            before = len(self._entries)
            self._entries = [e for e in self._entries if e.name != clean_name]
            return len(self._entries) < before

    def list_routes(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "name": e.name,
                    "priority": e.priority,
                    "plugin_id": e.plugin_id,
                    "description": e.description,
                }
                for e in self._entries
            ]

    def trace_route(
        self,
        fr: Any,
        low_no_wake: str,
        on_step: StepCallback | None = None,
    ) -> tuple[str | None, str | None]:
        with self._lock:
            snapshot = list(self._entries)
        for entry in snapshot:
            reply = entry.handler(fr, low_no_wake, on_step)
            if reply is not None:
                return reply, entry.name
        return None, None

    def dispatch(
        self,
        fr: Any,
        low_no_wake: str,
        on_step: StepCallback | None = None,
    ) -> str | None:
        reply, _matched = self.trace_route(fr, low_no_wake, on_step)
        return reply


_REGISTRY = FastRouteRegistry()


def get_fast_route_registry() -> FastRouteRegistry:
    """Return the global FastRouteRegistry singleton."""
    return _REGISTRY


def register_fast_route(
    name: str,
    priority: int,
    handler: FastRouteHandler,
    *,
    plugin_id: str = "",
    description: str = "",
) -> None:
    """Register or update a named fast-path route in the global registry."""
    _REGISTRY.register(
        name,
        priority,
        handler,
        plugin_id=plugin_id,
        description=description,
    )


def unregister_fast_route(name: str) -> bool:
    """Remove a named fast-path route from the global registry."""
    return _REGISTRY.unregister(name)


def dispatch_fast_routes(
    fr: Any,
    low_no_wake: str,
    on_step: StepCallback | None = None,
) -> str | None:
    """Dispatch a normalized utterance through all registered fast-path routes."""
    return _REGISTRY.dispatch(fr, low_no_wake, on_step)


def trace_fast_route(
    fr: Any,
    low_no_wake: str,
    on_step: StepCallback | None = None,
) -> tuple[str | None, str | None]:
    """Dispatch and also return the matched route name for diagnostics/tests."""
    return _REGISTRY.trace_route(fr, low_no_wake, on_step)


def list_fast_routes() -> list[dict[str, Any]]:
    """List registered fast-path routes sorted by ascending priority."""
    return _REGISTRY.list_routes()
