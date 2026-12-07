"""Handlers for `google_mail` and `ayugram` tool facades."""

from __future__ import annotations

from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


# --- google_mail handlers ---
def _gm_status(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.google_auth_status()


def _gm_gmail_read(tf: Any, *, query: str = "", limit: int = 5, **_kw: Any) -> dict[str, Any]:
    return tf.gmail_read_recent(query=query, limit=limit)


def _gm_gmail_send(tf: Any, *, to: str = "", subject: str = "", body: str = "", **_kw: Any) -> dict[str, Any]:
    gate = tf.request_confirmation(
        "gmail_send",
        f"Отправить письмо на {to or '?'}?",
        detail=f"Тема: {(subject or '')[:120]}",
    )
    if not gate.get("approved"):
        return tf.gmail_send_email(to=to, subject=subject, body=body, confirmed=False)
    return tf.gmail_send_email(to=to, subject=subject, body=body, confirmed=True)


def _gm_imap_read(tf: Any, *, account: str = "", query: str = "", limit: int = 5, **_kw: Any) -> dict[str, Any]:
    return tf.imap_read_recent(account=account, query=query, limit=limit)


def _gm_calendar_list(tf: Any, *, limit: int = 5, **_kw: Any) -> dict[str, Any]:
    return tf.calendar_list_events(limit=limit)


def _gm_calendar_add(
    tf: Any,
    *,
    subject: str = "",
    query: str = "",
    start_iso: str = "",
    duration_minutes: int = 60,
    body: str = "",
    **_kw: Any,
) -> dict[str, Any]:
    return tf.calendar_add_event(
        summary=subject or query,
        start_iso=start_iso,
        duration_minutes=duration_minutes,
        description=body,
    )


def _gm_drive_find(tf: Any, *, query: str = "", limit: int = 5, **_kw: Any) -> dict[str, Any]:
    return tf.drive_find_files(query=query, limit=limit)


def _gm_sheets_append(tf: Any, *, spreadsheet_id: str = "", values_json: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.sheets_append_row(spreadsheet_id=spreadsheet_id, values_json=values_json)


# --- ayugram handlers ---
def _ag_status(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_status()


def _ag_unread(tf: Any, *, account: str = "", limit: int = 6, **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_read_unread(account=account, limit=limit)


def _ag_read(tf: Any, *, contact: str = "", account: str = "", limit: int = 6, **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_read_chat(contact=contact, account=account, limit=limit)


def _ag_find(tf: Any, *, contact: str = "", account: str = "", **_kw: Any) -> dict[str, Any]:
    if not contact.strip():
        return {"error": "Укажи contact для поиска."}
    return tf.ayugram_find_contact(query=contact, account=account)


def _ag_clear_draft(tf: Any, *, contact: str = "", account: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_clear_draft(contact=contact, account=account)


def _ag_draft(tf: Any, *, contact: str = "", text: str = "", account: str = "", **_kw: Any) -> dict[str, Any]:
    if not (text or "").strip():
        return tf.ayugram_clear_draft(contact=contact, account=account)
    if not contact.strip():
        return {"error": "Укажи contact для черновика."}
    return tf.ayugram_save_draft(contact=contact, text=text, account=account)


def _ag_send(tf: Any, *, contact: str = "", text: str = "", account: str = "", **_kw: Any) -> dict[str, Any]:
    if not contact.strip():
        return {"error": "Укажи contact получателя."}
    if tf.is_ayugram_confirm_send():
        gate = tf.request_confirmation(
            "ayugram_send",
            f"Отправить сообщение ({contact})?",
            detail=(text or "").strip()[:140],
        )
        if not gate.get("approved"):
            return tf.ayugram_send_message(contact=contact, text=text, account=account, confirmed=False)
        return tf.ayugram_send_message(contact=contact, text=text, account=account, confirmed=True)
    return tf.ayugram_send_message(contact=contact, text=text, account=account, confirmed=True)


def _ag_edit(tf: Any, *, contact: str = "", text: str = "", account: str = "", message_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_edit_message(contact=contact, text=text, account=account, message_id=int(message_id or 0))


def _ag_delete(tf: Any, *, contact: str = "", text: str = "", account: str = "", message_id: int = 0, **_kw: Any) -> dict[str, Any]:
    if any(w in (text or "").lower() for w in ("draft", "черновик")):
        return tf.ayugram_clear_draft(contact=contact, account=account)
    for_all = (text or "").strip().lower() not in {"me", "self", "only_me"}
    return tf.ayugram_delete_message(
        contact=contact,
        account=account,
        message_id=int(message_id or 0),
        for_everyone=for_all,
    )


def _ag_open(tf: Any, *, contact: str = "", account: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.ayugram_open_chat(contact=contact, account=account)


def _ag_call_mission(tf: Any, *, contact: str = "", text: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.tg_call_contact(contact=contact, mission=text, confirmed=False)


def register_handlers() -> None:
    """Register all `google_mail` and `ayugram` facade actions."""
    register_facade_action("google_mail", "status", _gm_status, plugin_id="google_workspace")
    register_facade_action("google_mail", "gmail_read", _gm_gmail_read, plugin_id="google_workspace")
    register_facade_action("google_mail", "gmail_send", _gm_gmail_send, plugin_id="google_workspace")
    register_facade_action("google_mail", "imap_read", _gm_imap_read, plugin_id="imap_mail")
    register_facade_action("google_mail", "calendar_list", _gm_calendar_list, plugin_id="google_workspace")
    register_facade_action("google_mail", "calendar_add", _gm_calendar_add, plugin_id="google_workspace")
    register_facade_action("google_mail", "drive_find", _gm_drive_find, plugin_id="google_workspace")
    register_facade_action("google_mail", "sheets_append", _gm_sheets_append, plugin_id="google_workspace")

    register_facade_action("ayugram", "status", _ag_status, plugin_id="ayugram")
    register_facade_action("ayugram", "unread", _ag_unread, plugin_id="ayugram")
    register_facade_action("ayugram", "read", _ag_read, plugin_id="ayugram")
    register_facade_action("ayugram", "find", _ag_find, plugin_id="ayugram")
    register_facade_action("ayugram", ("clear_draft", "delete_draft", "remove_draft"), _ag_clear_draft, plugin_id="ayugram")
    register_facade_action("ayugram", "draft", _ag_draft, plugin_id="ayugram")
    register_facade_action("ayugram", "send", _ag_send, plugin_id="ayugram")
    register_facade_action("ayugram", "edit", _ag_edit, plugin_id="ayugram")
    register_facade_action("ayugram", "delete", _ag_delete, plugin_id="ayugram")
    register_facade_action("ayugram", "open", _ag_open, plugin_id="ayugram")
    register_facade_action("ayugram", ("call_mission", "call"), _ag_call_mission, plugin_id=("ayugram", "tg_calls"))
