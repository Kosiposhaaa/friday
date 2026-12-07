"""Modular Plugin Manager for Friday (toggleable features, hot lifecycle & health isolation)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
from collections.abc import Callable

from friday.config import (
    PROJECT_ROOT,
    get_ui_language,
    is_clipboard_guard_enabled,
    save_clipboard_guard_enabled,
)
from friday.core.event_bus import TOPIC_PLUGIN_STATE_CHANGED, emit
from friday.core.storage_utils import atomic_write_json
from friday.logger import log_event

DEFAULT_PLUGINS_STATE_PATH: Path = PROJECT_ROOT / "data" / "plugins_state.json"

PLUGIN_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "comms", "name_ru": "Связь", "name_en": "Communications"},
    {"id": "web_media", "name_ru": "Браузер и сервисы", "name_en": "Web & Services"},
    {"id": "automation", "name_ru": "Экран и автоматизация", "name_en": "Screen & Automation"},
    {"id": "background", "name_ru": "Фон и защита", "name_en": "Background & Guard"},
    {"id": "external", "name_ru": "Внешние плагины", "name_en": "External Plugins"},
)


@dataclass(frozen=True)
class PluginSpec:
    """Static metadata describing a toggleable Friday module."""

    id: str
    name_ru: str
    name_en: str
    desc_ru: str
    desc_en: str
    category: str
    depends_on: tuple[str, ...] = ()
    has_background_service: bool = False
    default_enabled: bool = True
    settings_tab: str = ""
    settings_subtab: str = ""
    is_external: bool = False
    version: str = ""
    author: str = ""
    plugin_dir: str = ""
    prompt_hint: str = ""


PLUGIN_CATALOG: tuple[PluginSpec, ...] = (
    # --- Comms ---
    PluginSpec(
        id="ayugram",
        name_ru="AyuGram (Telegram)",
        name_en="AyuGram (Telegram)",
        desc_ru="Фоновый мультиаккаунт Telegram: чтение чатов, черновики, отправка, автоответчик и камео.",
        desc_en="Background multi-account Telegram bridge: read chats, cloud drafts, send, away auto-reply and cameo.",
        category="comms",
        has_background_service=True,
        settings_tab="telegram",
    ),
    PluginSpec(
        id="tg_calls",
        name_ru="Звонки в Telegram",
        name_en="Telegram Calls",
        desc_ru="Автономные голосовые звонки контактам в Telegram с ИИ-собеседником и миссией.",
        desc_en="Autonomous AI voice calls to Telegram contacts with live mission reporting.",
        category="comms",
        depends_on=("ayugram",),
        has_background_service=True,
        settings_tab="telegram",
    ),
    PluginSpec(
        id="phone_bot",
        name_ru="Бот связи с телефоном",
        name_en="Phone Telegram Bot",
        desc_ru="Удалённое управление ПК с телефона, отправка файлов, скриншотов и буфера через Telegram-бота.",
        desc_en="Remote PC control from your phone via Telegram bot: files, screenshots, clipboard and voice commands.",
        category="comms",
        has_background_service=True,
        settings_tab="telegram",
    ),
    # --- Web & Media ---
    PluginSpec(
        id="browser_bridge",
        name_ru="Мост браузера (Brave/Chrome)",
        name_en="Browser Bridge (Brave/Chrome)",
        desc_ru="Чтение вкладок, сканирование страниц, клики, заполнение форм и управление видео без перехвата мыши.",
        desc_en="Background tab listing, DOM scan, clicks, form filling and video control without stealing the mouse.",
        category="web_media",
        has_background_service=True,
        settings_tab="apps",
    ),
    PluginSpec(
        id="site_recipes",
        name_ru="Рецепты киносайтов",
        name_en="Media Site Recipes",
        desc_ru="Быстрый поиск и включение фильмов, сериалов и аниме в 1 шаг по знакомым стриминг-сайтам.",
        desc_en="One-step movie, series and anime episode search/playback recipes on streaming websites.",
        category="web_media",
        depends_on=("browser_bridge",),
        has_background_service=False,
        settings_tab="apps",
    ),
    PluginSpec(
        id="spicetify",
        name_ru="Spicetify (Spotify)",
        name_en="Spicetify (Spotify)",
        desc_ru="Фоновый мост Spotify: мгновенный поиск треков, очередь, лайки и отдельная громкость Spotify.",
        desc_en="Background Spotify bridge for instant track search, queue control, likes and Spotify volume.",
        category="web_media",
        has_background_service=True,
        settings_tab="apps",
    ),
    PluginSpec(
        id="google_workspace",
        name_ru="Google Workspace",
        name_en="Google Workspace",
        desc_ru="Фоновый доступ к Gmail, Google Календарю, Google Диску и таблицам через OAuth.",
        desc_en="Direct OAuth integration for Gmail, Google Calendar, Drive and Sheets without opening browser tabs.",
        category="web_media",
        has_background_service=False,
        settings_tab="apps",
    ),
    PluginSpec(
        id="imap_mail",
        name_ru="Почта IMAP",
        name_en="IMAP Mail",
        desc_ru="Чтение писем и кодов подтверждения из любых почтовых ящиков (Mail.ru, Яндекс, Outlook, Gmail).",
        desc_en="Read recent emails and OTP verification codes across any IMAP mailbox.",
        category="web_media",
        has_background_service=False,
        settings_tab="apps",
    ),
    # --- Screen & Automation ---
    PluginSpec(
        id="macro_recorder",
        name_ru="Запись действий (Record & Replay)",
        name_en="Action Recorder (Record & Replay)",
        desc_ru="Режим «покажи мышкой — я запомню»: превращает твои действия в сохранённый сценарий.",
        desc_en="Semantic action recording («watch me do it») that compiles your clicks/apps into reusable routines.",
        category="automation",
        has_background_service=False,
        settings_tab="memory",
    ),
    PluginSpec(
        id="desktop_scenes",
        name_ru="Сцены рабочего стола",
        name_en="Desktop Scenes",
        desc_ru="Сохранение и восстановление наборов открытых окон, папок и вкладок одной командой или хоткеем.",
        desc_en="Save and restore workspaces of windows, Explorer folders and browser tabs via voice or hotkeys.",
        category="automation",
        has_background_service=False,
        settings_tab="memory",
    ),
    PluginSpec(
        id="local_recall",
        name_ru="Локальный Recall",
        name_en="Local Recall",
        desc_ru="Локальная история открытых окон и посещённых страниц для поиска «что я вчера смотрел».",
        desc_en="Local timeline of recently visited pages and windows to recall what you viewed earlier.",
        category="automation",
        has_background_service=True,
        settings_tab="memory",
    ),
    # --- Background & Guard ---
    PluginSpec(
        id="app_watcher",
        name_ru="Игровой режим и батарея",
        name_en="Game Mode & Battery Watch",
        desc_ru="Автоматически приглушает лишние звуки в играх, копит сводку событий и предупреждает о низком заряде.",
        desc_en="Auto-enables quiet Game Mode in fullscreen games, buffers missed alerts and warns on low battery.",
        category="background",
        has_background_service=True,
        settings_tab="apps",
    ),
    PluginSpec(
        id="clipboard_guard",
        name_ru="Защита буфера обмена",
        name_en="Clipboard Hijack Guard",
        desc_ru="Мониторит подмену криптокошельков и подозрительных адресов в буфере обмена.",
        desc_en="Monitors clipboard for clipper malware replacing crypto wallet addresses.",
        category="background",
        has_background_service=True,
        settings_tab="health",
    ),
    PluginSpec(
        id="mcp_hub",
        name_ru="Внешние MCP-серверы",
        name_en="MCP Server Hub",
        desc_ru="Подключение внешних инструментов по Model Context Protocol (GitHub, Notion, базы и др.).",
        desc_en="Connects external Model Context Protocol servers (GitHub, Notion, databases and custom tools).",
        category="background",
        has_background_service=True,
        settings_tab="mcp",
    ),
    PluginSpec(
        id="cron_subagents",
        name_ru="Расписание и фоновые субагенты",
        name_en="Cron Jobs & Subagents",
        desc_ru="Периодические задачи по cron и запуск параллельных фоновых субагентов.",
        desc_en="Scheduled recurring cron automations and parallel background subagent tasks.",
        category="background",
        has_background_service=True,
        settings_tab="memory",
    ),
)

_SPEC_BY_ID: dict[str, PluginSpec] = {spec.id: spec for spec in PLUGIN_CATALOG}
_DEPENDENTS_MAP: dict[str, tuple[str, ...]] = {
    spec.id: tuple(other.id for other in PLUGIN_CATALOG if spec.id in other.depends_on)
    for spec in PLUGIN_CATALOG
}

PLUGIN_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "id": "full",
        "name_ru": "Всё включено",
        "name_en": "All Enabled",
        "desc_ru": "Все 15 модулей активны — полная конфигурация по умолчанию.",
        "desc_en": "All 15 modules active — full default configuration.",
        "enabled_ids": tuple(spec.id for spec in PLUGIN_CATALOG),
    },
    {
        "id": "light",
        "name_ru": "Лёгкий режим",
        "name_en": "Lightweight",
        "desc_ru": "Минимум фоновых потоков: только браузер и музыка.",
        "desc_en": "Minimal background threads: only browser bridge and Spotify.",
        "enabled_ids": ("browser_bridge", "spicetify"),
    },
    {
        "id": "international_en",
        "name_ru": "Международный (EN)",
        "name_en": "International (EN)",
        "desc_ru": "Оптимально для EN-аудитории: Google, Spotify, MCP, без TG-мостов и ру-рецептов.",
        "desc_en": "Curated for EN users: Google, Spotify, MCP, without Telegram bridges or RU recipes.",
        "enabled_ids": tuple(
            spec.id
            for spec in PLUGIN_CATALOG
            if spec.id not in {"ayugram", "tg_calls", "phone_bot", "site_recipes"}
        ),
    },
)
_PROFILE_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in PLUGIN_PROFILES}


@dataclass
class _LifecycleHooks:
    start: Callable[[], Any] | None = None
    stop: Callable[[], Any] | None = None
    is_running: Callable[[], bool] | None = None


def _toposort_plugin_ids(ids: list[str] | tuple[str, ...], *, reverse: bool = False) -> list[str]:
    """Order plugin IDs so dependencies come before dependents (or reverse for stopping)."""
    wanted = set(ids)
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def _visit(pid: str) -> None:
        if pid in visited or pid not in _SPEC_BY_ID:
            return
        if pid in visiting:
            return
        visiting.add(pid)
        spec = _SPEC_BY_ID[pid]
        for dep in spec.depends_on:
            if dep in wanted:
                _visit(dep)
        visiting.remove(pid)
        visited.add(pid)
        ordered.append(pid)

    for pid in ids:
        _visit(pid)
    return list(reversed(ordered)) if reverse else ordered


class PluginManager:
    """Thread-safe registry, persistent toggle state, and lifecycle supervisor."""

    def __init__(self, state_path: Path | None = None, *, is_test: bool = False) -> None:
        self._lock = threading.RLock()
        if state_path is not None:
            self._state_path = Path(state_path)
            self._is_test = bool(is_test)
        else:
            env_path = os.getenv("FRIDAY_PLUGINS_STATE_PATH", "").strip()
            self._state_path = Path(env_path) if env_path else DEFAULT_PLUGINS_STATE_PATH
            self._is_test = bool(is_test or env_path)
        self._enabled: dict[str, bool] = {}
        self._raw_saved_enabled: dict[str, bool] = {}
        self._external_specs: dict[str, PluginSpec] = {}
        self._external_schemas: dict[str, list[dict[str, Any]]] = {}
        self._hooks: dict[str, _LifecycleHooks] = {}
        self._running: dict[str, bool] = {}
        self._errors: dict[str, str] = {}
        self._started_once = False
        self._load_state()

    def _all_specs(self) -> list[PluginSpec]:
        with self._lock:
            return [*PLUGIN_CATALOG, *self._external_specs.values()]

    def _get_spec(self, pid: str) -> PluginSpec | None:
        clean = (pid or "").strip().lower()
        return _SPEC_BY_ID.get(clean) or self._external_specs.get(clean)

    def _dependents_of(self, pid: str) -> list[str]:
        clean = (pid or "").strip().lower()
        return [spec.id for spec in self._all_specs() if clean in spec.depends_on]

    def _toposort_ids(self, ids: list[str] | tuple[str, ...], *, reverse: bool = False) -> list[str]:
        """Order built-in and external plugin IDs so dependencies precede dependents."""
        wanted = set(ids)
        ordered: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def _visit(pid: str) -> None:
            spec = self._get_spec(pid)
            if pid in visited or spec is None or pid in visiting:
                return
            visiting.add(pid)
            for dep in spec.depends_on:
                if dep in wanted:
                    _visit(dep)
            visiting.remove(pid)
            visited.add(pid)
            ordered.append(pid)

        for pid in ids:
            _visit(pid)
        return list(reversed(ordered)) if reverse else ordered

    def register_external_spec(
        self,
        spec: PluginSpec,
        *,
        settings_schema: list[dict[str, Any]] | None = None,
        load_error: str = "",
    ) -> None:
        """Register or refresh an external community plugin discovered in plugins/."""
        pid = (spec.id or "").strip().lower()
        if not pid or pid in _SPEC_BY_ID:
            raise ValueError(f"Invalid or colliding external plugin_id: {spec.id}")
        with self._lock:
            self._external_specs[pid] = spec
            self._external_schemas[pid] = [dict(f) for f in (settings_schema or []) if isinstance(f, dict)]
            want_enabled = bool(self._raw_saved_enabled.get(pid, bool(spec.default_enabled)))
            if want_enabled and any(not self.is_enabled(dep) for dep in spec.depends_on):
                want_enabled = False
            self._enabled[pid] = want_enabled
            if load_error:
                self._errors[pid] = load_error
                self._running[pid] = False
            else:
                self._errors.pop(pid, None)
                self._running.setdefault(pid, False)

    def unregister_external_spec(self, plugin_id: str) -> None:
        pid = (plugin_id or "").strip().lower()
        with self._lock:
            self._external_specs.pop(pid, None)
            self._external_schemas.pop(pid, None)
            self._hooks.pop(pid, None)
            self._running.pop(pid, None)
            self._errors.pop(pid, None)
            self._enabled.pop(pid, None)

    def clear_external_specs(self) -> None:
        with self._lock:
            ext_ids = list(self._external_specs.keys())
        for pid in ext_ids:
            self.unregister_external_spec(pid)

    def get_external_schema(self, plugin_id: str) -> list[dict[str, Any]]:
        pid = (plugin_id or "").strip().lower()
        with self._lock:
            return [dict(item) for item in self._external_schemas.get(pid, [])]

    def get_enabled_external_prompt_hints(self) -> list[str]:
        with self._lock:
            specs = list(self._external_specs.values())
        hints: list[str] = []
        for spec in specs:
            if not self.is_enabled(spec.id) or self._errors.get(spec.id):
                continue
            hint = (spec.prompt_hint or "").strip()
            if hint:
                hints.append(f"{spec.id}: {hint}")
        return hints

    def get_enabled_external_skill_dirs(self) -> list[tuple[str, Path]]:
        with self._lock:
            specs = list(self._external_specs.values())
        out: list[tuple[str, Path]] = []
        for spec in specs:
            if not self.is_enabled(spec.id) or self._errors.get(spec.id) or not spec.plugin_dir:
                continue
            p_dir = Path(spec.plugin_dir)
            if (p_dir / "SKILL.md").is_file():
                out.append((spec.id, p_dir))
        return out

    def _default_enabled_map(self) -> dict[str, bool]:
        defaults = {spec.id: bool(spec.default_enabled) for spec in PLUGIN_CATALOG}
        if not self._is_test:
            try:
                defaults["clipboard_guard"] = bool(is_clipboard_guard_enabled())
            except Exception:
                pass
        return defaults

    def _load_state(self) -> None:
        with self._lock:
            state = self._default_enabled_map()
            raw_saved: dict[str, bool] = {}
            if self._state_path.exists():
                try:
                    raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                    saved = raw.get("enabled") if isinstance(raw, dict) else None
                    if isinstance(saved, dict):
                        for raw_k, raw_v in saved.items():
                            clean_k = str(raw_k or "").strip().lower()
                            if clean_k:
                                raw_saved[clean_k] = bool(raw_v)
                        for pid in state:
                            if pid in raw_saved:
                                state[pid] = bool(raw_saved[pid])
                except Exception as exc:
                    log_event("PLUGIN_ERR", f"Failed to read plugins_state.json: {exc}")
            # Enforce dependency invariants: if a dependency is disabled, dependents cannot stay enabled.
            changed_dep = True
            while changed_dep:
                changed_dep = False
                for spec in PLUGIN_CATALOG:
                    if state.get(spec.id) and any(not state.get(dep, True) for dep in spec.depends_on):
                        state[spec.id] = False
                        changed_dep = True
            self._raw_saved_enabled = raw_saved
            self._enabled = state

    def _save_state_locked(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        enabled_map = dict(self._raw_saved_enabled)
        for spec in [*PLUGIN_CATALOG, *self._external_specs.values()]:
            val = bool(self._enabled.get(spec.id, spec.default_enabled))
            enabled_map[spec.id] = val
            self._raw_saved_enabled[spec.id] = val
        payload = {
            "version": 1,
            "enabled": enabled_map,
        }
        atomic_write_json(self._state_path, payload)

    def _sync_external_config(self, plugin_id: str, enabled: bool) -> None:
        if self._is_test:
            return
        if plugin_id == "clipboard_guard":
            try:
                save_clipboard_guard_enabled(bool(enabled))
            except Exception as exc:
                log_event("WARN", f"plugin_sync_config[{plugin_id}]: {exc}")

    def is_enabled(self, plugin_id: str) -> bool:
        pid = (plugin_id or "").strip().lower()
        with self._lock:
            if pid not in _SPEC_BY_ID and pid not in self._external_specs:
                return True
            return bool(self._enabled.get(pid, True))

    def disabled_error(self, plugin_id: str, lang: str = "") -> dict[str, Any]:
        pid = (plugin_id or "").strip().lower()
        spec = self._get_spec(pid)
        use_lang = (lang or get_ui_language() or "ru").strip().lower()
        is_en = use_lang != "ru"
        if spec is not None:
            name = spec.name_en if is_en else spec.name_ru
        else:
            name = pid or "module"
        msg = (
            f"Module «{name}» is currently disabled. Enable it in Panel → Modules."
            if is_en
            else f"Модуль «{name}» сейчас выключен — включи его в панели → Модули."
        )
        return {"status": "disabled", "plugin_id": pid, "error": msg}

    def register_lifecycle(
        self,
        plugin_id: str,
        *,
        start: Callable[[], Any] | None = None,
        stop: Callable[[], Any] | None = None,
        is_running: Callable[[], bool] | None = None,
    ) -> None:
        pid = (plugin_id or "").strip().lower()
        if self._get_spec(pid) is None:
            raise ValueError(f"Unknown plugin_id: {plugin_id}")
        with self._lock:
            self._hooks[pid] = _LifecycleHooks(start=start, stop=stop, is_running=is_running)

    def _start_single(self, plugin_id: str) -> bool:
        with self._lock:
            hooks = self._hooks.get(plugin_id)
            self._errors.pop(plugin_id, None)
        if hooks is None or hooks.start is None:
            with self._lock:
                self._running[plugin_id] = True
            return True
        try:
            hooks.start()
        except Exception as exc:
            err_txt = str(exc).strip() or type(exc).__name__
            with self._lock:
                self._running[plugin_id] = False
                self._errors[plugin_id] = err_txt
            log_event("PLUGIN_ERR", f"start failed for {plugin_id}: {err_txt}")
            return False
        with self._lock:
            self._running[plugin_id] = True
            self._errors.pop(plugin_id, None)
        return True

    def _stop_single(self, plugin_id: str) -> None:
        with self._lock:
            hooks = self._hooks.get(plugin_id)
        if hooks is not None and hooks.stop is not None:
            try:
                hooks.stop()
            except Exception as exc:
                err_txt = str(exc).strip() or type(exc).__name__
                with self._lock:
                    self._errors[plugin_id] = err_txt
                log_event("PLUGIN_ERR", f"stop failed for {plugin_id}: {err_txt}")
        with self._lock:
            self._running[plugin_id] = False

    def start_enabled_plugins(self) -> dict[str, Any]:
        with self._lock:
            all_specs = [*PLUGIN_CATALOG, *self._external_specs.values()]
            to_start = [spec.id for spec in all_specs if self._enabled.get(spec.id, True)]
            self._started_once = True
        ordered = self._toposort_ids(to_start, reverse=False)
        started: list[str] = []
        failed: dict[str, str] = {}
        for pid in ordered:
            spec = self._get_spec(pid)
            if spec is None:
                continue
            # Preserve pre-existing manifest/load errors registered before start.
            existing_err = self._errors.get(pid)
            if existing_err:
                failed[pid] = existing_err
                continue
            if any(dep in failed for dep in spec.depends_on):
                dep_names = ", ".join(d for d in spec.depends_on if d in failed)
                err = f"Остановлен: ошибка зависимости ({dep_names})"
                with self._lock:
                    self._running[pid] = False
                    self._errors[pid] = err
                failed[pid] = err
                continue
            if self._start_single(pid):
                started.append(pid)
            else:
                with self._lock:
                    failed[pid] = self._errors.get(pid, "start error")
        return {"started": started, "failed": failed}

    def stop_all_plugins(self, timeout: float = 1.0) -> None:
        with self._lock:
            all_specs = [*PLUGIN_CATALOG, *self._external_specs.values()]
            pids = [
                spec.id
                for spec in all_specs
                if (spec.id in self._hooks and self._hooks[spec.id].stop is not None)
            ]
        ordered = self._toposort_ids(pids, reverse=True)
        threads: list[threading.Thread] = []
        for idx, pid in enumerate(ordered):
            th = threading.Thread(
                target=self._stop_single,
                args=(pid,),
                name=f"plugin-stop-{pid}-{idx}",
                daemon=True,
            )
            th.start()
            threads.append(th)
        deadline = time.monotonic() + max(0.05, float(timeout))
        for th in threads:
            rem = deadline - time.monotonic()
            if rem <= 0.01:
                break
            th.join(timeout=rem)

    def _collect_enable_closure(self, plugin_id: str) -> list[str]:
        need: list[str] = []

        def _walk(pid: str) -> None:
            spec = self._get_spec(pid)
            if spec is None:
                return
            for dep in spec.depends_on:
                _walk(dep)
            if pid not in need:
                need.append(pid)

        _walk(plugin_id)
        return [pid for pid in need if not self.is_enabled(pid)]

    def _collect_disable_closure(self, plugin_id: str) -> list[str]:
        victims: list[str] = []

        def _walk(pid: str) -> None:
            for dep_child in self._dependents_of(pid):
                if self.is_enabled(dep_child):
                    _walk(dep_child)
            if pid not in victims and self.is_enabled(pid):
                victims.append(pid)

        _walk(plugin_id)
        return victims

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        pid = (plugin_id or "").strip().lower()
        if self._get_spec(pid) is None:
            return {"ok": False, "error": f"Неизвестный модуль: {plugin_id}"}

        target = bool(enabled)
        changed: list[str] = []
        with self._lock:
            already_started = self._started_once or bool(self._hooks)
            if target:
                to_enable = self._collect_enable_closure(pid)
                for item in to_enable:
                    self._enabled[item] = True
                    self._errors.pop(item, None)
                    self._sync_external_config(item, True)
                    changed.append(item)
                self._save_state_locked()
            else:
                to_disable = self._collect_disable_closure(pid)
                for item in to_disable:
                    self._enabled[item] = False
                    self._errors.pop(item, None)
                    self._sync_external_config(item, False)
                    changed.append(item)
                self._save_state_locked()

        # Run start/stop hooks outside the lock to prevent deadlocks with bridge callbacks.
        if already_started and changed:
            if target:
                for item in self._toposort_ids(changed, reverse=False):
                    self._start_single(item)
            else:
                for item in self._toposort_ids(changed, reverse=True):
                    self._stop_single(item)

        if changed:
            emit(
                TOPIC_PLUGIN_STATE_CHANGED,
                {"plugin_id": pid, "enabled": target, "changed": list(changed)},
                source="plugin_manager",
            )
            log_event("PLUGIN", f"{'enabled' if target else 'disabled'} {', '.join(changed)}")

        return {
            "ok": True,
            "plugin_id": pid,
            "enabled": self.is_enabled(pid),
            "changed": changed,
            "plugins": self.list_plugins_status(),
            "profiles": self.list_profiles(),
            "active_profile": self.detect_active_profile(),
        }

    def apply_profile(self, profile_id: str) -> dict[str, Any]:
        prof_id = (profile_id or "").strip().lower()
        prof = _PROFILE_BY_ID.get(prof_id)
        if prof is None:
            return {"ok": False, "error": f"Неизвестный профиль модулей: {profile_id}"}

        target_set = set(prof["enabled_ids"])
        to_enable: list[str] = []
        to_disable: list[str] = []
        with self._lock:
            already_started = self._started_once or bool(self._hooks)
            for spec in PLUGIN_CATALOG:
                want = spec.id in target_set
                cur = bool(self._enabled.get(spec.id, True))
                if want == cur:
                    continue
                self._enabled[spec.id] = want
                self._errors.pop(spec.id, None)
                self._sync_external_config(spec.id, want)
                if want:
                    to_enable.append(spec.id)
                else:
                    to_disable.append(spec.id)
            self._save_state_locked()

        if already_started:
            for item in _toposort_plugin_ids(to_disable, reverse=True):
                self._stop_single(item)
            for item in _toposort_plugin_ids(to_enable, reverse=False):
                self._start_single(item)

        changed = to_disable + to_enable
        if changed:
            emit(
                TOPIC_PLUGIN_STATE_CHANGED,
                {"profile": prof_id, "changed": changed},
                source="plugin_manager",
            )
            log_event("PLUGIN_PROFILE", f"applied {prof_id}", changed_count=len(changed))

        return {
            "ok": True,
            "profile": prof_id,
            "changed": changed,
            "plugins": self.list_plugins_status(),
            "profiles": self.list_profiles(),
            "active_profile": self.detect_active_profile(),
        }

    def detect_active_profile(self) -> str:
        with self._lock:
            cur_enabled = {spec.id for spec in PLUGIN_CATALOG if self._enabled.get(spec.id, True)}
        for prof in PLUGIN_PROFILES:
            if cur_enabled == set(prof["enabled_ids"]):
                return str(prof["id"])
        return "custom"

    def list_profiles(self) -> list[dict[str, Any]]:
        active = self.detect_active_profile()
        return [
            {
                "id": p["id"],
                "name_ru": p["name_ru"],
                "name_en": p["name_en"],
                "desc_ru": p["desc_ru"],
                "desc_en": p["desc_en"],
                "count": len(p["enabled_ids"]),
                "active": p["id"] == active,
            }
            for p in PLUGIN_PROFILES
        ]

    def list_plugins_status(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            all_specs = [*PLUGIN_CATALOG, *self._external_specs.values()]
            for spec in all_specs:
                enabled = bool(self._enabled.get(spec.id, True))
                err = str(self._errors.get(spec.id) or "").strip()
                hooks = self._hooks.get(spec.id)
                running = bool(self._running.get(spec.id, enabled and not spec.has_background_service))
                if hooks is not None and hooks.is_running is not None and enabled and not err:
                    try:
                        running = bool(hooks.is_running())
                    except Exception as exc:
                        log_event("WARN", f"plugin_is_running[{spec.id}]: {exc}")
                if not enabled:
                    status = "disabled"
                    running = False
                elif err:
                    status = "error"
                    running = False
                else:
                    status = "active"
                schema = self._external_schemas.get(spec.id, [])
                dependents = [other.id for other in all_specs if spec.id in other.depends_on]
                out.append(
                    {
                        "id": spec.id,
                        "name_ru": spec.name_ru,
                        "name_en": spec.name_en,
                        "desc_ru": spec.desc_ru,
                        "desc_en": spec.desc_en,
                        "category": spec.category,
                        "depends_on": list(spec.depends_on),
                        "dependents": dependents,
                        "has_background_service": spec.has_background_service,
                        "settings_tab": spec.settings_tab,
                        "settings_subtab": spec.settings_subtab,
                        "enabled": enabled,
                        "running": running,
                        "status": status,
                        "error": err,
                        "is_external": spec.is_external,
                        "version": spec.version,
                        "author": spec.author,
                        "has_settings": bool(schema),
                        "settings_schema": [dict(f) for f in schema],
                    }
                )
            return out

    def list_disabled_specs(self) -> list[PluginSpec]:
        with self._lock:
            all_specs = [*PLUGIN_CATALOG, *self._external_specs.values()]
            return [spec for spec in all_specs if not self._enabled.get(spec.id, True)]


_MANAGER_LOCK = threading.Lock()
_MANAGER_INSTANCE: PluginManager | None = None


def get_plugin_manager() -> PluginManager:
    global _MANAGER_INSTANCE
    with _MANAGER_LOCK:
        if _MANAGER_INSTANCE is None:
            _MANAGER_INSTANCE = PluginManager()
        return _MANAGER_INSTANCE


def reset_plugin_manager_for_tests(state_path: Path | None = None) -> PluginManager:
    """Reset the singleton PluginManager (intended exclusively for isolated unit tests)."""
    ext_mod = sys.modules.get("friday.core.external_plugins")
    if ext_mod is not None and hasattr(ext_mod, "clear_external_plugins_for_tests"):
        try:
            ext_mod.clear_external_plugins_for_tests()
        except Exception:
            pass
    global _MANAGER_INSTANCE
    with _MANAGER_LOCK:
        _MANAGER_INSTANCE = PluginManager(
            state_path=state_path,
            is_test=(state_path is not None),
        )
        return _MANAGER_INSTANCE


def is_plugin_enabled(plugin_id: str) -> bool:
    return get_plugin_manager().is_enabled(plugin_id)


def disabled_plugin_error(plugin_id: str, lang: str = "") -> dict[str, Any]:
    return get_plugin_manager().disabled_error(plugin_id, lang=lang)


def set_plugin_enabled(plugin_id: str, enabled: bool) -> dict[str, Any]:
    return get_plugin_manager().set_plugin_enabled(plugin_id, enabled)


def apply_plugin_profile(profile_id: str) -> dict[str, Any]:
    return get_plugin_manager().apply_profile(profile_id)


def list_plugins_status() -> list[dict[str, Any]]:
    return get_plugin_manager().list_plugins_status()


def list_plugin_profiles() -> list[dict[str, Any]]:
    return get_plugin_manager().list_profiles()


def detect_active_profile() -> str:
    return get_plugin_manager().detect_active_profile()


def list_plugin_categories() -> list[dict[str, str]]:
    return [dict(c) for c in PLUGIN_CATEGORIES]
