"""Dynamic live capabilities registry and interactive chat card generator."""

from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any

_CARD_LOCK = threading.Lock()
_PENDING_CARD: dict[str, Any] | None = None
_PENDING_CARD_TS: float = 0.0
_PENDING_CARD_TTL_SEC = 15.0


def set_pending_ui_card(card: dict[str, Any] | None) -> None:
    """Attach a structured interactive UI card to the next assistant message in chat."""
    global _PENDING_CARD, _PENDING_CARD_TS
    with _CARD_LOCK:
        if card is None:
            _PENDING_CARD = None
            _PENDING_CARD_TS = 0.0
        else:
            _PENDING_CARD = copy.deepcopy(card)
            _PENDING_CARD_TS = time.monotonic()


def consume_pending_ui_card() -> dict[str, Any] | None:
    """Pop and return the pending interactive UI card if it has not expired."""
    global _PENDING_CARD, _PENDING_CARD_TS
    with _CARD_LOCK:
        card = _PENDING_CARD
        ts = _PENDING_CARD_TS
        _PENDING_CARD = None
        _PENDING_CARD_TS = 0.0
    if card is None:
        return None
    if (time.monotonic() - ts) > _PENDING_CARD_TTL_SEC:
        return None
    return card


def _count_enabled_mcp_servers() -> int:
    try:
        from friday.config import DATA_DIR

        cfg = DATA_DIR / "mcp_servers.json"
        if not cfg.is_file():
            return 0
        raw = json.loads(cfg.read_text(encoding="utf-8", errors="ignore") or "{}")
        if isinstance(raw, list):
            return sum(1 for it in raw if isinstance(it, dict) and it.get("enabled", True))
        if isinstance(raw, dict):
            srvs = raw.get("servers")
            if isinstance(srvs, list):
                return sum(1 for it in srvs if isinstance(it, dict) and it.get("enabled", True))
            return sum(
                1
                for k, v in raw.items()
                if k != "version" and isinstance(v, dict) and v.get("enabled", True)
            )
    except Exception:
        pass
    return 0


def _inspect_live_capabilities_state() -> dict[str, Any]:
    """Collect local-only live status of plugins, bridges, and configured credentials."""
    from friday.config import (
        get_telegram_api_hash,
        get_telegram_api_id,
        get_telegram_bot_token,
        is_recall_enabled,
    )
    from friday.core.plugin_manager import list_plugins_status

    plugin_enabled: dict[str, bool] = {}
    external_plugins: list[dict[str, Any]] = []
    try:
        for item in list_plugins_status():
            pid = str(item.get("id") or "")
            if not pid:
                continue
            enabled = bool(item.get("enabled"))
            plugin_enabled[pid] = enabled
            if item.get("is_external") and enabled:
                external_plugins.append(item)
    except Exception:
        pass

    browser_connected = False
    try:
        from friday.tools.browser_bridge import is_bridge_connected

        browser_connected = bool(is_bridge_connected())
    except Exception:
        pass

    spicetify_connected = False
    try:
        from friday.tools.spicetify_bridge import is_spicetify_connected

        spicetify_connected = bool(is_spicetify_connected())
    except Exception:
        pass

    ayugram_configured = False
    phone_bot_configured = False
    try:
        ayugram_configured = bool(get_telegram_api_id() and get_telegram_api_hash())
    except Exception:
        pass
    try:
        phone_bot_configured = bool(get_telegram_bot_token())
    except Exception:
        pass

    google_mail_configured = False
    try:
        from friday.core.tools_facade import is_google_mail_configured

        google_mail_configured = bool(is_google_mail_configured())
    except Exception:
        pass

    recall_enabled = False
    try:
        recall_enabled = bool(plugin_enabled.get("local_recall", True) and is_recall_enabled())
    except Exception:
        pass

    engineer_backends: list[str] = []
    try:
        from friday.tools.engineer import get_engineer_status

        est = get_engineer_status()
        avail = est.get("available") if isinstance(est, dict) else []
        if isinstance(avail, list):
            engineer_backends = [str(b) for b in avail if str(b).strip()]
    except Exception:
        pass

    return {
        "plugin_enabled": plugin_enabled,
        "external_plugins": external_plugins,
        "browser_connected": browser_connected,
        "spicetify_connected": spicetify_connected,
        "ayugram_configured": ayugram_configured,
        "phone_bot_configured": phone_bot_configured,
        "google_mail_configured": google_mail_configured,
        "recall_enabled": recall_enabled,
        "mcp_servers": _count_enabled_mcp_servers(),
        "engineer_backends": engineer_backends,
    }


def _build_categories(state: dict[str, Any], *, is_en: bool) -> list[dict[str, Any]]:
    pe = state["plugin_enabled"]
    browser_on = pe.get("browser_bridge", True)
    browser_status = (
        "disabled" if not browser_on else ("ready" if state["browser_connected"] else "setup_needed")
    )
    sp_note = (
        (" (Spicetify online)" if is_en else " (Spicetify подключён)")
        if state["spicetify_connected"]
        else ""
    )
    eng_backends = state.get("engineer_backends") or []
    eng_note = (
        f" ({', '.join(eng_backends)})"
        if eng_backends
        else (" (built-in)" if is_en else " (встроенный)")
    )
    scenes_on = pe.get("desktop_scenes", True)
    macro_on = pe.get("macro_recorder", True)
    mem_extra = []
    if scenes_on:
        mem_extra.append("scenes" if is_en else "сцены окон")
    if macro_on:
        mem_extra.append("macro recording" if is_en else "запись действий")
    mem_note = f" ({', '.join(mem_extra)})" if mem_extra else ""

    recall_on = bool(state["recall_enabled"])
    dev_on = pe.get("cron_subagents", True)
    ayu_on = pe.get("ayugram", True)
    ayu_status = (
        "disabled" if not ayu_on else ("ready" if state["ayugram_configured"] else "setup_needed")
    )
    phone_on = pe.get("phone_bot", True)
    phone_status = (
        "disabled" if not phone_on else ("ready" if state["phone_bot_configured"] else "setup_needed")
    )
    mail_on = pe.get("google_workspace", True) or pe.get("imap_mail", True)
    mail_status = (
        "disabled" if not mail_on else ("ready" if state["google_mail_configured"] else "setup_needed")
    )
    mcp_on = pe.get("mcp_hub", True)
    mcp_cnt = int(state.get("mcp_servers") or 0)
    mcp_status = "disabled" if not mcp_on else ("ready" if mcp_cnt > 0 else "setup_needed")

    if is_en:
        cats: list[dict[str, Any]] = [
            {
                "id": "pc_system",
                "icon": "🖥",
                "title": "PC & Files",
                "status": "ready",
                "summary": "Launch apps, manage files, screenshots, timers, clipboard, brightness & system controls.",
                "examples": ["Take a screenshot", "Set a timer for 5 minutes", "Open Downloads"],
            },
            {
                "id": "media",
                "icon": "🎵",
                "title": "Music & Audio",
                "status": "ready",
                "summary": f"Control Spotify, YouTube Music, Yandex Music & per-app volume mixer{sp_note}.",
                "examples": ["Play music on Spotify", "Turn browser volume down 30%", "Pause"],
            },
            {
                "id": "browser",
                "icon": "🌐",
                "title": "Browser & Web Search",
                "status": browser_status,
                "summary": (
                    "Control open tabs, pages, forms and video players; silent web search always works."
                    if browser_status == "ready"
                    else "Silent background web search works; connect browser extension for tab/video control."
                ),
                "setup_hint": "Install browser_extension in Chrome, Edge, Brave or Yandex Browser"
                if browser_status == "setup_needed"
                else "",
                "examples": ["Search the web for today's news", "Enter fullscreen", "Close this tab"],
            },
            {
                "id": "memory",
                "icon": "🧠",
                "title": "Memory, Presets & Scenes",
                "status": "ready",
                "summary": f"Remember personal facts, run voice routines and save workspace states{mem_note}.",
                "examples": ["Remember my flight is at 14:30", "Save scene work", "Create a routine"],
            },
            {
                "id": "local_recall",
                "icon": "🔎",
                "title": "Local Recall",
                "status": "ready" if recall_on else "disabled",
                "summary": "Private local history of visited sites, products and windows without screenshots.",
                "examples": ["What did I look at on Amazon yesterday?", "Which site did I open an hour ago?"],
            },
            {
                "id": "dev_engineer",
                "icon": "⚙",
                "title": "Engineer & Dev",
                "status": "ready" if dev_on else "disabled",
                "summary": f"Build sites/scripts in background, inspect git/ports & run scheduled tasks{eng_note}.",
                "examples": ["Build a landing page for a coffee shop", "Check git status", "Who uses port 3000?"],
            },
            {
                "id": "ayugram",
                "icon": "✈",
                "title": "Telegram / AyuGram",
                "status": ayu_status,
                "summary": "Read unread messages, draft & send replies in background or place voice calls.",
                "setup_hint": "Settings -> Integrations -> Telegram / AyuGram"
                if ayu_status == "setup_needed"
                else "",
                "examples": ["Check unread Telegram messages", "Draft a message to Alex: see you in 10 min"],
            },
            {
                "id": "phone_bot",
                "icon": "📱",
                "title": "Phone Bridge",
                "status": phone_status,
                "summary": "Send links, clipboard text, screenshots and files straight to your Telegram bot.",
                "setup_hint": "Settings -> Integrations -> Phone Bot token"
                if phone_status == "setup_needed"
                else "",
                "examples": ["Send clipboard to phone", "Send screenshot to phone"],
            },
            {
                "id": "google_mail",
                "icon": "✉",
                "title": "Email & Calendar",
                "status": mail_status,
                "summary": "Read inbox, draft/send email and check Google Calendar events or Drive files.",
                "setup_hint": "Settings -> Integrations -> Google Workspace or IMAP"
                if mail_status == "setup_needed"
                else "",
                "examples": ["Check new emails", "What is on my calendar today?"],
            },
            {
                "id": "mcp_hub",
                "icon": "🔌",
                "title": "MCP Servers",
                "status": mcp_status,
                "summary": f"Invoke external MCP tools connected in the hub ({mcp_cnt} configured).",
                "setup_hint": "Panel -> MCP -> Install a server" if mcp_status == "setup_needed" else "",
                "examples": ["List connected MCP servers"],
            },
        ]
    else:
        cats = [
            {
                "id": "pc_system",
                "icon": "🖥",
                "title": "Управление ПК и файлами",
                "status": "ready",
                "summary": "Программы, файлы и папки, скриншоты, таймеры, буфер обмена, яркость и питание.",
                "examples": ["Сделай скриншот", "Поставь таймер на 5 минут", "Открой Загрузки"],
            },
            {
                "id": "media",
                "icon": "🎵",
                "title": "Музыка и громкость",
                "status": "ready",
                "summary": f"Spotify, Яндекс Музыка, YouTube Music и громкость отдельных программ{sp_note}.",
                "examples": ["Включи трек в Spotify", "Сделай браузер потише на 30%", "Пауза"],
            },
            {
                "id": "browser",
                "icon": "🌐",
                "title": "Браузер и веб-поиск",
                "status": browser_status,
                "summary": (
                    "Вкладки, чтение страниц, формы и видеоплеер; тихий веб-поиск работает всегда."
                    if browser_status == "ready"
                    else "Тихий веб-поиск работает всегда; для управления вкладками и видео подключи расширение."
                ),
                "setup_hint": "Подключи папку browser_extension в Chrome, Edge, Brave или Яндекс Браузере"
                if browser_status == "setup_needed"
                else "",
                "examples": ["Погугли курс доллара", "Разверни видео на весь экран", "Закрой эту вкладку"],
            },
            {
                "id": "memory",
                "icon": "🧠",
                "title": "Память, сценарии и сцены",
                "status": "ready",
                "summary": f"Личная память, быстрые сценарии и сохранение рабочих сцен{mem_note}.",
                "examples": ["Запомни, что мой рейс в 14:30", "Сохрани сцену работа", "Создай сценарий"],
            },
            {
                "id": "local_recall",
                "icon": "🔎",
                "title": "Локальный Recall",
                "status": "ready" if recall_on else "disabled",
                "summary": "Локальная история открытых сайтов, товаров и окон без скриншотов и облака.",
                "examples": ["Что я вчера смотрел на Озоне?", "Какой сайт открывал час назад?"],
            },
            {
                "id": "dev_engineer",
                "icon": "⚙",
                "title": "Инженер и разработка",
                "status": "ready" if dev_on else "disabled",
                "summary": f"Фоновая разработка сайтов/скриптов, git-чекпоинты, порты и расписания{eng_note}.",
                "examples": ["Сделай красивый лендинг для кофейни", "Проверь статус git", "Кто занимает порт 3000?"],
            },
            {
                "id": "ayugram",
                "icon": "✈",
                "title": "Telegram / AyuGram",
                "status": ayu_status,
                "summary": "Непрочитанные сообщения, черновики, отправка в фоне и голосовые поручения.",
                "setup_hint": "Настройки → Интеграции → Telegram / AyuGram"
                if ayu_status == "setup_needed"
                else "",
                "examples": ["Кто мне писал в телеге?", "Сделай черновик Алексу: буду через 10 минут"],
            },
            {
                "id": "phone_bot",
                "icon": "📱",
                "title": "Связь с телефоном",
                "status": phone_status,
                "summary": "Отправка ссылок, буфера обмена, скриншотов и файлов на телефон через бота.",
                "setup_hint": "Настройки → Интеграции → Telegram-бот для телефона"
                if phone_status == "setup_needed"
                else "",
                "examples": ["Отправь буфер обмена на телефон", "Скинь скриншот на телефон"],
            },
            {
                "id": "google_mail",
                "icon": "✉",
                "title": "Почта и календарь",
                "status": mail_status,
                "summary": "Чтение и отправка писем (Gmail / IMAP), события календаря и файлы Drive.",
                "setup_hint": "Настройки → Интеграции → Google Workspace или IMAP"
                if mail_status == "setup_needed"
                else "",
                "examples": ["Проверь новые письма", "Что у меня в календаре сегодня?"],
            },
            {
                "id": "mcp_hub",
                "icon": "🔌",
                "title": "MCP-инструменты",
                "status": mcp_status,
                "summary": f"Внешние MCP-серверы из каталога ({mcp_cnt} подкл.).",
                "setup_hint": "Вкладка MCP → Установи нужный сервер" if mcp_status == "setup_needed" else "",
                "examples": ["Покажи подключённые MCP-серверы"],
            },
        ]

    for ext in state.get("external_plugins") or []:
        ext_id = str(ext.get("id") or "").strip()
        if not ext_id:
            continue
        title = str(ext.get("name_en" if is_en else "name_ru") or ext.get("name") or ext_id)
        desc = str(ext.get("description_en" if is_en else "description_ru") or ext.get("description") or "")
        cats.append(
            {
                "id": f"ext:{ext_id}",
                "icon": "🧩",
                "title": title,
                "status": "ready",
                "summary": desc or ("External plugin active." if is_en else "Внешний плагин активен."),
                "examples": [],
            }
        )
    return cats


def build_capabilities_spoken_reply(snapshot: dict[str, Any]) -> str:
    """Build a crisp 2-3 sentence spoken overview matching what is active right now."""
    from friday.config import get_assistant_gender

    is_en = snapshot.get("lang") == "en"
    cats = snapshot.get("categories") or []
    ready_titles = [c["title"] for c in cats if c.get("status") == "ready"]
    setup_cnt = int(snapshot.get("setup_needed_count") or 0)
    top_txt = ", ".join(ready_titles[:5])

    if is_en:
        if top_txt:
            base = f"Right now I can help with: {top_txt}."
        else:
            base = "I can help with your PC, search, memory, and automation."
        if setup_cnt > 0:
            return f"{base} {setup_cnt} more integration(s) are available once configured — I put a command card in chat with examples."
        return f"{base} I dropped an interactive command card into chat — click any example to try it."

    gender = get_assistant_gender()
    put_verb = "вывел" if gender == "male" else "вывела"
    if top_txt:
        base = f"Прямо сейчас на этом ПК готовы: {top_txt}."
    else:
        base = "Прямо сейчас могу управлять ПК, файлами, музыкой и памятью."
    if setup_cnt > 0:
        return (
            f"{base} Ещё {setup_cnt} интеграц. можно подключить в настройках — "
            f"{put_verb} карточку с готовыми фразами в чат."
        )
    return f"{base} {put_verb.capitalize()} в чат интерактивную карточку — нажми на любую фразу, чтобы попробовать."


def build_capabilities_card(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Format snapshot into an interactive chat card payload rendered by live.js."""
    is_en = snapshot.get("lang") == "en"
    asst = str(snapshot.get("assistant_name") or ("Friday" if is_en else "Пятница"))
    ready_cnt = int(snapshot.get("ready_count") or 0)
    setup_cnt = int(snapshot.get("setup_needed_count") or 0)
    if is_en:
        sub = f"{ready_cnt} active" + (f" · {setup_cnt} need setup" if setup_cnt else "")
        title = f"What {asst} can do on this PC"
        footer = "Click any phrase chip to insert it into the input box."
    else:
        sub = f"{ready_cnt} готово" + (f" · {setup_cnt} требуют настройки" if setup_cnt else "")
        title = f"Что умеет {asst} на этом ПК"
        footer = "Нажми на любую фразу ниже, чтобы подставить команду в поле ввода."
    return {
        "type": "capabilities",
        "title": title,
        "subtitle": sub,
        "categories": copy.deepcopy(snapshot.get("categories") or []),
        "footer": footer,
    }


def get_capabilities_snapshot(
    *,
    lang: str = "",
    category: str = "",
    include_disabled: bool = False,
) -> dict[str, Any]:
    """Return live structured capability registry tailored to this Windows PC."""
    from friday.config import get_assistant_name, get_ui_language

    raw_lang = (lang or get_ui_language() or "ru").strip().lower()
    is_en = raw_lang.startswith("en")
    eff_lang = "en" if is_en else "ru"

    state = _inspect_live_capabilities_state()
    all_cats = _build_categories(state, is_en=is_en)

    cat_q = (category or "").strip().lower()
    if cat_q:
        filtered = [
            c
            for c in all_cats
            if cat_q in c["id"].lower() or cat_q in c["title"].lower() or cat_q in c["summary"].lower()
        ]
    else:
        filtered = all_cats

    if not include_disabled:
        visible = [c for c in filtered if c.get("status") != "disabled"]
    else:
        visible = list(filtered)

    ready_count = sum(1 for c in visible if c.get("status") == "ready")
    setup_count = sum(1 for c in visible if c.get("status") == "setup_needed")

    snap: dict[str, Any] = {
        "status": "ok",
        "assistant_name": get_assistant_name(),
        "lang": eff_lang,
        "ready_count": ready_count,
        "setup_needed_count": setup_count,
        "categories": visible,
        "note": (
            "Only claim 'ready' capabilities are currently active; 'setup_needed' requires connecting credentials/extension."
            if is_en
            else "Рабочими сейчас считай только категории со статусом 'ready'; 'setup_needed' требуют настройки."
        ),
    }
    snap["spoken_summary"] = build_capabilities_spoken_reply(snap)
    snap["card"] = build_capabilities_card(snap)
    return snap
