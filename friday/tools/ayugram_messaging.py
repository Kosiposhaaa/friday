"""Messaging, drafts, contact search, Cameo quotes, and desktop deep-link mixin for AyuGramBridge."""

from __future__ import annotations

import asyncio
from datetime import datetime
import os
import re
import subprocess
import time
from typing import Any


class AyuGramMessagingMixin:
    """Contact resolution, read/unread/draft/send/edit/delete, and AyuGram.exe opener."""

    async def _find_contact_async(self, query: str, account: str = "", limit: int = 8) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        clients = self._select_clients(account)
        if not clients:
            return {"status": "no_accounts", "error": "Нет подключённых аккаунтов AyuGram. Подключи аккаунт по QR в веб-панели."}

        now = time.time()
        clean_q = (query or "").strip()
        is_id_query = clean_q.isdigit()
        target_id = int(clean_q) if is_id_query else 0
        scored: list[tuple[int, str, Any, dict[str, Any]]] = []
        for acc_lbl, client in clients:
            cached = self._dialogs_cache.get(acc_lbl)
            if cached and (now - cached[0]) <= 45.0:
                dlg_entries = cached[1]
            else:
                dlg_entries = []
                async for dlg in client.iter_dialogs(limit=80):
                    ent = dlg.entity
                    name = dlg.name or _ab._sender_title(ent)
                    uname = getattr(ent, "username", None) or ""
                    unread_cnt = int(getattr(dlg, "unread_count", 0) or 0)
                    dlg_entries.append((ent, name, uname, unread_cnt))
                self._dialogs_cache[acc_lbl] = (now, dlg_entries)

            for ent, name, uname, unread_cnt in dlg_entries:
                ent_id = int(getattr(ent, "id", 0) or 0)
                sc = 100 if (is_id_query and ent_id == target_id) else _ab._match_score(query, name, uname)
                if sc > 0:
                    scored.append(
                        (
                            sc,
                            acc_lbl,
                            ent,
                            {
                                "account": acc_lbl,
                                "entity_id": ent_id,
                                "name": name,
                                "username": f"@{uname}" if uname else "",
                                "unread_count": unread_cnt,
                                "score": sc,
                            },
                        )
                    )
        if not scored and is_id_query and target_id > 0:
            for acc_lbl, client in clients:
                try:
                    ent = await client.get_entity(target_id)
                except Exception:
                    continue
                if ent is not None:
                    uname = getattr(ent, "username", None) or ""
                    scored.append(
                        (
                            100,
                            acc_lbl,
                            ent,
                            {
                                "account": acc_lbl,
                                "entity_id": int(getattr(ent, "id", target_id) or target_id),
                                "name": _ab._sender_title(ent),
                                "username": f"@{uname}" if uname else "",
                                "unread_count": 0,
                                "score": 100,
                            },
                        )
                    )
                    break
        scored.sort(key=lambda x: x[0], reverse=True)
        return {
            "status": "ok",
            "query": query,
            "count": len(scored),
            "matches": [item[3] for item in scored[:limit]],
            "_raw": scored,
        }

    def find_contact(self, query: str, account: str = "") -> dict[str, Any]:
        try:
            res = self._run_coro(self._find_contact_async(query=query, account=account), timeout=12.0)
            res.pop("_raw", None)
            return res
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _read_unread_async(
        self,
        account: str = "",
        limit: int = 6,
        include_groups: bool = False,
    ) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        clients = self._select_clients(account)
        if not clients:
            return {"status": "no_accounts", "error": "Нет подключённых аккаунтов AyuGram."}

        chats: list[dict[str, Any]] = []
        for acc_lbl, client in clients:
            async for dlg in client.iter_dialogs(limit=60, archived=False):
                unread = int(getattr(dlg, "unread_count", 0) or 0)
                if unread <= 0:
                    continue
                ent = dlg.entity
                if ent is not None and getattr(ent, "bot", False):
                    continue
                is_user = bool(getattr(dlg, "is_user", False))
                is_group = bool(getattr(dlg, "is_group", False))
                if not include_groups:
                    if not is_user:
                        continue
                else:
                    if not (is_user or is_group):
                        continue
                msgs_out: list[str] = []
                async for m in client.iter_messages(ent, limit=min(3, unread)):
                    txt = (m.text or m.message or "[медиа]").strip().replace("\n", " ")[:180]
                    msgs_out.append(txt)
                msgs_out.reverse()
                uname = getattr(ent, "username", None) or ""
                chats.append(
                    {
                        "account": acc_lbl,
                        "chat": dlg.name or _ab._sender_title(ent),
                        "username": f"@{uname}" if uname else "",
                        "unread_count": unread,
                        "last_messages": msgs_out,
                    }
                )
                if len(chats) >= limit:
                    break
            if len(chats) >= limit:
                break
        return {"status": "ok", "count": len(chats), "unread_chats": chats}

    def read_unread(self, account: str = "", limit: int = 6, include_groups: bool = False) -> dict[str, Any]:
        try:
            return self._run_coro(
                self._read_unread_async(account=account, limit=int(limit), include_groups=bool(include_groups)),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _read_chat_async(self, contact: str, account: str = "", limit: int = 8) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        hit = await self._find_contact_async(contact, account=account, limit=5)
        if hit.get("status") != "ok":
            return hit
        raw = hit.get("_raw") or []
        if not raw:
            return {"status": "not_found", "error": f"Контакт или чат '{contact}' не найден в подключённых аккаунтах."}
        _sc, acc_lbl, ent, meta = raw[0]
        client = self._clients[acc_lbl]
        items: list[dict[str, Any]] = []
        async for m in client.iter_messages(ent, limit=max(1, min(40, int(limit)))):
            sender = "Я" if m.out else _ab._sender_title(await m.get_sender())
            dt = m.date.strftime("%H:%M") if isinstance(m.date, datetime) else ""
            txt = (m.text or m.message or "[медиа]").strip()[:300]
            items.append({"id": int(m.id), "time": dt, "from": sender, "out": bool(m.out), "text": txt})
        items.reverse()
        return {
            "status": "ok",
            "account": acc_lbl,
            "chat": meta["name"],
            "username": meta["username"],
            "messages": items,
        }

    def read_chat(self, contact: str, account: str = "", limit: int = 8) -> dict[str, Any]:
        if not (contact or "").strip():
            return self.read_unread(account=account, limit=limit)
        try:
            return self._run_coro(self._read_chat_async(contact=contact, account=account, limit=int(limit)), timeout=15.0)
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _resolve_single_contact_async(
        self,
        contact: str,
        account: str = "",
    ) -> tuple[dict[str, Any] | None, tuple[str, Any, dict[str, Any]] | None]:
        """Resolve a single contact across connected accounts, returning (err_dict, None) or (None, (acc_lbl, entity, meta))."""
        hit = await self._find_contact_async(contact, account=account, limit=5)
        if hit.get("status") != "ok":
            return hit, None
        raw = hit.get("_raw") or []
        if not raw:
            return {"status": "not_found", "error": f"Контакт '{contact}' не найден ни в одном аккаунте AyuGram."}, None

        if len(raw) >= 2 and not account.strip():
            sc0, acc0, _e0, m0 = raw[0]
            sc1, acc1, _e1, m1 = raw[1]
            if sc0 < 95 and abs(sc0 - sc1) <= 10 and (m0["entity_id"] != m1["entity_id"] or acc0 != acc1):
                return {
                    "status": "ambiguous",
                    "candidates": [m0, m1],
                    "hint": "Найдено несколько похожих контактов — уточни у пользователя кому и с какого аккаунта писать.",
                }, None

        _sc, acc_lbl, ent, meta = raw[0]
        return None, (acc_lbl, ent, meta)

    async def _save_draft_async(
        self,
        contact: str,
        text: str,
        account: str = "",
    ) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        err, resolved = await self._resolve_single_contact_async(contact=contact, account=account)
        if err is not None or resolved is None:
            return err or {"status": "error", "error": "Контакт не найден."}
        acc_lbl, ent, meta = resolved
        clean_text = (text or "").strip()
        client = self._clients[acc_lbl]
        await client(_ab.SaveDraftRequest(peer=ent, message=clean_text))
        eid = meta.get("entity_id")
        if clean_text:
            self._last_draft = {
                "ts": time.time(),
                "account": acc_lbl,
                "entity": ent,
                "meta": meta,
                "text": clean_text,
            }
        else:
            if (
                self._last_draft
                and self._last_draft.get("account") == acc_lbl
                and self._last_draft.get("meta", {}).get("entity_id") == eid
            ):
                self._last_draft = None
            if (
                self._last_pending_send
                and self._last_pending_send.get("account") == acc_lbl
                and self._last_pending_send.get("meta", {}).get("entity_id") == eid
            ):
                self._last_pending_send = None
        return {
            "status": "draft_saved" if clean_text else "draft_cleared",
            "account": acc_lbl,
            "recipient": meta["name"],
            "username": meta["username"],
            "text": clean_text,
        }

    async def _clear_draft_async(self, contact: str = "", account: str = "") -> dict[str, Any]:
        """Clear an unsent AyuGram draft via SaveDraftRequest(message='') — NEVER deletes sent messages."""
        import friday.tools.ayugram_bridge as _ab

        clean_contact = (contact or "").strip()
        clean_acc = (account or "").strip()

        def _clear_cached_refs(acc_lbl: str, entity_id: Any) -> None:
            if (
                self._last_draft
                and self._last_draft.get("account") == acc_lbl
                and self._last_draft.get("meta", {}).get("entity_id") == entity_id
            ):
                self._last_draft = None
            if (
                self._last_pending_send
                and self._last_pending_send.get("account") == acc_lbl
                and self._last_pending_send.get("meta", {}).get("entity_id") == entity_id
            ):
                self._last_pending_send = None

        if clean_contact:
            err, resolved = await self._resolve_single_contact_async(contact=clean_contact, account=clean_acc)
            if err is not None or resolved is None:
                return err or {"status": "not_found", "error": f"Контакт '{clean_contact}' не найден."}
            acc_lbl, ent, meta = resolved
            client = self._clients.get(acc_lbl)
            if client is None:
                return {"status": "error", "error": f"Аккаунт '{acc_lbl}' не подключён."}
            await client(_ab.SaveDraftRequest(peer=ent, message=""))
            _clear_cached_refs(acc_lbl, meta.get("entity_id"))
            return {
                "status": "draft_cleared",
                "account": acc_lbl,
                "recipient": meta["name"],
                "username": meta["username"],
            }

        now = time.time()
        for cached in (self._last_draft, self._last_pending_send):
            if not cached or (now - float(cached.get("ts") or 0)) > 1800.0:
                continue
            acc_lbl = str(cached.get("account") or "")
            if clean_acc and acc_lbl.lower() != clean_acc.lower():
                continue
            client = self._clients.get(acc_lbl)
            if client is None:
                continue
            ent = cached.get("entity")
            meta = cached.get("meta") or {}
            await client(_ab.SaveDraftRequest(peer=ent, message=""))
            _clear_cached_refs(acc_lbl, meta.get("entity_id"))
            return {
                "status": "draft_cleared",
                "account": acc_lbl,
                "recipient": str(meta.get("name") or ""),
                "username": str(meta.get("username") or ""),
                "cleared_text": str(cached.get("text") or "")[:120],
            }

        clients = self._select_clients(clean_acc)
        if not clients:
            return {"status": "no_accounts", "error": "Нет подключённых аккаунтов AyuGram."}

        candidates: list[tuple[float, str, Any, Any, str, str]] = []
        for acc_lbl, client in clients:
            try:
                async for dlg in client.iter_dialogs(limit=30):
                    dr = getattr(dlg, "draft", None)
                    if dr is None or getattr(dr, "is_empty", True):
                        continue
                    dr_txt = str(getattr(dr, "text", "") or "").strip()
                    if not dr_txt:
                        continue
                    dr_dt = getattr(dr, "date", None)
                    ts_val = dr_dt.timestamp() if isinstance(dr_dt, datetime) else 0.0
                    rec_name = dlg.name or _ab._sender_title(dlg.entity)
                    candidates.append((ts_val, acc_lbl, client, dlg.entity, rec_name, dr_txt))
            except Exception:
                continue

        if not candidates:
            return {"status": "not_found", "error": "Активных черновиков в AyuGram не найдено."}

        candidates.sort(key=lambda item: item[0], reverse=True)
        _, acc_lbl, client, ent, rec_name, dr_txt = candidates[0]
        await client(_ab.SaveDraftRequest(peer=ent, message=""))
        uname = getattr(ent, "username", None) or ""
        return {
            "status": "draft_cleared",
            "account": acc_lbl,
            "recipient": rec_name,
            "username": f"@{uname}" if uname else "",
            "cleared_text": dr_txt[:120],
        }

    def clear_draft(self, contact: str = "", account: str = "") -> dict[str, Any]:
        try:
            return self._run_coro(
                self._clear_draft_async(contact=contact, account=account),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def save_draft(self, contact: str, text: str, account: str = "") -> dict[str, Any]:
        try:
            return self._run_coro(
                self._save_draft_async(contact=contact, text=text, account=account),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _send_message_async(
        self,
        contact: str,
        text: str,
        account: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        clean_text = (text or "").strip()
        if not clean_text:
            return {"status": "error", "error": "Текст сообщения пустой."}

        resolved: tuple[str, Any, dict[str, Any]] | None = None
        if (contact or "").strip():
            err, resolved = await self._resolve_single_contact_async(contact=contact, account=account)
            if err is not None:
                if (
                    confirmed
                    and self._last_pending_send
                    and (time.time() - float(self._last_pending_send.get("ts", 0))) <= 120.0
                ):
                    p = self._last_pending_send
                    resolved = (p["account"], p["entity"], p["meta"])
                else:
                    return err
        elif confirmed and self._last_pending_send and (time.time() - float(self._last_pending_send.get("ts", 0))) <= 120.0:
            p = self._last_pending_send
            resolved = (p["account"], p["entity"], p["meta"])
        else:
            return {"status": "error", "error": "Укажи contact получателя."}

        assert resolved is not None
        acc_lbl, ent, meta = resolved
        client = self._clients[acc_lbl]
        if _ab.is_ayugram_confirm_send() and not confirmed:
            draft_ok = False
            try:
                await client(_ab.SaveDraftRequest(peer=ent, message=clean_text))
                draft_ok = True
            except Exception:
                pass
            draft_entry = {
                "ts": time.time(),
                "account": acc_lbl,
                "entity": ent,
                "meta": meta,
                "text": clean_text,
            }
            self._last_pending_send = draft_entry
            if draft_ok:
                self._last_draft = dict(draft_entry)
            return {
                "status": "needs_confirmation",
                "draft_saved": draft_ok,
                "account": acc_lbl,
                "recipient": meta["name"],
                "username": meta["username"],
                "text": clean_text,
                "hint": (
                    "Черновик уже лежит в чате AyuGram; назови получателя, аккаунт и текст, "
                    "спроси отправлять ли; после 'да' вызови send с confirmed=True."
                ),
            }

        self._last_pending_send = None
        if (
            self._last_draft
            and self._last_draft.get("account") == acc_lbl
            and self._last_draft.get("meta", {}).get("entity_id") == meta.get("entity_id")
        ):
            self._last_draft = None
        sent_msg = await client.send_message(ent, clean_text)
        msg_id = int(getattr(sent_msg, "id", 0) or 0)
        if msg_id > 0:
            chat_key = f"{acc_lbl}:{meta.get('entity_id', 0)}"
            self._last_sent_msg[chat_key] = msg_id
            self._last_sent_msg["__latest__"] = (acc_lbl, ent, meta, msg_id)
        try:
            await client(_ab.SaveDraftRequest(peer=ent, message=""))
        except Exception:
            pass
        return {
            "status": "sent",
            "account": acc_lbl,
            "recipient": meta["name"],
            "username": meta["username"],
            "message_id": msg_id,
            "text": clean_text,
        }

    async def _resolve_target_message_async(
        self,
        contact: str = "",
        account: str = "",
        message_id: int = 0,
    ) -> tuple[dict[str, Any] | None, tuple[str, Any, Any, dict[str, Any], int] | None]:
        acc_lbl = ""
        ent = None
        meta: dict[str, Any] = {}
        mid = int(message_id or 0)

        if (contact or "").strip():
            err, resolved = await self._resolve_single_contact_async(contact=contact, account=account)
            if err is not None or resolved is None:
                return err or {"status": "error", "error": "Контакт не найден."}, None
            acc_lbl, ent, meta = resolved
        else:
            latest = self._last_sent_msg.get("__latest__")
            if not latest:
                return {"status": "error", "error": "Укажи contact чата для удаления/редактирования."}, None
            acc_lbl, ent, meta, mid_latest = latest
            if mid <= 0:
                mid = int(mid_latest)

        client = self._clients.get(acc_lbl)
        if client is None:
            return {"status": "error", "error": f"Аккаунт '{acc_lbl}' не подключён."}, None

        if mid <= 0:
            chat_key = f"{acc_lbl}:{meta.get('entity_id', 0)}"
            cached_id = self._last_sent_msg.get(chat_key)
            if isinstance(cached_id, int) and cached_id > 0:
                mid = cached_id
            else:
                latest_any = 0
                async for m in client.iter_messages(ent, limit=15):
                    if latest_any == 0:
                        latest_any = int(m.id)
                    if m.out:
                        mid = int(m.id)
                        break
                if mid <= 0:
                    mid = latest_any

        if mid <= 0:
            return {"status": "not_found", "error": "Не найдено сообщение для удаления/редактирования."}, None
        return None, (acc_lbl, client, ent, meta, mid)

    async def _delete_message_async(
        self,
        contact: str = "",
        account: str = "",
        message_id: int = 0,
        for_everyone: bool = True,
    ) -> dict[str, Any]:
        err, resolved = await self._resolve_target_message_async(contact=contact, account=account, message_id=message_id)
        if err is not None or resolved is None:
            return err or {"status": "error", "error": "Сообщение не найдено."}
        acc_lbl, client, ent, meta, target_id = resolved
        await client.delete_messages(ent, [target_id], revoke=bool(for_everyone))
        chat_key = f"{acc_lbl}:{meta.get('entity_id', 0)}"
        if self._last_sent_msg.get(chat_key) == target_id:
            self._last_sent_msg.pop(chat_key, None)
        latest = self._last_sent_msg.get("__latest__")
        if latest and latest[3] == target_id:
            self._last_sent_msg.pop("__latest__", None)
        return {
            "status": "deleted",
            "account": acc_lbl,
            "recipient": meta.get("name", ""),
            "message_id": target_id,
            "for_everyone": bool(for_everyone),
        }

    def delete_message(
        self,
        contact: str = "",
        account: str = "",
        message_id: int = 0,
        for_everyone: bool = True,
    ) -> dict[str, Any]:
        try:
            return self._run_coro(
                self._delete_message_async(
                    contact=contact,
                    account=account,
                    message_id=int(message_id or 0),
                    for_everyone=bool(for_everyone),
                ),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _edit_message_async(
        self,
        contact: str = "",
        text: str = "",
        account: str = "",
        message_id: int = 0,
    ) -> dict[str, Any]:
        clean_text = (text or "").strip()
        if not clean_text:
            return {"status": "error", "error": "Укажи новый text сообщения."}
        err, resolved = await self._resolve_target_message_async(contact=contact, account=account, message_id=message_id)
        if err is not None or resolved is None:
            return err or {"status": "error", "error": "Сообщение не найдено."}
        acc_lbl, client, ent, meta, target_id = resolved
        await client.edit_message(ent, target_id, clean_text)
        return {
            "status": "edited",
            "account": acc_lbl,
            "recipient": meta.get("name", ""),
            "message_id": target_id,
            "text": clean_text,
        }

    def edit_message(
        self,
        contact: str = "",
        text: str = "",
        account: str = "",
        message_id: int = 0,
    ) -> dict[str, Any]:
        try:
            return self._run_coro(
                self._edit_message_async(
                    contact=contact,
                    text=text,
                    account=account,
                    message_id=int(message_id or 0),
                ),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def send_message(
        self,
        contact: str,
        text: str,
        account: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        try:
            return self._run_coro(
                self._send_message_async(contact=contact, text=text, account=account, confirmed=bool(confirmed)),
                timeout=15.0,
            )
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _send_cameo_quote_async(
        self,
        account: str,
        chat_id: int,
        text: str,
        reply_to_msg_id: int = 0,
    ) -> dict[str, Any]:
        import friday.tools.ayugram_bridge as _ab

        clean_text = (text or "").strip()
        try:
            if not clean_text:
                return {"status": "error", "error": "Текст ответа пустой."}
            client = self._clients.get(account)
            if client is None:
                return {"status": "error", "error": f"Аккаунт '{account}' не подключён."}
            target_id = int(chat_id)
            try:
                entity = await client.get_input_entity(target_id)
            except Exception:
                entity = await client.get_entity(target_id)
            try:
                async with client.action(entity, "typing"):
                    await asyncio.sleep(0.65)
            except Exception:
                pass
            html_body = _ab.format_cameo_blockquote_html(clean_text)
            reply_arg = int(reply_to_msg_id) if int(reply_to_msg_id or 0) > 0 else None
            sent_msg = await client.send_message(
                entity,
                html_body,
                parse_mode="html",
                reply_to=reply_arg,
            )
            sent_id = int(getattr(sent_msg, "id", 0) or 0)
            if sent_id > 0:
                with self._lock:
                    self._cameo_sent_ids.add((account, sent_id))
                    if len(self._cameo_sent_ids) > 200:
                        self._cameo_sent_ids = set(list(self._cameo_sent_ids)[-100:])
                chat_key = f"{account}:{abs(target_id)}"
                self._last_sent_msg[chat_key] = sent_id
                self._last_sent_msg["__latest__"] = (account, entity, {"entity_id": abs(target_id), "name": str(target_id)}, sent_id)
            return {
                "status": "sent",
                "account": account,
                "chat_id": target_id,
                "message_id": sent_id,
                "text": clean_text,
            }
        finally:
            self.clear_cameo_in_flight(account, chat_id)

    def send_cameo_quote(
        self,
        account: str,
        chat_id: int,
        text: str,
        reply_to_msg_id: int = 0,
    ) -> dict[str, Any]:
        try:
            return self._run_coro(
                self._send_cameo_quote_async(
                    account=account,
                    chat_id=int(chat_id),
                    text=text,
                    reply_to_msg_id=int(reply_to_msg_id or 0),
                ),
                timeout=15.0,
            )
        except Exception as exc:
            self.clear_cameo_in_flight(account, chat_id)
            return {"status": "error", "error": str(exc)}

    def open_in_ayugram(self, contact: str = "", account: str = "") -> dict[str, Any]:
        """Open AyuGram.exe on contact chat, refusing false success when desktop account differs."""
        import friday.tools.ayugram_bridge as _ab

        exe_path = _ab.get_ayugram_exe_path()
        if not os.path.isfile(exe_path):
            return {"status": "error", "error": f"AyuGram.exe не найден по пути: {exe_path}"}

        req_acc = (account or "").strip()
        target_acc = self._resolve_account_label(req_acc) if req_acc else ""
        if req_acc and not target_acc and self._accounts:
            return {
                "status": "not_found",
                "error": f"Аккаунт «{req_acc}» не найден среди подключённых ({', '.join(self._accounts.keys())}).",
            }

        deep_link = ""
        resolved_name = ""
        clean_contact = (contact or "").strip()
        if clean_contact:
            uname = clean_contact.lstrip("@") if clean_contact.startswith("@") else ""
            entity_id = 0
            if not uname and self._clients:
                try:
                    hit = self.find_contact(clean_contact, account=target_acc or req_acc)
                    matches = hit.get("matches") or []
                    if matches:
                        top = matches[0]
                        uname = str(top.get("username") or "").lstrip("@")
                        entity_id = int(top.get("entity_id") or 0)
                        resolved_name = str(top.get("name") or "")
                        if not target_acc and top.get("account"):
                            target_acc = str(top["account"])
                except Exception:
                    pass
            if uname:
                deep_link = f"tg://resolve?domain={uname}"
            elif entity_id:
                deep_link = f"tg://openmessage?user_id={entity_id}"
            else:
                return {
                    "status": "not_found",
                    "error": f"Контакт «{clean_contact}» не найден в {target_acc or 'AyuGram'}.",
                }

        if req_acc:
            win_hwnd, raw_title = _ab._detect_desktop_ayugram_window()
            win_title = _ab._clean_window_title(raw_title)
            if win_hwnd and win_title:
                meta = self._accounts.get(target_acc) or {}
                acc_tokens = [
                    t.lower()
                    for t in (
                        str(meta.get("name") or ""),
                        str(meta.get("username") or ""),
                        *(re.split(r"[\s_.-]+", target_acc or req_acc)),
                    )
                    if len(t.strip()) >= 3
                    and t.strip().lower() not in {"личный", "рабочий", "основной", "аккаунт"}
                ]
                win_low = win_title.lower()
                if acc_tokens and not any(tok in win_low for tok in acc_tokens):
                    acc_display = target_acc or req_acc
                    return {
                        "status": "account_switch_required",
                        "requested_account": acc_display,
                        "active_window_title": win_title,
                        "contact": resolved_name or clean_contact,
                        "deep_link": deep_link,
                        "error": (
                            f"В окне AyuGram сейчас открыт аккаунт «{win_title}», а AyuGram не умеет сам "
                            f"переключать профиль по команде. Переключи аккаунт слева на «{acc_display}», "
                            "и я открою чат (или могу прочитать/написать с него в фоне прямо сейчас)."
                        ),
                    }

        try:
            cmd = [exe_path, deep_link] if deep_link else [exe_path]
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {
                "status": "ok",
                "exe": exe_path,
                "opened_chat": resolved_name or clean_contact,
                "account": target_acc,
                "deep_link": deep_link,
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc)}
