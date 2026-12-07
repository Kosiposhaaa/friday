"""Thread-safe Human-in-the-Loop confirmation gate (Dynamic Island + Voice + Web Panel)."""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any
from collections.abc import Callable

from friday.core.event_bus import (
    TOPIC_CONFIRM_CLEAR,
    TOPIC_CONFIRM_OPEN,
    TOPIC_CONFIRM_RESOLVED,
    emit,
)
from friday.i18n import t

DANGEROUS_CLICK_RE = re.compile(
    r"(?:оплат\w*|оформить\s+(?:заказ|подписк\w*|покупк\w*|кредит|заявку|доставк\w*)|"
    r"подтвердить\s+(?:заказ|запись|оплату|покупку|бронь|отправк\w*|регистрац\w*|удален\w*|перевод\w*)|"
    r"купить|перевести|списать|забронировать|"
    r"отправить\s+(?:заявку|форму|деньги|перевод|заказ|сообщение|письмо)|"
    r"удалить\s+аккаунт|pay\s*now|checkout|place\s+order|"
    r"book\s+now|book\s+appointment|schedule\s+appointment|complete\s+purchase|send\s+money|"
    r"submit\s+(?:order|form|application|booking|payment)|"
    r"confirm\s+(?:order|booking|payment)|delete\s+account)",
    re.IGNORECASE,
)

POST_FORM_SUBMIT_RE = re.compile(
    r"^(?:отправить|готово|подтвердить|записаться|забронировать|оформить|завершить|"
    r"сохранить\s+и\s+отправить|submit|send|confirm|book|done|finish|complete)(?:\b|$)",
    re.IGNORECASE,
)

_VOICE_YES_TOK = (
    r"(?:да|давай|подтверждаю|подтвердить|подтверди|жми|нажимай|"
    r"ок|окей|ага|верно|согласен|согласна|отправляй|оплачивай|"
    r"yes|yeah|yep|sure|confirm|approve|approved|proceed|do\s+it|go\s+ahead|okay|ok)"
)
_VOICE_NO_TOK = (
    r"(?:нет|неа|отмена|отмени|отменить|не\s+надо|не\s+стоит|"
    r"стой|стоп|отбой|no|nope|cancel|abort|stop|deny|decline|never\s*mind)"
)
_VOICE_YES_RE = re.compile(
    rf"^(?:(?:(?:hey\s+)?friday|пятница)[,\s]+)?{_VOICE_YES_TOK}(?:[,\s]+{_VOICE_YES_TOK})*$",
    re.IGNORECASE,
)
_VOICE_NO_RE = re.compile(
    rf"^(?:(?:(?:hey\s+)?friday|пятница)[,\s]+)?{_VOICE_NO_TOK}(?:[,\s]+{_VOICE_NO_TOK})*$",
    re.IGNORECASE,
)


def is_dangerous_browser_label(label: str) -> bool:
    """Return True if a web button/link label represents a transactional or irreversible action."""
    clean = " ".join((label or "").split()).strip()
    if not clean:
        return False
    return bool(DANGEROUS_CLICK_RE.search(clean))


def is_post_form_submit_label(label: str) -> bool:
    """Return True if a button label looks like a generic form submission button."""
    clean = " ".join((label or "").split()).strip()
    if not clean:
        return False
    m_q = re.search(r'"([^"]+)"', clean)
    candidate = m_q.group(1).strip() if m_q else clean
    return bool(POST_FORM_SUBMIT_RE.match(candidate) or POST_FORM_SUBMIT_RE.match(clean))


class ConfirmationGate:
    """Coordinates explicit user confirmation across Dynamic Island, Voice, and Web Panel."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Any] | None = None
        self._ui_callback: Callable[[dict[str, Any]], None] | None = None
        self._clear_callback: Callable[[str], None] | None = None

    def set_ui_callbacks(
        self,
        on_open: Callable[[dict[str, Any]], None] | None = None,
        on_clear: Callable[[str], None] | None = None,
    ) -> None:
        with self._lock:
            self._ui_callback = on_open
            self._clear_callback = on_clear

    def get_pending(self) -> dict[str, Any] | None:
        with self._lock:
            p = self._pending
            if not p:
                return None
            rem = max(0.0, float(p["expires_at"]) - time.monotonic())
            return {
                "id": p["id"],
                "action_kind": p["action_kind"],
                "title": p["title"],
                "detail": p["detail"],
                "remaining_sec": round(rem, 1),
            }

    def resolve(self, req_id: str = "", approved: bool = False) -> dict[str, Any]:
        with self._lock:
            p = self._pending
            if not p:
                return {"ok": False, "error": t("confirm.no_pending")}
            target_id = str(req_id or "").strip()
            if target_id and target_id != p["id"]:
                return {"ok": False, "error": t("confirm.expired")}
            p["approved"] = bool(approved)
            p["resolved_status"] = "approved" if approved else "rejected"
            resolved_id = str(p["id"])
            resolved_kind = str(p["action_kind"])
            p["event"].set()
        emit(
            TOPIC_CONFIRM_RESOLVED,
            {"id": resolved_id, "action_kind": resolved_kind, "approved": bool(approved)},
            source="confirm_gate",
        )
        return {"ok": True, "id": resolved_id, "approved": bool(approved)}

    def request(
        self,
        action_kind: str,
        title: str,
        detail: str = "",
        timeout_sec: float = 35.0,
    ) -> dict[str, Any]:
        clean_title = " ".join((title or t("confirm.default_title")).split()).strip()[:120]
        clean_detail = " ".join((detail or "").split()).strip()[:240]
        tout = max(3.0, min(120.0, float(timeout_sec or 35.0)))

        with self._lock:
            ui_cb = self._ui_callback
            clear_cb = self._clear_callback
            if ui_cb is None:
                return {
                    "approved": False,
                    "status": "needs_confirmation",
                    "prompt": clean_title,
                    "detail": clean_detail,
                }
            # Supersede any stale pending request cleanly
            old = self._pending
            if old is not None:
                old["approved"] = False
                old["resolved_status"] = "rejected"
                old["event"].set()

            req_id = uuid.uuid4().hex[:10]
            ev = threading.Event()
            now_m = time.monotonic()
            record: dict[str, Any] = {
                "id": req_id,
                "action_kind": str(action_kind or "action"),
                "title": clean_title,
                "detail": clean_detail,
                "created_at": now_m,
                "expires_at": now_m + tout,
                "timeout_sec": tout,
                "event": ev,
                "approved": False,
                "resolved_status": "timeout",
            }
            self._pending = record

        public_rec = {
            "id": req_id,
            "action_kind": record["action_kind"],
            "title": clean_title,
            "detail": clean_detail,
            "timeout_sec": tout,
        }
        emit(TOPIC_CONFIRM_OPEN, dict(public_rec), source="confirm_gate")
        try:
            ui_cb(public_rec)
        except Exception:
            with self._lock:
                if self._pending and self._pending.get("id") == req_id:
                    self._pending = None
            return {
                "approved": False,
                "status": "needs_confirmation",
                "prompt": clean_title,
                "detail": clean_detail,
            }

        ev.wait(timeout=tout)

        with self._lock:
            approved = bool(record.get("approved"))
            status = str(record.get("resolved_status") or ("approved" if approved else "timeout"))
            if self._pending and self._pending.get("id") == req_id:
                self._pending = None
            clear_cb_now = clear_cb or self._clear_callback

        if clear_cb_now is not None:
            try:
                clear_cb_now(req_id)
            except Exception:
                pass

        emit(
            TOPIC_CONFIRM_CLEAR,
            {
                "id": req_id,
                "action_kind": record["action_kind"],
                "approved": approved,
                "status": status,
            },
            source="confirm_gate",
        )

        return {
            "approved": approved,
            "status": status,
            "id": req_id,
            "prompt": clean_title,
        }

    def try_resolve_voice(self, utterance: str) -> dict[str, Any] | None:
        with self._lock:
            has_pending = self._pending is not None
        if not has_pending:
            return None
        clean = re.sub(r"[.!?,:;\"'«»]+", " ", (utterance or "").strip()).strip()
        clean = " ".join(clean.split())
        if not clean:
            return None
        if _VOICE_YES_RE.fullmatch(clean):
            res = self.resolve(approved=True)
            if res.get("ok"):
                return {"handled": True, "approved": True, "reply": t("confirm.approved_toast") + "."}
        if _VOICE_NO_RE.fullmatch(clean):
            res = self.resolve(approved=False)
            if res.get("ok"):
                return {"handled": True, "approved": False, "reply": t("confirm.rejected_toast") + "."}
        return None


_GATE = ConfirmationGate()


def set_confirm_ui_callbacks(
    on_open: Callable[[dict[str, Any]], None] | None = None,
    on_clear: Callable[[str], None] | None = None,
) -> None:
    _GATE.set_ui_callbacks(on_open=on_open, on_clear=on_clear)


def request_confirmation(
    action_kind: str,
    title: str,
    detail: str = "",
    timeout_sec: float = 35.0,
) -> dict[str, Any]:
    return _GATE.request(
        action_kind=action_kind,
        title=title,
        detail=detail,
        timeout_sec=timeout_sec,
    )


def resolve_confirmation(req_id: str = "", approved: bool = False) -> dict[str, Any]:
    return _GATE.resolve(req_id=req_id, approved=approved)


def get_pending_confirmation() -> dict[str, Any] | None:
    return _GATE.get_pending()


def try_resolve_voice_confirmation(utterance: str) -> dict[str, Any] | None:
    return _GATE.try_resolve_voice(utterance)
