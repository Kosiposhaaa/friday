"""Modular sub-routers and priority registry for Friday's deterministic local fast-path."""

from __future__ import annotations

from friday.core.fast_routes.automation_waves import (
    route_dev_checkpoints_undo,
    route_guard_spatial_scenes,
    route_wave3_features,
)
from friday.core.fast_routes.browser_media import (
    route_briefing_and_music,
    route_browser_tabs_and_video,
    route_volume_media_windows,
)
from friday.core.fast_routes.capabilities_route import route_capabilities
from friday.core.fast_routes.core_priority import (
    route_ayugram_away,
    route_cancel_power,
    route_dismiss_and_presets,
    route_time_math,
)
from friday.core.fast_routes.files_launch import (
    route_file_search,
    route_launch_and_semantic,
    route_ports_and_timers,
)
from friday.core.fast_routes.i18n_dispatch import (
    _EN_APP_MAP,
    _dispatch_intent,
    _try_i18n_fast_route,
)
from friday.core.fast_routes.media_ayugram import (
    try_ayugram_fast_route,
    try_series_video_fast_route,
)
from friday.core.fast_routes.registry import (
    FastRouteRegistry,
    RouteEntry,
    dispatch_fast_routes,
    get_fast_route_registry,
    list_fast_routes,
    register_fast_route,
    trace_fast_route,
    unregister_fast_route,
)
from friday.core.fast_routes.system_phone import try_hardware_and_phone_fast_route


def register_builtin_fast_routes() -> None:
    """Register all built-in Friday fast-path routes in deterministic priority order."""
    register_fast_route("core_time_math", 10, route_time_math, description="Clock, date and arithmetic")
    register_fast_route("core_capabilities", 12, route_capabilities, description="Live capabilities & example commands card")
    register_fast_route("core_cancel_power", 15, route_cancel_power, description="Shutdown/restart cancellation")
    register_fast_route("ayugram_away", 20, route_ayugram_away, plugin_id="ayugram", description="Away auto-responder")
    register_fast_route("core_dismiss_presets", 25, route_dismiss_and_presets, description="Quick dismissal and user presets")
    register_fast_route("browser_tabs_video", 35, route_browser_tabs_and_video, plugin_id="browser_bridge", description="Browser tabs, fullscreen and video seek")
    register_fast_route("core_volume_media_windows", 40, route_volume_media_windows, description="Master volume, playback, layout and window state")
    register_fast_route("core_briefing_music", 45, route_briefing_and_music, description="Briefing, per-app mixer and music controls")
    register_fast_route("ayugram_messaging", 50, try_ayugram_fast_route, plugin_id="ayugram", description="AyuGram chats, unread, drafts and VIP reply")
    register_fast_route("series_video", 55, try_series_video_fast_route, plugin_id="site_recipes", description="Watch progress, episodes and playback speed")
    register_fast_route("dev_checkpoints_undo", 65, route_dev_checkpoints_undo, description="VS Code, git checkpoints and undo stack")
    register_fast_route("guard_spatial_scenes", 70, route_guard_spatial_scenes, description="Clipboard guard and desktop scenes")
    register_fast_route("wave3_features", 80, route_wave3_features, description="Macro Recorder")
    register_fast_route("dev_ports_timers", 85, route_ports_and_timers, description="TCP/UDP ports, shutdown timer and voice reminders")
    register_fast_route("core_file_search", 90, route_file_search, description="Everything/local file search and recent files")
    register_fast_route("hardware_phone", 95, try_hardware_and_phone_fast_route, description="Hardware toggles, phone bridge, TG call and PC stats")
    register_fast_route("core_launch_semantic", 105, route_launch_and_semantic, description="Folder open, app/site launch and semantic intent")


__all__ = [
    "FastRouteRegistry",
    "RouteEntry",
    "_EN_APP_MAP",
    "_dispatch_intent",
    "_try_i18n_fast_route",
    "dispatch_fast_routes",
    "get_fast_route_registry",
    "list_fast_routes",
    "register_builtin_fast_routes",
    "register_fast_route",
    "route_capabilities",
    "trace_fast_route",
    "try_ayugram_fast_route",
    "try_hardware_and_phone_fast_route",
    "try_series_video_fast_route",
    "unregister_fast_route",
]
