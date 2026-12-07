"""Account session persistence, QR onboarding, and watchdog reconnects for AyuGramBridge."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from friday.core.storage_utils import atomic_write_json


class AyuGramAuthMixin:
    """Session storage, background MTProto watchdog, and QR/2FA account lifecycle."""

    def _load_accounts_meta(self) -> None:
        import friday.tools.ayugram_bridge as _ab

        _ab.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        if not _ab.ACCOUNTS_FILE.is_file():
            self._accounts = {}
            return
        try:
            data = json.loads(_ab.ACCOUNTS_FILE.read_text(encoding="utf-8"))
            self._accounts = data if isinstance(data, dict) else {}
        except Exception:
            self._accounts = {}

    def _save_accounts_meta(self) -> None:
        import friday.tools.ayugram_bridge as _ab

        _ab.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        atomic_write_json(_ab.ACCOUNTS_FILE, self._accounts)

    async def _connect_saved_accounts(self) -> None:
        import friday.tools.ayugram_bridge as _ab

        if not _ab.get_telegram_api_id() or not _ab.get_telegram_api_hash():
            return

        async def _connect_one(label: str, meta: dict[str, Any]) -> None:
            sess_name = str(meta.get("session") or _ab._slugify(label))
            try:
                client = self._build_client(sess_name)
                await asyncio.wait_for(client.connect(), timeout=14.0)
                if await client.is_user_authorized():
                    self._clients[label] = client
                    self._attach_incoming_handler(label, client)
                else:
                    await client.disconnect()
            except Exception as exc:
                _ab.log_event("WARN", f"ayugram_connect {label}: {type(exc).__name__}: {exc}")

        items = list(self._accounts.items())
        if items:
            await asyncio.gather(*[_connect_one(lbl, meta) for lbl, meta in items], return_exceptions=True)

    async def _watchdog_check_once(self) -> int:
        """Reconnect any saved AyuGram account whose MTProto session disconnected."""
        import friday.tools.ayugram_bridge as _ab

        if not _ab.get_telegram_api_id() or not _ab.get_telegram_api_hash() or not self._accounts:
            return 0

        async def _check_one(label: str, meta: dict[str, Any]) -> int:
            client = self._clients.get(label)
            if client is not None:
                try:
                    if bool(client.is_connected()):
                        return 0
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(client.connect(), timeout=12.0)
                    if await client.is_user_authorized():
                        self._attach_incoming_handler(label, client)
                        _ab.log_event("WATCHDOG", f"ayugram_reconnected {label}")
                        return 1
                    await client.disconnect()
                except Exception:
                    pass
                self._clients.pop(label, None)

            sess_name = str(meta.get("session") or _ab._slugify(label))
            try:
                new_client = self._build_client(sess_name)
                await asyncio.wait_for(new_client.connect(), timeout=12.0)
                if await new_client.is_user_authorized():
                    self._clients[label] = new_client
                    self._attach_incoming_handler(label, new_client)
                    _ab.log_event("WATCHDOG", f"ayugram_reconnected {label}")
                    return 1
                await new_client.disconnect()
            except Exception as exc:
                now = time.time()
                last_w = self._watchdog_last_warn.get(label, 0.0)
                if (now - last_w) >= 120.0:
                    self._watchdog_last_warn[label] = now
                    _ab.log_event("WARN", f"ayugram_watchdog {label}: {type(exc).__name__}: {exc}")
            return 0

        results = await asyncio.gather(
            *[_check_one(lbl, meta) for lbl, meta in list(self._accounts.items())],
            return_exceptions=True,
        )
        return sum(r for r in results if isinstance(r, int))

    async def _watchdog_loop(self, interval_sec: float = 25.0) -> None:
        """Periodically verify and heal disconnected AyuGram sessions in background."""
        import friday.tools.ayugram_bridge as _ab

        while self._stop_event is not None and not self._stop_event.is_set():
            has_disconnected = False
            if self._accounts:
                if len(self._clients) < len(self._accounts):
                    has_disconnected = True
                else:
                    for cl in list(self._clients.values()):
                        try:
                            if not bool(cl.is_connected()):
                                has_disconnected = True
                                break
                        except Exception:
                            has_disconnected = True
                            break
            sleep_sec = 8.0 if has_disconnected else max(5.0, float(interval_sec))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_sec)
                break
            except TimeoutError:
                await self._watchdog_check_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                _ab.log_event("WARN", f"ayugram_watchdog_loop: {type(exc).__name__}: {exc}")

    async def _disconnect_all(self) -> None:
        for client in list(self._clients.values()):
            try:
                await client.disconnect()
            except Exception:
                pass
        self._clients.clear()
        if self._qr_client is not None:
            try:
                await self._qr_client.disconnect()
            except Exception:
                pass
            self._qr_client = None

    async def _finalize_authorized_qr(self, client: Any, label: str, session_name: str) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        me = await client.get_me()
        display = _ab._sender_title(me)
        uname = getattr(me, "username", None) or ""
        phone = getattr(me, "phone", None) or ""
        acc_label = label or (f"@{uname}" if uname else display)
        self._accounts[acc_label] = {
            "label": acc_label,
            "session": session_name,
            "user_id": getattr(me, "id", 0),
            "name": display,
            "username": uname,
            "phone": phone,
        }
        self._save_accounts_meta()
        old = self._clients.get(acc_label)
        if old is not None and old is not client:
            try:
                await old.disconnect()
            except Exception:
                pass
        self._clients[acc_label] = client
        self._attach_incoming_handler(acc_label, client)
        self._qr_client = None
        self._qr_login = None
        info = {
            "state": "authorized",
            "label": acc_label,
            "name": display,
            "username": uname,
            "qr_svg": "",
            "message": f"Аккаунт «{acc_label}» ({display}) успешно подключён!",
        }
        self._qr_state = info
        return info

    async def _cleanup_qr_pending(self) -> None:
        if self._qr_task and not self._qr_task.done():
            self._qr_task.cancel()
        self._qr_task = None
        if self._qr_client is not None:
            try:
                await self._qr_client.disconnect()
            except Exception:
                pass
            self._qr_client = None
        self._qr_login = None

    async def _start_qr_login_async(self, label: str) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        api_id = _ab.get_telegram_api_id()
        api_hash = _ab.get_telegram_api_hash()
        if not api_id or not api_hash:
            return {
                "ok": False,
                "needs_api_creds": True,
                "error": (
                    "Сначала укажи Telegram API ID и API Hash (один раз из прошлого проекта или с my.telegram.org) — "
                    "после этого любые аккаунты добавляются по QR-коду за 10 секунд."
                ),
            }

        await self._cleanup_qr_pending()
        clean_label = (label or "").strip() or f"аккаунт_{len(self._accounts) + 1}"
        sess_name = _ab._slugify(clean_label)

        sess_file = _ab.SESSIONS_DIR / f"{sess_name}.session"
        if sess_file.exists() and clean_label not in self._accounts:
            sess_name = f"{sess_name}_{int(time.time()) % 10000}"

        client = self._build_client(sess_name)
        await asyncio.wait_for(client.connect(), timeout=10.0)
        if await client.is_user_authorized():
            res = await self._finalize_authorized_qr(client, clean_label, sess_name)
            res["ok"] = True
            return res

        qr_login = await client.qr_login()
        svg = _ab._render_qr_svg(qr_login.url)
        self._qr_client = client
        self._qr_login = qr_login
        self._qr_label = clean_label
        self._qr_session_name = sess_name
        self._qr_state = {
            "state": "waiting_scan",
            "label": clean_label,
            "qr_svg": svg,
            "message": "Открой AyuGram / Telegram на телефоне → Настройки → Устройства → Подключить устройство и отсканируй QR.",
        }

        async def _wait_loop() -> None:
            try:
                for refresh_idx in range(4):
                    try:
                        await qr_login.wait(timeout=28)
                        await self._finalize_authorized_qr(client, clean_label, sess_name)
                        return
                    except TimeoutError:
                        if refresh_idx >= 3:
                            self._qr_state = {
                                "state": "error",
                                "qr_svg": "",
                                "message": "Время действия QR-кода истекло. Нажми «Подключить по QR» ещё раз.",
                            }
                            await self._cleanup_qr_pending()
                            return
                        await qr_login.recreate()
                        self._qr_state = {
                            "state": "waiting_scan",
                            "label": clean_label,
                            "qr_svg": _ab._render_qr_svg(qr_login.url),
                            "message": "QR-код обновлён — отсканируй с телефона.",
                        }
                    except _ab.SessionPasswordNeededError:
                        self._qr_state = {
                            "state": "needs_password",
                            "label": clean_label,
                            "qr_svg": "",
                            "message": "QR отсканирован! Введи облачный пароль (2FA) от аккаунта ниже.",
                        }
                        return
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._qr_state = {
                    "state": "error",
                    "qr_svg": "",
                    "message": f"Ошибка QR-входа: {exc}",
                }
                await self._cleanup_qr_pending()

        self._qr_task = asyncio.create_task(_wait_loop())
        return {"ok": True, **self._qr_state}

    def start_qr_login(self, label: str = "") -> dict[str, Any]:
        try:
            return self._run_coro(self._start_qr_login_async(label), timeout=18.0)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось запустить QR-вход: {exc}"}

    async def _submit_qr_password_async(self, password: str) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        client = self._qr_client
        if client is None or self._qr_state.get("state") != "needs_password":
            return {"ok": False, "error": "Нет активного QR-входа, ожидающего облачный пароль."}
        try:
            await client.sign_in(password=password)
            res = await self._finalize_authorized_qr(client, self._qr_label, self._qr_session_name)
            res["ok"] = True
            return res
        except _ab.PasswordHashInvalidError:
            self._qr_state["message"] = "Неверный облачный пароль. Попробуй ещё раз."
            return {"ok": False, "state": "needs_password", "error": "Неверный облачный пароль."}
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка 2FA: {exc}"}

    def submit_qr_password(self, password: str) -> dict[str, Any]:
        try:
            return self._run_coro(self._submit_qr_password_async(password), timeout=15.0)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def cancel_qr_login(self) -> dict[str, Any]:
        async def _cancel() -> None:
            await self._cleanup_qr_pending()
            self._qr_state = {"state": "idle", "qr_svg": "", "message": ""}

        try:
            self._run_coro(_cancel(), timeout=5.0)
        except Exception:
            self._qr_state = {"state": "idle", "qr_svg": "", "message": ""}
        return {"ok": True}

    def get_qr_status(self) -> dict[str, Any]:
        return dict(self._qr_state)

    def remove_account(self, label: str) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        target = (label or "").strip()
        if not target or target not in self._accounts:
            return {"ok": False, "error": f"Аккаунт '{target}' не найден."}

        async def _drop() -> None:
            client = self._clients.pop(target, None)
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass

        try:
            if self._started and self._loop is not None:
                self._run_coro(_drop(), timeout=5.0)
        except Exception:
            pass

        meta = self._accounts.pop(target, {})
        self._dialogs_cache.pop(target, None)
        self._save_accounts_meta()
        sess_name = str(meta.get("session") or "")
        if sess_name:
            for ext in (".session", ".session-journal"):
                (_ab.SESSIONS_DIR / f"{sess_name}{ext}").unlink(missing_ok=True)
        return {"ok": True, "removed": target}

    def reload_connections(self) -> None:
        import friday.tools.ayugram_bridge as _ab

        self._dialogs_cache.clear()

        async def _reload() -> None:
            for client in list(self._clients.values()):
                try:
                    await client.disconnect()
                except Exception:
                    pass
            self._clients.clear()
            await self._connect_saved_accounts()

        if self._started and self._loop is not None:
            try:
                self._run_coro(_reload(), timeout=15.0)
            except Exception as exc:
                _ab.log_event("WARN", f"ayugram_reload: {exc}")
