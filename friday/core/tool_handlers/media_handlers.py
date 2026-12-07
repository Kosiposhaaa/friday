"""Handlers for the `media` tool facade."""

from __future__ import annotations

from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


def _handle_play_music(tf: Any, *, query: str = "", provider: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.play_music(query=query or "любимые треки", provider=provider)


def _handle_now_playing(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.get_music_now_playing(use_cache=False)


def _handle_play_spotify(tf: Any, *, query: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.play_track_in_spotify(query=query or "любимые треки")


def _handle_like(tf: Any, *, provider: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.control_music("like", provider=provider)


def _handle_queue(tf: Any, *, query: str = "", **_kw: Any) -> dict[str, Any]:
    if not tf.is_spicetify_connected():
        return {"error": "Мост Spicetify не подключён — очередь в фоне недоступна."}
    return tf.spicetify_play(query=query, add_to_queue=True)


def _handle_spotify_volume(tf: Any, *, steps: int = 1, **_kw: Any) -> dict[str, Any]:
    if tf.is_spicetify_connected():
        return tf.spicetify_control("set_volume", value=int(steps))
    return tf.set_app_volume("spotify", int(steps))


def _handle_app_volume(tf: Any, *, query: str = "", steps: int = 1, **_kw: Any) -> dict[str, Any]:
    if not query.strip():
        return {"error": "Укажи query (имя приложения, например brave, spotify, discord)."}
    val = int(steps)
    if val < 0:
        return tf.adjust_app_volume(app_name=query, delta_percent=val)
    return tf.set_app_volume(app_name=query, percent=val)


def _handle_app_volume_delta(tf: Any, *, query: str = "", steps: int = -10, **_kw: Any) -> dict[str, Any]:
    if not query.strip():
        return {"error": "Укажи query (имя приложения, например brave, spotify, discord)."}
    return tf.adjust_app_volume(app_name=query, delta_percent=int(steps))


def _handle_app_mute(tf: Any, *, query: str = "", steps: int = 1, **_kw: Any) -> dict[str, Any]:
    if not query.strip():
        return {"error": "Укажи query (имя приложения)."}
    mute_arg = None if int(steps) < 0 else bool(int(steps))
    return tf.mute_app(app_name=query, mute=mute_arg)


def _handle_list_audio_apps(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.list_audio_apps()


def _handle_playback_control(tf: Any, *, act: str = "", provider: str = "", steps: int = 1, **_kw: Any) -> dict[str, Any]:
    return tf.control_music(act, provider=provider, steps=int(steps))


def _handle_system_media(tf: Any, *, act: str = "", steps: int = 1, **_kw: Any) -> dict[str, Any]:
    return tf.control_system_media(action=act, steps=int(steps))


def register_handlers() -> None:
    """Register all actions for the `media` facade."""
    register_facade_action("media", ("play_music", "play_track"), _handle_play_music)
    register_facade_action("media", "now_playing", _handle_now_playing)
    register_facade_action("media", "play_spotify", _handle_play_spotify, plugin_id="spicetify")
    register_facade_action("media", "like", _handle_like)
    register_facade_action("media", "queue", _handle_queue, plugin_id="spicetify")
    register_facade_action("media", "spotify_volume", _handle_spotify_volume, plugin_id="spicetify")
    register_facade_action("media", "app_volume", _handle_app_volume)
    register_facade_action("media", ("app_volume_delta", "adjust_app_volume"), _handle_app_volume_delta)
    register_facade_action("media", "app_mute", _handle_app_mute)
    register_facade_action("media", "list_audio_apps", _handle_list_audio_apps)
    register_facade_action(
        "media",
        ("next", "next_track", "prev", "previous", "prev_track", "play", "pause", "play_pause", "toggle", "stop"),
        _handle_playback_control,
    )
    register_facade_action(
        "media",
        ("volume_up", "up", "volume_down", "down", "mute", "unmute", "volume_mute"),
        _handle_system_media,
    )
