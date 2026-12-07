"""HTTP routes for Friday modular PluginManager."""

from __future__ import annotations

from typing import Any

from friday.core.external_plugins import (
    get_external_plugin_config,
    reload_external_plugins,
    save_external_plugin_config,
)
from friday.core.plugin_manager import (
    apply_plugin_profile,
    detect_active_profile,
    list_plugin_categories,
    list_plugin_profiles,
    list_plugins_status,
    set_plugin_enabled,
)


def handle_get(_panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET requests for plugin catalog, status, and external plugin config."""
    if path == "/api/plugins":
        return {
            "ok": True,
            "plugins": list_plugins_status(),
            "profiles": list_plugin_profiles(),
            "categories": list_plugin_categories(),
            "active_profile": detect_active_profile(),
        }
    if path == "/api/plugins/config":
        pid = str((qs.get("plugin_id") or [""])[0] or "").strip()
        if not pid:
            return {"ok": False, "error": "Не указан plugin_id."}
        return get_external_plugin_config(pid)
    return None


def handle_post(_panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST requests for hot-toggling plugins, profiles, reload, and config."""
    if path == "/api/plugins/toggle":
        pid = str(data.get("plugin_id") or "").strip()
        if not pid:
            return {"ok": False, "error": "Не указан plugin_id."}
        if "enabled" not in data:
            return {"ok": False, "error": "Не указан параметр enabled."}
        return set_plugin_enabled(pid, bool(data.get("enabled")))
    if path == "/api/plugins/profile":
        prof = str(data.get("profile") or "").strip()
        if not prof:
            return {"ok": False, "error": "Не указан профиль."}
        return apply_plugin_profile(prof)
    if path == "/api/plugins/reload":
        return reload_external_plugins()
    if path == "/api/plugins/config":
        pid = str(data.get("plugin_id") or "").strip()
        cfg = data.get("config")
        if not pid:
            return {"ok": False, "error": "Не указан plugin_id."}
        if not isinstance(cfg, dict):
            return {"ok": False, "error": "Некорректный config."}
        return save_external_plugin_config(pid, cfg)
    return None
