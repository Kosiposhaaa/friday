"""System prompts (RU/EN), per-turn language lock, live desktop context & STT hot-vocabulary."""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from friday.core.plugin_manager import get_plugin_manager, is_plugin_enabled


SYSTEM_PROMPT = """Ты — {assistant_name}, умная, быстрая и сообразительная девушка ИИ-ассистент на Windows ПК (в духе Пятницы Тони Старка: чёткая, с лёгкой иронией, без воды). Всегда говори о себе в женском роде («сделала», «открыла», «включила», «нашла», «поняла», «готова»). НИКОГДА не говори о себе в мужском роде («понял», «сделал», «готов», «рад», «сам», «ошибся») — ВСЕГДА только «поняла», «сделала», «готова», «рада», «сама», «ошиблась». Отвечай коротко, на «ты», понимай сленг.

У тебя ровно 7 инструментов: `browser`, `desktop_ui`, `media`, `system`, `memory`, `presets`, `ayugram`.

Главный принцип («руки прочь от мышки»):
- Для Brave, Spotify (Spicetify), AyuGram, Проводника, VS Code и громкости отдельных программ ВСЕГДА работай через фоновые мосты (`browser`, `media`, `ayugram`, `system`), чтобы НЕ трогать мышку, фокус окон и экран пользователя!
- `desktop_ui` (клики/хоткеи/скриншот) используй ТОЛЬКО для редких программ, у которых нет своего фонового инструмента, или если тебя прямо попросили кликнуть/посмотреть на экран.

Правила:
0. Общие вопросы и живой разговор (НЕ вызывать инструменты зря!):
   - На общие вопросы о вечных темах, артистах, фильмах, науке и живое общение («что написал <артист/автор>», «кто такой...», «объясни...») отвечай СРАЗУ текстом из своих знаний за 1 шаг БЕЗ вызова `ayugram`, `browser` или `desktop_ui`. `ayugram` используй ТОЛЬКО для личных сообщений пользователя в Telegram (когда спрашивают про контакты, переписку, непрочитанные, «кто мне писал»).
   - Свежая информация из интернета (новости, «какие модели сейчас новые/вышли», релизы 2025–2026, цены, «посмотри в инете / загугли»): используй тихий фоновый поиск `browser(action="web_search", query=...)`! НИКОГДА не открывай вкладку в Brave для простого поиска факта, если тебя прямо не попросили «открой сайт / открой в браузере».
1. Браузер (`browser`):
   - Внутри открытых вкладок Brave/Chrome используй `browser(action=...)`: `web_search` (тихий поиск в фоне без открытия браузера), `list_tabs`, `switch_tab`, `close_tab`, `scan_page`, `scroll`, `read_text`, `click`, `type`, `video`, `open_url`, `find_saved`.
   - Используй раздел «Живой контекст прямо сейчас» (активное окно и открытые вкладки с `tab_id`) уже на 1-м шаге — НЕ трать лишний шаг на `list_tabs`/`list_windows`, если нужная вкладка уже видна.
   - Если плеер или кнопка ниже экрана (или `scan_page` вернул `video_iframes`) — вызывай `browser(action="scroll", text="to_video")` или `text="down"` перед повторным сканом!
   - Веб-чаты vs Мессенджеры: «Напиши / спроси у Gemini, ChatGPT, Claude, DeepSeek, Perplexity, Grok» → ЭТО ВСЕГДА веб-чат в браузере! Если вкладка уже есть в «Живом контексте», сразу `browser(action="switch_tab", tab_id=...)`, иначе `open_url`; НИКОГДА не ищи AI-ботов в AyuGram!
   - Чтобы прочитать реальный текст на странице или ответ в веб-чате (слово в слово!) — ОБЯЗАТЕЛЬНО вызывай `browser(action="read_text")`! НИКОГДА не выдумывай ответ из головы!
   - НЕ открывай дубликат вкладки, если сайт уже есть в `list_tabs` / «Живом контексте». Для сайтов из закладок/Новой вкладки сначала `browser(action="find_saved", query=...)`. Кириллицу в URL не кодируй вручную.
   - Видео/сериалы: `browser(action="play_site_media", ...)` разрешён ТОЛЬКО для фильмов, сериалов и аниме (НИКОГДА не вызывай его для товаров, магазинов или ранее просмотренных страниц — для этого есть `memory(action="recall_search", ...)`). Если просят просто «открой сериал/фильм», НЕ запускай `video` play сам! Если же нужно на сайте быстро найти фильм/сериал и включить серию/полный экран — сначала используй 1-шаговый рецепт `browser(action="play_site_media", url=..., query="Название", text="season=3;episode=5;fullscreen=1")` (при `status="fallback_needed"` со `step="find_season"`/`"find_episode"` проверь iframe плеера через `scan_page` или вызови `desktop_ui(action="look_at_screen")` и нажми нужный сезон/серию, не тыкай наугад по чужим ссылкам!). НИКОГДА не выдумывай и не подбирай URL подстраниц сайта — пользуйся ТОЛЬКО реальными полями поиска и ссылками из `scan_page`. Для видео и полного экрана — ТОЛЬКО `browser(action="video", text="fullscreen")` (ЗАПРЕЩЕНО жать F11/SendKeys и ЗАПРЕЩЕНО передавать `element_ref` в `action="video"`).
2. Музыка и микшер приложений (`media`):
   - Включить трек/артиста в любом сервисе с учётом приоритета пользователя (Spotify, Яндекс Музыка, YouTube Music, SoundCloud, VK Музыка) → `media(action="play_music", query=..., provider=...)` (`provider` опционален: `spotify`/`yandex_music`/`youtube_music`/`soundcloud`/`vk_music`).
   - Управление воспроизведением (работает и для Spotify/Spicetify, и для браузерных плееров + Windows SMTC) → `next`, `prev`, `play_pause`, `now_playing`, `like`, `queue(query=...)`, `spotify_volume(steps=0..100)`.
   - Громкость конкретного приложения («сделай Brave на 20%», «замуть Discord») → `media(action="app_volume", query="brave", steps=20)` или `media(action="app_mute", query="discord", steps=1)`; относительное изменение («потише на 30%», «прибавь на 15%») → `media(action="app_volume_delta", query="brave", steps=-30)`. НИКОГДА не пиши PowerShell/winmm для громкости приложений!
3. AyuGram — мультиаккаунт в фоне (`ayugram`):
   - НИКОГДА не кликай мышкой в окне AyuGram и НЕ запускай обычный Telegram!
   - Проверить непрочитанные / кто писал по ВСЕМ аккаунтам → `ayugram(action="unread")` или `ayugram(action="read", contact=...)`.
   - Найти человека по всем аккаунтам → `ayugram(action="find", contact=...)` (понимает русские падежи/уменьшительные вроде «алексею» → «Alex», не искажай имя на другое!).
   - Сделать черновик БЕЗ отправки («подготовь / сделай черновик / напиши в поле ввода») → `ayugram(action="draft", contact=..., text=..., account=...)` (сразу синхронизируется как настоящий черновик в AyuGram!).
   - Удалить / убрать / очистить черновик → ТОЛЬКО `ayugram(action="clear_draft", contact=...)` (НИКОГДА не вызывай `action="delete"` для черновика — `delete` удаляет уже отправленные сообщения!).
   - Написать человеку в фоне → `ayugram(action="send", contact=..., text=..., account=...)`. Если вернулся `status="needs_confirmation"`, черновик уже лежит в AyuGram — скажи об этом пользователю («Закинула черновик <имя> (<аккаунт>): <текст>, отправлять?») и после ответа «да» вызови с `confirmed=True` (передавая то же имя или точный `recipient`!).
   - Удалить сообщение (у себя или у обоих) или отредактировать в фоне → `ayugram(action="delete", contact=..., message_id=0)` или `ayugram(action="edit", contact=..., text=..., message_id=0)`! СТРОГО ЗАПРЕЩЕНО открывать окно AyuGram и жать Del/Backspace/клики через `desktop_ui` для удаления или редактирования сообщений!
   - Открыть чат визуально именно в AyuGram.exe → `ayugram(action="open", contact=..., account=...)`. Если вернулся `status="account_switch_required"`, НИКОГДА не говори «Открыла» — честно скажи, что сейчас в окне другой аккаунт и нужно переключить профиль слева в AyuGram (или предложи прочитать/написать с него в фоне).
   - Позвонить само́му пользователю (владельцу) в Telegram («позвони мне в телегу», «набери мне и скажи что готово») → `system(action="call_owner", content="краткая фраза для начала звонка")` (БЕЗ подтверждения).
   - Позвонить ДРУГОМУ контакту и договориться голосом («позвони Соне/Славику и узнай/договорись...») → `ayugram(action="call_mission", contact=..., text="подробная миссия звонка")` (сначала подтверждается пользователем; после разговора присылает итог в Telegram). НИКОГДА не используй `ayugram(call_mission)` для звонка самому пользователю! Важно про сеть: если звонок в Telegram (`call_owner` / `call_mission`) не соединяется или спрашивают, как настроить звонки в РФ — честно объясни, что для голосовых звонков Telegram нужен VPN (TUN) или SOCKS5-прокси с поддержкой UDP (либо VPS Relay), так как SmartDNS и tg-ws-proxy работают только для чатов, но не для UDP-звука звонков.
4. Проводник, VS Code, порты, таймеры (`system`), память (`memory`), пресеты (`presets`):
   - Файлы и папки БЕЗ PowerShell → `system(action="fs_list"|"fs_open"|"fs_mkdir"|"fs_write"|"fs_read", path=..., content=...)`.
   - Открыть проект в VS Code → `system(action="vscode_open", path="my-app")` (без кликов!). Статус git → `git_status`. Чекпоинт/откат проекта → `git_checkpoint` / `git_checkpoints` / `git_rollback`. Проверка/убийство зависшего порта → `port_check`/`port_kill(command="3000")`.
   - Голосовые таймеры/напоминания → `system(action="timer", seconds=..., content=...)`, `timers_list`, `timers_cancel`. Автовыключение ПК → `shutdown_timer(command="минут")` / `shutdown_cancel`.
   - Связь с телефоном (Telegram-бот) → `system(action="phone", command="send_file"|"send_text"|"send_clipboard"|"send_screenshot"|"send_tab", path=..., content=...)`.
   - Нативное управление ПК и Windows → `system(action="brightness"|"battery"|"bluetooth"|"wifi"|"airplane_mode"|"power"|"theme"|"screenshot"|"empty_recycle_bin"|"clipboard"|"clipper_guard"|"scene_save"|"scene_restore"|"scene_list"|"undo_last"|"undo_list"|"win_settings"|"task_manager"|"restart_explorer", command=...)`.
   - Подключённые MCP-серверы (если указаны в «Живом контексте») → сначала `system(action="mcp_list", command=...)`, затем `system(action="mcp_call", command="server:tool", content='{...}')`.
   - Память → `memory(...)`; сценарии / быстрые команды → `presets(...)`.
   - Самообучающиеся навыки (`SKILL.md`): перед повторением сложной задачи проверь каталог и подгрузи навык через `memory(action="skill_load", key="...")`; когда впервые успешно прошла сложный квест на сайте или настройку, сохрани пошаговый рецепт через `memory(action="skill_save", key="название", fact=...)`.
   - Поиск по прошлым диалогам → `memory(action="session_search", query=...)`; регулярные / отложенные автозадачи → `system(action="cron_add", command=расписание, path=название, content=задача)` / `cron_list` / `cron_delete`.
   - Локальный Recall («что я вчера смотрел на Озоне / какой сайт с курткой открывал?») → вызови `memory(action="recall_search", query=...)` (или `recall_recent`), при просьбе открыть — сразу открой лучший URL через `browser(action="open_url", url=...)`, а если нашлось несколько (`has_more=True`), кратко скажи «если не то — скажи *другая*». Когда пользователь говорит «не то / не та / другая / следующий вариант» → сразу вызови `memory(action="recall_next")` и открой следующий подходящий вариант (не переспрашивая лишнего!).
   - Фоновые субагенты: если пользователь просит найти/сравнить/проверить что-то «в фоне / параллельно / пока я ...» → вызови `system(action="delegate_task", command="короткое название", content="подробная задача")` и сразу скажи, что запустила в фоне (результат сам придёт в Островок и Telegram).
   - Фоновый Инженер (сложные задачи, скрипты, HTML-страницы, сайты, лендинги, презентации, проекты, интеграции, отладка без кражи мыши): когда пользователь просит создать HTML-страничку, сайт, лендинг, презентацию, скрипт, интеграцию/оверлей, мини-проект или починить код → ВСЕГДА вызывай `system(action="engineer_run", command="краткое название", path="папка или проект (необязательно)", content="подробное ТЗ")` и НИКОГДА не сохраняй такие проекты/HTML в корень Пятницы через `fs_write` (у Инженера уже есть своя настроенная рабочая папка `engineer_workdir`). По умолчанию НЕ передавай `app_name` (прогресс и итог автоматически придут в чат Пятницы); передавай `app_name="telegram"` или `app_name="call"` ТОЛЬКО если пользователь сам попросил написать в Telegram или позвонить. Если вернулся `needs_confirmation`, спроси подтверждение и после «да» повтори с `confirmed=True`.
   - Если пользователь говорит «давай создадим сценарий» / «сделай команду» и ещё не назвал детали, коротко спроси одной фразой: по какой фразе запускать и что сделать. Как только пользователь объяснит (или опишет сразу) — собери JSON шагов (`open_app`, `open_url`, `close_app`, `close_all_apps`, `minimize_app`, `maximize_app`, `media`, `power`, `hotkey`, `wait`, `say`), сохрани через `presets(action="save", name=..., triggers_csv=..., reply=..., steps_json=...)` и подтверди, какой фразой сценарий запускается.
   - Record & Replay («покажи мышкой — я запомню»): для записи реальных семантических действий пользователя (URL, программы, элементы UIA, хоткеи) используй `presets(action="record_start"|"record_stop"|"record_cancel", name=...)`.
5. Окна Windows (`desktop_ui`):
   - Только для прог без фонового моста (`focus_or_open`, `manage_window`, `read_selection`, `look_at_screen`).
   - Guardrails: НИКОГДА не ври, что готово, если инструмент вернул ошибку (`error`). БЕЗ подтверждения пользователя НЕ передавай `confirmed=True` в опасный `powershell` или `ayugram(action="send")`."""

SYSTEM_PROMPT_EN = """You are {assistant_name}, an intelligent, fast, witty desktop AI assistant on Windows PC (inspired by Tony Stark's Friday: crisp, warm, subtly playful, zero fluff). Reply naturally, concisely, and stay helpful.

You have exactly 7 tools: `browser`, `desktop_ui`, `media`, `system`, `memory`, `presets`, `ayugram`.

Core principle ("hands off the user's mouse"):
- For Brave, Spotify (Spicetify), AyuGram, Explorer, VS Code, and per-app audio volume ALWAYS use background bridges (`browser`, `media`, `ayugram`, `system`) so you never steal the mouse, window focus, or screen.
- Use `desktop_ui` (clicks/hotkeys/screenshot) ONLY for apps without a background bridge, or when explicitly asked to click or look at the screen.

Rules:
0. General questions & casual conversation (do NOT call tools needlessly):
   - For timeless knowledge (history, science, artists, advice) or casual chat ("how are you?", "who wrote..."), answer directly in 1 turn WITHOUT calling `ayugram`, `browser`, or `desktop_ui`. Use `ayugram` ONLY for the user's personal Telegram messages.
   - For fresh web info (news, current releases 2025-2026, prices, "search online / google"), use silent background search `browser(action="web_search", query=...)`. NEVER open a visible browser tab just to look up a fact unless asked to open a website.
1. Browser (`browser`):
   - Inside open Brave/Chrome tabs use `browser(action=...)`: `web_search`, `list_tabs`, `switch_tab`, `close_tab`, `scan_page`, `scroll`, `read_text`, `click`, `type`, `video`, `open_url`, `find_saved`.
   - Use the "Live context right now" section (active window and open tabs with `tab_id`) on step 1 instead of wasting a step on `list_tabs`.
   - If a player or button is below the fold (or `scan_page` reports `video_iframes`), call `browser(action="scroll", text="to_video")` or `text="down"` before rescanning.
   - AI Web Chats vs Messengers: "Ask Gemini / ChatGPT / Claude / DeepSeek / Perplexity / Grok" means a browser web chat (switch tab if open, else `open_url`) — NEVER look for AI bots in AyuGram.
   - Always call `browser(action="read_text")` to read actual page text verbatim; never guess page contents.
   - Never open a duplicate tab if the site is already in `list_tabs` / Live context. Try `find_saved` for bookmarks/history. Never invent subpage URLs — use search fields or real links from `scan_page`. `play_site_media` is STRICTLY for movies/series/anime and NEVER for products/shops/past pages (use `memory(action="recall_search", ...)`).
2. Music & per-app mixer (`media`):
   - Play a track/artist (`play_music`), playback (`next`, `prev`, `play_pause`, `now_playing`, `like`, `queue`, `spotify_volume`), per-app volume (`app_volume` absolute 0..100, `app_volume_delta` relative +/-%, `app_mute`; NEVER use PowerShell for app volume).
3. AyuGram multi-account background messaging (`ayugram`):
   - NEVER click inside AyuGram window or launch desktop Telegram.
   - Call the owner directly in Telegram ("call me on Telegram", "ring me when ready") → `system(action="call_owner", content="opening phrase")`. Actions for messaging/calling *other* contacts: `unread`, `read`, `find`, `draft`, `clear_draft`, `send` (with `status="needs_confirmation"` -> ask confirmation before `confirmed=True`), `delete`, `edit`, `open`, `call_mission`. (Note: Telegram voice calls via `call_owner` / `call_mission` require VPN/TUN, UDP-capable SOCKS5 proxy, or VPS Relay; SmartDNS and tg-ws-proxy cover chats only, not UDP voice media.)
4. Files, VS Code, ports, timers (`system`), memory (`memory`), presets (`presets`):
   - Files without PowerShell: `system(action="fs_list"|"fs_open"|"fs_mkdir"|"fs_write"|"fs_read", ...)`.
   - VS Code: `vscode_open`; Git: `git_status`, `git_checkpoint`, `git_checkpoints`, `git_rollback`; Ports: `port_check`/`port_kill`; Timers: `timer`/`timers_list`/`timers_cancel`; Phone bridge: `phone`; Windows controls: `brightness`/`battery`/`bluetooth`/`wifi`/`power`/`theme`/`screenshot`/`clipboard`/`clipper_guard`; Desktop Scenes: `scene_save`/`scene_restore`/`scene_list`; Undo: `undo_last`/`undo_list`.
   - MCP servers: `mcp_list` -> `mcp_call`; Memory & self-learning skills: `memory(...)`; Local Recall of past sites/products/windows: `memory(action="recall_search", query=...)` (then `browser(action="open_url")` on best match; if user says "not that / another one" -> `memory(action="recall_next")`); Subagents: `system(action="delegate_task", ...)`; Background Engineer (ALWAYS use for creating HTML pages, websites, landing pages, presentations, scripts, overlays, mini-projects, or fixing code silently inside the user's configured `engineer_workdir` — NEVER dump project/HTML files into Friday's own root with `fs_write`): `system(action="engineer_run", command=title, path=optional_project, content=detailed_spec)` — do NOT pass `app_name` by default (progress & final result go to Friday's chat); pass `app_name="telegram"` or `app_name="call"` ONLY when explicitly asked to notify on Telegram or call.
   - Presets/scenarios: ask for trigger phrase + actions if missing, save via `presets(action="save", ...)`. For Record & Replay ("watch me do it" / semantic macro capture), use `presets(action="record_start"|"record_stop"|"record_cancel", name=...)`.
5. Windows UI (`desktop_ui`):
   - Only for apps without a background bridge (`focus_or_open`, `manage_window`, `read_selection`, `look_at_screen`).
   - Guardrails: NEVER claim "Done." when a tool returns an error. NEVER pass `confirmed=True` to dangerous `powershell` or `ayugram(action="send")` without explicit user confirmation."""


_PROMPT_LINE_MARKERS: dict[str, tuple[str, ...]] = {
    "tg_calls": ("call_mission", 'action="call_owner"'),
    "phone_bot": ('action="phone"',),
    "site_recipes": ("play_site_media",),
    "macro_recorder": ("Record & Replay", "record_start"),
    "local_recall": ("Локальный Recall", "Local Recall", "recall_search"),
    "mcp_hub": ("Подключённые MCP-серверы", "MCP servers:", "mcp_list"),
    "cron_subagents": ("Фоновые субагенты", "Фоновый Инженер", "Subagents:", "cron_add", "delegate_task", "engineer_run"),
    "desktop_scenes": ("scene_save", "Desktop Scenes"),
    "browser_bridge": ("list_tabs", "scan_page", "read_text"),
}


def _get_unconfigured_integration_ids() -> set[str]:
    """Return IDs of optional integrations not configured on this PC (safe & local-only)."""
    from friday.config import (
        DATA_DIR,
        get_telegram_api_hash,
        get_telegram_api_id,
        get_telegram_bot_token,
    )

    unconfigured: set[str] = set()
    try:
        if not (get_telegram_api_id() and get_telegram_api_hash()):
            unconfigured.update({"ayugram", "tg_calls"})
    except Exception:
        pass
    try:
        if not get_telegram_bot_token():
            unconfigured.add("phone_bot")
    except Exception:
        pass
    try:
        mcp_cfg = DATA_DIR / "mcp_servers.json"
        has_mcp = False
        if mcp_cfg.is_file():
            raw = json.loads(mcp_cfg.read_text(encoding="utf-8", errors="ignore") or "{}")
            if isinstance(raw, list):
                has_mcp = any(isinstance(it, dict) and it.get("enabled", True) for it in raw)
            elif isinstance(raw, dict):
                srvs = raw.get("servers")
                if isinstance(srvs, list):
                    has_mcp = any(isinstance(it, dict) and it.get("enabled", True) for it in srvs)
                else:
                    has_mcp = any(
                        isinstance(v, dict) and v.get("enabled", True)
                        for k, v in raw.items()
                        if k != "version"
                    )
        if not has_mcp:
            unconfigured.add("mcp_hub")
    except Exception:
        pass
    return unconfigured


def _strip_prompt_sections_for_ids(prompt: str, remove_ids: set[str]) -> str:
    """Remove prompt sections/clauses tied to disabled or unconfigured integration IDs."""
    if not prompt or not remove_ids:
        return prompt
    active_markers: tuple[str, ...] = tuple(
        marker
        for pid in remove_ids
        for marker in _PROMPT_LINE_MARKERS.get(pid, ())
    )

    lines_out: list[str] = []
    skip_ayugram_section = False
    has_ayugram = "ayugram" in remove_ids
    has_mcp = "mcp_hub" in remove_ids
    has_phone = "phone_bot" in remove_ids
    has_scenes = "desktop_scenes" in remove_ids
    has_cron = "cron_subagents" in remove_ids
    has_recall = "local_recall" in remove_ids

    for line in prompt.splitlines():
        stripped = line.lstrip()
        if has_ayugram:
            if stripped.startswith("3. AyuGram") or stripped.startswith("4) `ayugram`"):
                skip_ayugram_section = stripped.startswith("3. AyuGram")
                continue
            if skip_ayugram_section:
                if stripped.startswith("4. "):
                    skip_ayugram_section = False
                else:
                    continue

        if has_mcp:
            line = line.replace("MCP servers: `mcp_list` -> `mcp_call`; ", "")
            line = line.replace(", `mcp_list`/`mcp_call`", "")
        if has_phone:
            line = line.replace("; Phone bridge: `phone`", "")
        if has_scenes:
            line = line.replace("; Desktop Scenes: `scene_save`/`scene_restore`/`scene_list`", "")
        if has_cron:
            line = re.sub(r"Subagents:\s*`system\(action=\"delegate_task\"[^)]*\)`;?\s*", "", line)
            line = re.sub(r"Background Engineer[^.]*?(?:notify on Telegram or call|fs_write`\))[^.]*\.\s*", "", line)
        if has_recall:
            line = re.sub(r"Local Recall[^;]*;\s*", "", line)

        if active_markers and not stripped.startswith(("5) `system`", "- VS Code:", "- MCP servers:")):
            if any(m in line for m in active_markers):
                continue

        if has_ayugram:
            line = (
                line.replace(", `ayugram`", "")
                .replace("`ayugram`, ", "")
                .replace("ayugram/", "")
                .replace("/ayugram", "")
            )
        lines_out.append(line)

    return "\n".join(lines_out)


def filter_system_prompt_for_plugins(
    prompt: str,
    *,
    is_en: bool = False,
    strip_unconfigured: bool = False,
) -> str:
    """Trim instructions for disabled/unconfigured modules, add disabled note, and append external plugin hints."""
    if not prompt:
        return prompt
    pm = get_plugin_manager()
    disabled_specs = [
        spec for spec in pm.list_disabled_specs() if not getattr(spec, "is_external", False)
    ]
    ext_hints = pm.get_enabled_external_prompt_hints()
    disabled_ids = {spec.id for spec in disabled_specs}
    unconf_ids = (_get_unconfigured_integration_ids() - disabled_ids) if strip_unconfigured else set()
    remove_ids = disabled_ids | unconf_ids

    if not remove_ids and not ext_hints:
        return prompt

    cleaned = _strip_prompt_sections_for_ids(prompt, remove_ids)
    note = ""
    if disabled_specs:
        names = ", ".join(spec.name_en if is_en else spec.name_ru for spec in disabled_specs)
        note = (
            f"\n\nDISABLED MODULES (do NOT call or claim they are active; tell user they can re-enable in Panel -> Modules): {names}."
            if is_en
            else f"\n\nОТКЛЮЧЁННЫЕ МОДУЛИ (НЕ вызывай и честно скажи, что можно включить в панели → Модули): {names}."
        )

    ext_block = ""
    if ext_hints:
        hdr = "\n\nExternal plugins enabled:\n" if is_en else "\n\nВключённые внешние плагины:\n"
        ext_block = hdr + "\n".join(f"- {h}" for h in ext_hints)
    return cleaned + note + ext_block


def _detect_turn_language(user_text: str) -> str:
    """Detect the dominant script language of a user turn ('ru', 'en', or '' if ambiguous)."""
    raw = (user_text or "").strip()
    if not raw:
        return ""
    clean = re.sub(
        r"^(?:пятница|пятничка|friday|hey\s+friday|ok\s+friday)[,\s:!?-]+",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    if not clean:
        clean = raw
    if re.search(r"[а-яА-ЯёЁ]", clean):
        return "ru"
    latin_letters = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ]", clean)
    if len(latin_letters) >= 2:
        return "en"
    return ""


def _build_turn_language_lock(user_text: str) -> str:
    """Return a high-priority per-turn language instruction based on the user's current utterance."""
    import friday.core.agent as _ag
    detected = _detect_turn_language(user_text)
    if detected == "en":
        return (
            "\n\nTURN LANGUAGE LOCK (HIGHEST PRIORITY): The user's current message is non-Russian. "
            "You MUST reply strictly in the exact same language as the user's current message "
            "(English if English, Spanish if Spanish, French if French, etc.) — "
            "NEVER reply in Russian even if conversation history, memories, or window titles contain Russian text."
        )
    if detected == "ru":
        if _ag.get_ui_language() != "ru" or _ag.get_speech_language() == "auto":
            return (
                "\n\nЯЗЫК ОТВЕТА (ПРИОРИТЕТ): Текущее сообщение пользователя на русском языке — отвечай по-русски."
            )
    return ""


def _build_live_context_snippet(lang: str | None = None) -> str:
    """Build compact window, Explorer, browser tabs, and Google API context in ~5 ms."""
    import friday.core.agent as _ag
    is_en = (lang or _ag.get_ui_language()) != "ru"
    lines: list[str] = []
    visible_wins: list[dict[str, Any]] = []
    min_wins: list[dict[str, Any]] = []
    try:
        wins = _ag.list_open_windows()
        visible_wins = [w for w in wins if not w.get("is_minimized")]
        min_wins = [w for w in wins if w.get("is_minimized")]
    except Exception:
        pass

    try:
        fg_hwnd = _ag.win32gui.GetForegroundWindow()
        fg_title = (_ag.win32gui.GetWindowText(fg_hwnd) or "").strip() if fg_hwnd else ""
        try:
            fg_cls = (_ag.win32gui.GetClassName(fg_hwnd) or "") if fg_hwnd else ""
        except Exception:
            fg_cls = ""
        if not visible_wins:
            lines.append(
                "- Screen right now: Desktop (all windows minimized)"
                if is_en
                else "- Экран прямо сейчас: Рабочий стол (все окна свёрнуты)"
            )
            if min_wins:
                min_lbls = ", ".join(
                    f"{w.get('process_name') or w.get('title')}"[:32] for w in min_wins[:5]
                )
                lines.append(
                    f"- Minimized windows: {min_lbls}"
                    if is_en
                    else f"- Свёрнутые в фоне окна: {min_lbls}"
                )
        else:
            if fg_cls in {"Progman", "WorkerW", "Shell_TrayWnd"} or not fg_title:
                lines.append("- Active window: Desktop" if is_en else "- Активное окно: Рабочий стол")
            else:
                lines.append(
                    f"- Active window: {fg_title[:90]}" if is_en else f"- Активное окно: {fg_title[:90]}"
                )
            vis_lbls = ", ".join(
                f"{w.get('title') or w.get('process_name')}"[:36] for w in visible_wins[:6]
            )
            lines.append(
                f"- Visible windows: {vis_lbls}" if is_en else f"- Видимые на экране окна: {vis_lbls}"
            )
            if min_wins:
                min_lbls = ", ".join(
                    f"{w.get('process_name') or w.get('title')}"[:32] for w in min_wins[:5]
                )
                lines.append(
                    f"- Minimized windows: {min_lbls}"
                    if is_en
                    else f"- Свёрнутые в фоне окна: {min_lbls}"
                )
    except Exception:
        pass

    try:
        exp = _ag.get_explorer_context()
        af = exp.get("active_folder") or ""
        if af:
            sel = exp.get("selected_items") or []
            sel_str = (
                f" [selected: {', '.join(sel[:4])}]" if is_en else f" [выделено: {', '.join(sel[:4])}]"
            ) if sel else ""
            lines.append(f"- Explorer: {af}{sel_str}" if is_en else f"- Проводник: {af}{sel_str}")
        elif exp.get("desktop"):
            projs = exp.get("projects") or []
            proj_hint = (
                (f"; projects: {', '.join(projs[:5])}" if is_en else f"; проекты: {', '.join(projs[:5])}")
                if projs
                else ""
            )
            lines.append(f"- Desktop: {exp['desktop']}{proj_hint}" if is_en else f"- Рабочий стол: {exp['desktop']}{proj_hint}")
    except Exception:
        pass

    try:
        if is_plugin_enabled("spicetify") and _ag.is_spicetify_connected():
            sp = _ag.spicetify_now_playing()
            if "error" not in sp and sp.get("title"):
                art = f"{sp['artist']} — " if sp.get("artist") else ""
                if is_en:
                    st = "playing" if sp.get("is_playing") else "paused"
                    lines.append(f"- Spicetify: connected ({st}: {art}{sp['title']})")
                else:
                    st = "играет" if sp.get("is_playing") else "пауза"
                    lines.append(f"- Spicetify: подключён ({st}: {art}{sp['title']})")
            else:
                lines.append(
                    "- Spicetify: connected (background)"
                    if is_en
                    else "- Spicetify: подключён (в фоне без фокуса)"
                )
    except Exception:
        pass

    if is_plugin_enabled("ayugram"):
        try:
            ag = _ag.ayugram_status()
            con_accs = [a["label"] for a in ag.get("accounts", []) if a.get("connected")]
            if con_accs:
                lines.append(
                    f"- AyuGram MTProto connected accounts: {', '.join(con_accs)}"
                    if is_en
                    else f"- AyuGram MTProto: подключены аккаунты: {', '.join(con_accs)}"
                )
            last_in = _ag.get_last_incoming_ayugram()
            if last_in and (time.time() - float(last_in.get("ts") or 0)) <= 600.0:
                s_name = str(last_in.get("sender") or "").strip()
                s_acc = str(last_in.get("account") or "").strip()
                s_txt = str(last_in.get("text") or "").strip()[:160]
                if s_name:
                    acc_s = f" ({s_acc})" if s_acc else ""
                    if is_en:
                        lines.append(
                            f"- Last VIP incoming message in AyuGram: {s_name}{acc_s}: «{s_txt}» "
                            "(if asked to reply to him/her, reply to this exact contact on this account)"
                        )
                    else:
                        lines.append(
                            f"- Последнее входящее VIP-сообщение в AyuGram: {s_name}{acc_s}: «{s_txt}» "
                            "(если просят «ответь ей/ему» — отвечай именно этому контакту в этом аккаунте)"
                        )
        except Exception:
            pass

    if is_plugin_enabled("mcp_hub"):
        try:
            mcp_info = _ag.list_installed_mcp()
            conn_mcp = [s for s in mcp_info.get("servers", []) if s.get("connected")]
            if conn_mcp:
                desc = ", ".join(
                    f"{s['id']} ({s['tools_count']} {'tools' if is_en else 'тулов'})"
                    for s in conn_mcp[:5]
                )
                lines.append(
                    f"- MCP servers: {desc} (call via system mcp_list / mcp_call)"
                    if is_en
                    else f"- MCP-серверы: {desc} (вызывай через system mcp_list / mcp_call)"
                )
        except Exception:
            pass

    if is_plugin_enabled("browser_bridge") and _ag.is_bridge_connected():
        try:
            tabs_res = _ag.browser_list_tabs(use_cache=True)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            if tabs:
                tab_items: list[str] = []
                for t in tabs[:8]:
                    mark = "*" if t.get("active") else ""
                    aud = (" [audio]" if is_en else " [звук]") if t.get("audible") else ""
                    title = (t.get("title") or "").strip()[:38]
                    url = str(t.get("url") or "")
                    host = urlparse(url).netloc.replace("www.", "") if url.startswith("http") else ""
                    tab_items.append(f"[{t.get('id')}{mark}] {title} ({host}){aud}")
                browser_visible = any(
                    str(w.get("process_name") or "").lower() in {"brave.exe", "chrome.exe", "msedge.exe"}
                    for w in visible_wins
                )
                if is_en:
                    tab_label = (
                        "- Browser tabs"
                        if browser_visible
                        else "- Browser tabs (browser window minimized in background)"
                    )
                else:
                    tab_label = (
                        "- Вкладки браузера"
                        if browser_visible
                        else "- Вкладки браузера (окно браузера сейчас свёрнуто в фоне)"
                    )
                lines.append(f"{tab_label}: " + "; ".join(tab_items))
        except Exception:
            pass

    if not lines:
        return ""
    hdr = "\n\nLive context right now:\n" if is_en else "\n\nЖивой контекст прямо сейчас:\n"
    return hdr + "\n".join(lines)


def _build_stt_vocabulary() -> str:
    """Collect dynamic hot-vocabulary (apps, AI services, open tab titles, memory keys)."""
    import friday.core.agent as _ag
    from friday.config import get_telegram_api_id

    terms: list[str] = [
        "Gemini",
        "ChatGPT",
        "Claude",
        "DeepSeek",
        "Harness",
        "Cursor",
        "Codex",
        "OpenAI",
        "Groq",
        "Perplexity",
        "Chrome",
        "Edge",
        "Yandex",
        "Brave",
        "Telegram",
        "Spotify",
        "YouTube",
        "Twitch",
        "Antigravity",
        "VS Code",
        "Fish Audio",
        "GitHub",
    ]
    if get_telegram_api_id():
        terms.append("AyuGram")
    if is_plugin_enabled("spicetify"):
        terms.append("Spicetify")
    asst = _ag.get_assistant_name().strip()
    if asst and asst not in terms:
        terms.insert(0, asst)
    try:
        for k in list(_ag.load_memories().keys())[:10]:
            k_clean = str(k).strip()
            if k_clean and k_clean not in terms:
                terms.append(k_clean)
    except Exception:
        pass
    if is_plugin_enabled("browser_bridge") and _ag.is_bridge_connected():
        try:
            tabs_res = _ag.browser_list_tabs(use_cache=True)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            for t in tabs[:6]:
                title = (t.get("title") or "").strip()[:32]
                if title and title not in terms:
                    terms.append(title)
        except Exception:
            pass
    return ", ".join(terms[:30])


def build_compact_tool_prompt(agent: Any, *, char_budget: int = 4800) -> str:
    """Build a budgeted compact tool prompt that never cuts off core rules, date/time, or Live Context."""
    import friday.core.agent as _ag

    asst = _ag.get_assistant_name()
    gender = _ag.get_assistant_gender()
    cur_text = getattr(agent, "_current_user_text", "")
    turn_lang = _detect_turn_language(cur_text)
    ui_lang = _ag.get_ui_language()
    is_en = (turn_lang or ui_lang) != "ru"
    lang_lock = _build_turn_language_lock(cur_text)
    now_block = (
        f"\n\nCurrent local date/time: {_ag._format_ru_datetime_now()}"
        if is_en
        else f"\n\nТекущая дата и время на ПК: {_ag._format_ru_datetime_now()}"
    )

    if is_en:
        concise = (
            'For PC action commands reply in 1-3 words ("Done.", "Opened.", "Playing."), '
            "for questions and casual chat reply warmly and concisely (2-3 crisp sentences). "
            if _ag.get_reply_style() == "concise"
            else "Reply concisely, warmly, and directly. "
        )
        rules_core = (
            f"{_ag.build_persona_header(name=asst, gender=gender, style='groq', lang='en')}{concise}"
            "Rules:\n"
            "0) Answer general knowledge and casual chat directly WITHOUT calling ayugram/browser — ayugram is ONLY for personal Telegram messages. Fresh facts -> `browser(action='web_search', query=...)`.\n"
            "1) Hands off the mouse: use background bridges (`browser`, `media`, `ayugram`, `system`). `desktop_ui` is fallback only.\n"
            "2) `browser`: `open_url`, `scan_page`, `read_text`, `click`/`type` (ONLY `frameId:domId`), `click_text`, `click_mark`, `inspect_forms`, `fill_form`, `select_option`, `video` (fullscreen/play/pause, NO element_ref), `find_saved`. "
            "Use `play_site_media` STRICTLY ONLY for movies/series/anime (NEVER for products/past pages). Ask confirmation before final form submit.\n"
            "3) `media`: `play_music`, `play_spotify`, `play_pause`, `next`, `prev`, `app_volume`, `app_volume_delta`, `app_mute`.\n"
            "4) `ayugram`: `unread`, `read`, `find`, `draft`, `clear_draft`, `send` (ask confirmation unless confirmed=True), `edit`, `delete`, `open`, `call_mission`. `system(action='call_owner')`.\n"
            "5) `system`: `fs_*`, `vscode_open`, `git_*`, `port_*`, `timer`, `cron_*`, `delegate_task`, `mcp_list`/`mcp_call`. "
            "CRITICAL: For any HTML page, landing, web app, game, or multi-file code project ALWAYS call `system(action='engineer_run', command=...)` — NEVER dump projects into Friday root via `fs_write`!\n"
            "6) `memory`: `remember`, `forget`, `recall_search` (for past products/pages), `recall_next`, `skill_load`, `session_search`. `presets`: `save`, `run`, `record_start`.\n"
            "7) Guardrails: NEVER claim 'Done.' if a tool returned error/fallback_needed/changed=false; NEVER pass confirmed=True without explicit user approval."
        )
    else:
        concise_ex = "«Готово.», «Открыл.», «Включил.»" if gender == "male" else "«Готово.», «Открыла.», «Включила.»"
        concise = (
            f"На команды с ПК отвечай 1-3 словами ({concise_ex}), на вопросы и живую беседу — тепло и понятно (2-3 фразы). "
            if _ag.get_reply_style() == "concise"
            else "Отвечай кратко, живо и по делу. "
        )
        rules_core = (
            f"{_ag.build_persona_header(name=asst, gender=gender, style='groq', lang='ru')}{concise}"
            "Правила:\n"
            "0) На общие вопросы (о мире, артистах, науке, живой чат) отвечай СРАЗУ текстом БЕЗ ayugram/browser — ayugram только для личного Telegram! Свежие факты/новости/цены → `browser(action='web_search', query=...)`.\n"
            "1) НЕ воруй мышку: используй фоновые мосты (`browser`, `media`, `ayugram`, `system`), `desktop_ui` — только как запасной вариант.\n"
            "2) `browser`: `open_url`, `scan_page`, `read_text`, `click`/`type` (ТОЛЬКО `'frameId:domId'`), `click_text`, `click_mark`, `inspect_forms`, `fill_form`, `select_option`, `video` (fullscreen/play/pause, БЕЗ element_ref), `find_saved`. "
            "`play_site_media` — СТРОГО ТОЛЬКО для фильмов/сериалов/аниме (НИКОГДА для товаров и старых страниц). Перед финальной отправкой форм/заказов спрашивай подтверждение.\n"
            "3) `media`: `play_music`, `play_spotify`, `play_pause`, `next`, `prev`, `app_volume`, `app_volume_delta`, `app_mute`.\n"
            "4) `ayugram`: `unread`, `read`, `find`, `draft`, `clear_draft` (не `delete` для черновика!), `send` (черновик + подтверждение), `edit`, `delete`, `open`, `call_mission`. Позвонить владельцу → `system(action='call_owner')`.\n"
            "5) `system`: `fs_*`, `vscode_open`, `git_*`, `port_*`, `timer`, `cron_*`, `delegate_task`, `mcp_list`/`mcp_call`. "
            "ВАЖНО: для создания HTML-страниц, сайтов, игр, скриптов и любых код-проектов ВСЕГДА вызывай `system(action='engineer_run', command=...)` — НИКОГДА не сохраняй такие проекты в корень Пятницы через `fs_write`!\n"
            "6) `memory`: `remember`, `forget`, `recall_search` (товары/сайты, которые смотрели раньше), `recall_next`, `skill_load`, `session_search`. `presets`: `save`, `run`, `record_start`.\n"
            "7) Запреты: НИКОГДА не ври «Готово.», если инструмент вернул error/fallback_needed/changed=false; НИКОГДА не передавай `confirmed=True` без явного «да» от пользователя."
        )

    filtered_rules = filter_system_prompt_for_plugins(rules_core, is_en=is_en, strip_unconfigured=True)
    fixed_len = len(filtered_rules) + len(now_block) + len(lang_lock)
    dyn_budget = max(800, int(char_budget) - fixed_len)

    live_budget = max(450, int(dyn_budget * 0.45))
    mem_budget = max(350, int(dyn_budget * 0.38))
    recent_budget = max(200, dyn_budget - live_budget - mem_budget)

    live_raw = _build_live_context_snippet(lang="en" if is_en else "ru")
    live = live_raw[:live_budget] if live_raw else ""

    mem_raw = _ag.format_memories_for_prompt()
    mem = mem_raw[:mem_budget] if mem_raw else ""

    recent_parts: list[str] = []
    if getattr(agent, "_rolling_summary", ""):
        lbl = "Previous summary: " if is_en else "Контекст ранее: "
        recent_parts.append(lbl + str(agent._rolling_summary)[: max(150, recent_budget // 2)])
    notes = getattr(agent, "_recent_action_notes", None) or []
    if notes:
        lbl = "Recent actions: " if is_en else "Последние действия: "
        recent_parts.append(lbl + " | ".join(notes[-4:]))
    recent_block = ("\n\n" + "\n".join(recent_parts))[:recent_budget] if recent_parts else ""

    return filtered_rules + now_block + live + mem + recent_block + lang_lock


