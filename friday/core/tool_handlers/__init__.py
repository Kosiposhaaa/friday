"""Declarative tool action handlers and FacadeActionRegistry for Friday's facade layer."""

from __future__ import annotations

from friday.core.tool_handlers import (
    browser_handlers,
    comms_mail,
    desktop_handlers,
    media_handlers,
    memory_presets,
    system_controls,
    system_fs_dev,
)
from friday.core.tool_handlers.registry import (
    ActionEntry,
    FacadeActionRegistry,
    dispatch_facade_action,
    get_action_registry,
    list_facade_actions,
    list_facade_entries,
    register_facade_action,
    unregister_facade_action,
)


def register_builtin_tool_handlers() -> None:
    """Register all built-in facade action handlers cleanly."""
    browser_handlers.register_handlers()
    desktop_handlers.register_handlers()
    media_handlers.register_handlers()
    system_fs_dev.register_handlers()
    system_controls.register_handlers()
    memory_presets.register_handlers()
    comms_mail.register_handlers()


__all__ = [
    "ActionEntry",
    "FacadeActionRegistry",
    "dispatch_facade_action",
    "get_action_registry",
    "list_facade_actions",
    "list_facade_entries",
    "register_builtin_tool_handlers",
    "register_facade_action",
    "unregister_facade_action",
]
