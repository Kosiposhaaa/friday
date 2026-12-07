"""Modular HTTP API route dispatchers for WebControlPanel."""

from __future__ import annotations

from typing import Any

from friday.ui.panel_routes import chat_workspace, integrations, plugins, state_settings, voice_audio

ROUTE_MODULES = (state_settings, voice_audio, integrations, plugins, chat_workspace)


def dispatch_get(panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET API requests across modular route handlers."""
    for mod in ROUTE_MODULES:
        res = mod.handle_get(panel, path, qs)
        if res is not None:
            return res
    return None


def dispatch_post(panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST API requests across modular route handlers."""
    for mod in ROUTE_MODULES:
        res = mod.handle_post(panel, path, data)
        if res is not None:
            return res
    return None
