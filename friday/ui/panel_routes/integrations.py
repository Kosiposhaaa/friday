"""HTTP routes for Google, IMAP, AyuGram, Telegram Bot, TG Calls, Spicetify, and MCP Hub."""

from __future__ import annotations

import threading
from typing import Any

from friday.config import (
    env_write_batch,
    get_weather_city,
    save_ayugram_away_signature,
    save_ayugram_cameo_contacts,
    save_ayugram_cameo_enabled,
    save_ayugram_confirm_send,
    save_ayugram_vip_contacts,
    save_ayugram_vip_voice,
    save_ayugram_voice_transcribe,
    save_music_priority,
    save_telegram_api_hash,
    save_telegram_api_id,
    save_telegram_bot_owner_id,
    save_telegram_bot_token,
    save_telegram_proxy,
    save_tg_call_relay_token,
    save_tg_call_relay_url,
    save_tg_call_target,
    save_weather_city,
)
from friday.tools.ayugram_bridge import (
    ayugram_qr_cancel,
    ayugram_qr_password,
    ayugram_qr_status,
    ayugram_reload,
    ayugram_remove_account,
    ayugram_start_qr,
    ayugram_status,
    is_ayugram_away_mode,
    set_ayugram_away_mode,
    set_ayugram_away_reason,
)
from friday.tools.google_workspace import google_auth_status, google_connect_interactive
from friday.tools.imap_mail import add_imap_account, delete_imap_account
from friday.tools.mcp_hub import (
    install_mcp_server,
    list_installed_mcp,
    reconnect_mcp_server,
    search_mcp_registry,
    toggle_mcp_server,
    uninstall_mcp_server,
)
from friday.tools.desktop_music_bridges import launch_yandex_music_with_cdp
from friday.tools.spicetify_bridge import install_spicetify_extension
from friday.tools.music_hub import control_music, get_music_hub_state
from friday.tools.telegram_bot import reload_telegram_bot, telegram_bot_status
from friday.tools.tg_call import (
    tg_call_contact,
    tg_call_disconnect,
    tg_call_hangup,
    tg_call_owner,
    tg_call_qr_cancel,
    tg_call_qr_password,
    tg_call_qr_start,
    tg_call_qr_status,
    tg_call_reload,
    tg_call_status,
)


def handle_get(_panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET requests for Telegram, TG Calls, and MCP registry."""
    if path == "/api/ayugram/qr_status":
        return ayugram_qr_status()
    if path == "/api/tg_call/status":
        return tg_call_status()
    if path == "/api/tg_call/qr_status":
        return tg_call_qr_status()
    if path == "/api/mcp/installed":
        return list_installed_mcp()
    if path == "/api/mcp/search":
        q_val = str((qs.get("q") or [""])[0])
        return search_mcp_registry(query=q_val)
    return None


def handle_post(_panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST requests for Google/IMAP, AyuGram, TG Bot/Calls, Spicetify, and MCP."""
    if path == "/api/google/auth":
        st = google_auth_status()
        if not st.get("has_credentials"):
            return st
        threading.Thread(target=google_connect_interactive, name="tars-google-oauth", daemon=True).start()
        return {"ok": True, "message": "Открыл вход Google в браузере..."}
    if path == "/api/imap/add":
        return add_imap_account(
            label=str(data.get("label", "")),
            email_addr=str(data.get("email", "")),
            password=str(data.get("password", "")),
            imap_host=str(data.get("imap_host", "")),
        )
    if path == "/api/imap/delete":
        return delete_imap_account(str(data.get("label", "")))

    if path == "/api/ayugram/creds":
        with env_write_batch():
            raw_id = str(data.get("api_id", "")).strip()
            raw_hash = str(data.get("api_hash", "")).strip()
            if raw_id:
                save_telegram_api_id(raw_id)
            if raw_hash:
                save_telegram_api_hash(raw_hash)
            if "confirm_send" in data:
                save_ayugram_confirm_send(bool(data["confirm_send"]))
            if "vip_contacts" in data:
                save_ayugram_vip_contacts(str(data.get("vip_contacts", "")))
            if "vip_voice" in data:
                save_ayugram_vip_voice(bool(data["vip_voice"]))
            if "voice_transcribe" in data:
                save_ayugram_voice_transcribe(bool(data["voice_transcribe"]))
            if "cameo_enabled" in data:
                save_ayugram_cameo_enabled(bool(data["cameo_enabled"]))
            if "cameo_contacts" in data:
                save_ayugram_cameo_contacts(str(data.get("cameo_contacts", "")))
            if "telegram_proxy" in data:
                save_telegram_proxy(str(data.get("telegram_proxy", "")))
        has_proxy_change = "telegram_proxy" in data

        def _reload_tg() -> None:
            try:
                ayugram_reload()
            except Exception:
                pass
            if has_proxy_change:
                try:
                    tg_call_reload()
                except Exception:
                    pass
                try:
                    reload_telegram_bot()
                except Exception:
                    pass

        threading.Thread(target=_reload_tg, name="friday-tg-reload", daemon=True).start()
        return {"ok": True, "ayugram_status": ayugram_status()}
    if path == "/api/ayugram/away":
        if "signature" in data:
            save_ayugram_away_signature(str(data.get("signature", "")))
        if "enabled" in data:
            set_ayugram_away_mode(
                bool(data.get("enabled", False)),
                reason=str(data.get("reason", "")),
            )
        elif "reason" in data:
            set_ayugram_away_reason(str(data.get("reason", "")))
        return {
            "ok": True,
            "away_mode": is_ayugram_away_mode(),
            "ayugram_status": ayugram_status(),
        }
    if path == "/api/ayugram/cameo":
        if "enabled" in data:
            save_ayugram_cameo_enabled(bool(data.get("enabled", True)))
        if "contacts" in data:
            save_ayugram_cameo_contacts(str(data.get("contacts", "")))
        return {"ok": True, "ayugram_status": ayugram_status()}
    if path == "/api/ayugram/qr_start":
        return ayugram_start_qr(str(data.get("label", "")))
    if path == "/api/ayugram/qr_password":
        return ayugram_qr_password(str(data.get("password", "")))
    if path == "/api/ayugram/qr_cancel":
        return ayugram_qr_cancel()
    if path == "/api/ayugram/remove":
        return ayugram_remove_account(str(data.get("label", "")))

    if path == "/api/spicetify/install":
        return install_spicetify_extension()

    if path == "/api/music/yandex_cdp_launch":
        res = launch_yandex_music_with_cdp()
        return {"ok": "error" not in res, **res, "music_hub": get_music_hub_state()}

    if path == "/api/music/priority":
        save_music_priority(data.get("priority") or [])
        return {"ok": True, "music_hub": get_music_hub_state()}

    if path == "/api/music/control":
        act = str(data.get("action") or "toggle").strip().lower()
        prov = str(data.get("provider") or "").strip().lower()
        res = control_music(act, provider=prov)
        return {"ok": "error" not in res, "result": res, "music_hub": get_music_hub_state()}

    if path == "/api/remote_bot":
        with env_write_batch():
            raw_tok = str(data.get("bot_token", "")).strip()
            if raw_tok:
                save_telegram_bot_token(raw_tok)
            if "owner_id" in data:
                save_telegram_bot_owner_id(str(data.get("owner_id", "")).strip())
            if "weather_city" in data:
                save_weather_city(str(data.get("weather_city", "")).strip())
        reload_telegram_bot()
        return {
            "ok": True,
            "telegram_bot_status": telegram_bot_status(),
            "weather_city": get_weather_city(),
        }

    if path == "/api/tg_call/target":
        clean_tgt = save_tg_call_target(str(data.get("target", "")).strip())
        return {"ok": True, "target": clean_tgt, "tg_call_status": tg_call_status()}
    if path == "/api/tg_call/relay":
        with env_write_batch():
            save_tg_call_relay_url(str(data.get("relay_url", "")).strip())
            if bool(data.get("clear_token")):
                save_tg_call_relay_token("")
            else:
                tok = str(data.get("relay_token", "")).strip()
                if tok:
                    save_tg_call_relay_token(tok)
        tg_call_reload()
        return {"ok": True, "tg_call_status": tg_call_status()}
    if path == "/api/tg_call/qr_start":
        return tg_call_qr_start()
    if path == "/api/tg_call/qr_password":
        return tg_call_qr_password(str(data.get("password", "")))
    if path == "/api/tg_call/qr_cancel":
        return tg_call_qr_cancel()
    if path == "/api/tg_call/dial":
        return tg_call_owner(str(data.get("opening_text", "")))
    if path == "/api/tg_call/mission":
        return tg_call_contact(
            contact=str(data.get("contact") or ""),
            mission=str(data.get("mission") or ""),
            opening_text=str(data.get("opening_text") or ""),
            confirmed=True,
        )
    if path == "/api/tg_call/hangup":
        return tg_call_hangup()
    if path == "/api/tg_call/disconnect":
        return tg_call_disconnect()

    if path == "/api/mcp/install":
        return install_mcp_server(data)
    if path == "/api/mcp/uninstall":
        return uninstall_mcp_server(str(data.get("id", "")))
    if path == "/api/mcp/toggle":
        return toggle_mcp_server(str(data.get("id", "")), bool(data.get("enabled", True)))
    if path == "/api/mcp/reconnect":
        return reconnect_mcp_server(str(data.get("id", "")))

    return None
