"""Persistent user intent presets & routines executed locally in < 200 ms with zero LLM calls."""

from __future__ import annotations

import difflib
import json
import re
import time
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.storage_utils import atomic_write_json, migrate_legacy_data_file

ROUTINES_FILE: Path = DATA_DIR / "routines.json"

_DEFAULT_PRESETS: dict[str, dict[str, Any]] = {
    "вечер": {
        "triggers": ["вечерний режим", "режим кино", "погнали смотреть", "смотреть сериал"],
        "steps": [
            {"action": "open_url", "target": "https://www.youtube.com"},
            {"action": "minimize_app", "target": "ayugram"},
        ],
    },
    "работа": {
        "triggers": ["давай работать", "рабочий режим", "за работу", "начинаем работать"],
        "steps": [
            {"action": "open_app", "target": "brave"},
            {"action": "open_app", "target": "ayugram"},
        ],
    },
    "спать": {
        "triggers": ["я спать", "пора спать", "спокойной ночи", "режим сна"],
        "reply": "Добрых снов!",
        "steps": [
            {"action": "close_all_apps", "target": ""},
            {"action": "power", "target": "shutdown", "delay_seconds": 8},
        ],
    },
}

_INTENT_FILLERS = {"пожалуйста", "плиз", "быстро", "срочно", "мне", "уже", "давай", "с", "в", "на", "к", "и", "по"}


def _phonetic_ru_norm(text: str) -> str:
    """Normalize Russian/transliterated STT variations (ё->е, дж->г, unstressed vowels, doubles)."""
    s = (text or "").lower().strip(" .,!?")
    s = s.replace("ё", "е").replace("дж", "г")
    s = s.translate(str.maketrans({"о": "а", "и": "е", "ы": "е", "э": "е", "й": "е"}))
    return re.sub(r"(.)\1+", r"\1", s)


def _token_fuzzy_matches(tok_a: str, tok_b: str) -> bool:
    """Return True if two words match exactly, phonetically, or via close stem/STT similarity."""
    if tok_a == tok_b:
        return True
    na = _phonetic_ru_norm(tok_a)
    nb = _phonetic_ru_norm(tok_b)
    if na == nb and len(na) >= 3:
        return True
    if len(na) >= 4 and len(nb) >= 4:
        if difflib.SequenceMatcher(None, na, nb).ratio() >= 0.80:
            return True
        if na[:4] == nb[:4] and difflib.SequenceMatcher(None, na, nb).ratio() >= 0.72:
            return True
    return False


def _write_presets(data: dict[str, dict[str, Any]]) -> None:
    atomic_write_json(ROUTINES_FILE, data, trailing_newline=True)


def load_presets() -> dict[str, dict[str, Any]]:
    """Load rich intent presets ({name: {'triggers': [...], 'steps': [...], 'reply': ...}}) with starter defaults."""
    migrate_legacy_data_file(ROUTINES_FILE)
    if not ROUTINES_FILE.exists():
        _write_presets(_DEFAULT_PRESETS)
        return {
            k: {
                "triggers": list(v["triggers"]),
                "steps": list(v["steps"]),
                "reply": str(v.get("reply") or "").strip(),
            }
            for k, v in _DEFAULT_PRESETS.items()
        }
    try:
        raw = json.loads(ROUTINES_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for raw_k, raw_v in raw.items():
            k = str(raw_k).strip().lower()
            if not k:
                continue
            if isinstance(raw_v, list):
                out[k] = {"triggers": [], "steps": raw_v, "reply": ""}
            elif isinstance(raw_v, dict) and isinstance(raw_v.get("steps"), list):
                trigs = [str(t).strip().lower() for t in (raw_v.get("triggers") or []) if str(t).strip()]
                out[k] = {
                    "triggers": trigs,
                    "steps": raw_v["steps"],
                    "reply": str(raw_v.get("reply") or "").strip(),
                }
        return out
    except Exception:
        return {}


def load_routines() -> dict[str, list[dict[str, Any]]]:
    """Backward-compatible helper returning {name: steps_list}."""
    return {name: preset["steps"] for name, preset in load_presets().items()}


def match_routine_by_intent(user_text: str) -> str | None:
    """Match free-form Russian phrases to a local preset name by exact, substring, or phonetic/fuzzy tokens."""
    raw = (user_text or "").lower().strip(" .,!?")
    if not raw:
        return None

    presets = load_presets()
    if not presets:
        return None

    # 1. Exact preset name (with optional command verb stripped)
    cand = re.sub(
        r"^(?:запусти|включи|выполни|активируй|открой|начни)\s+(?:рутину\s+|сценарий\s+|пресет\s+|режим\s+)?",
        "",
        raw,
    ).strip()
    if raw in presets:
        return raw
    if cand and cand in presets:
        return cand

    # 2. Substring phrase trigger match
    for name, preset in presets.items():
        for trig in preset.get("triggers", []):
            if raw == trig or (len(trig) >= 5 and trig in raw):
                return name

    # 3. Phonetic & fuzzy token overlap match (multi-token triggers & multi-word preset names)
    core_tokens = [
        t for t in re.findall(r"[a-zа-яё0-9]+", raw) if t not in _INTENT_FILLERS and len(t) >= 2
    ]
    if len(core_tokens) >= 2:
        best_name: str | None = None
        best_score = 0
        for name, preset in presets.items():
            candidates = list(preset.get("triggers", []))
            if " " in name:
                candidates.append(name)
            for trig in candidates:
                trig_tokens = [
                    t for t in re.findall(r"[a-zа-яё0-9]+", trig) if t not in _INTENT_FILLERS and len(t) >= 2
                ]
                if len(trig_tokens) < 2:
                    continue
                if all(any(_token_fuzzy_matches(tt, ct) for ct in core_tokens) for tt in trig_tokens):
                    if len(trig_tokens) > best_score:
                        best_score = len(trig_tokens)
                        best_name = name
        if best_name is not None:
            return best_name

    # 4. Whole-phrase phonetic similarity match (guards against random short words)
    cand_norm = _phonetic_ru_norm(cand or raw)
    if len(cand_norm) >= 5:
        for name, preset in presets.items():
            phrases = list(preset.get("triggers", [])) + [name]
            for phrase in phrases:
                p_norm = _phonetic_ru_norm(phrase)
                if len(p_norm) < 5 or abs(len(cand_norm) - len(p_norm)) > 4:
                    continue
                if difflib.SequenceMatcher(None, cand_norm, p_norm).ratio() >= 0.84:
                    return name

    return None


def save_user_routine(
    name: str,
    steps_json: str,
    triggers_csv: str = "",
    reply: str | None = None,
) -> dict[str, Any]:
    """Save a named multi-step preset with optional comma-separated free-form trigger phrases and custom reply."""
    clean_name = (name or "").strip().lower()
    if not clean_name:
        return {"error": "Название пресета не может быть пустым."}

    try:
        steps = json.loads(steps_json)
    except Exception as exc:
        return {"error": f"Невалидный JSON в steps_json: {exc}"}

    if not isinstance(steps, list) or not steps:
        return {"error": "steps_json должен быть непустым JSON-массивом действий."}

    data = load_presets()
    existing = data.get(clean_name, {})
    existing_triggers = existing.get("triggers", [])
    triggers = (
        [t.strip().lower() for t in triggers_csv.split(",") if t.strip()]
        if triggers_csv.strip()
        else existing_triggers
    )
    final_reply = str(existing.get("reply") or "").strip() if reply is None else str(reply).strip()
    entry: dict[str, Any] = {"triggers": triggers, "steps": steps}
    if final_reply:
        entry["reply"] = final_reply
    data[clean_name] = entry
    _write_presets(data)
    return {
        "status": "saved",
        "name": clean_name,
        "triggers": triggers,
        "reply": final_reply,
        "steps_count": len(steps),
    }


def delete_user_routine(name: str) -> dict[str, Any]:
    """Delete a saved preset/routine by name."""
    clean_name = (name or "").strip().lower()
    data = load_presets()
    if clean_name in data:
        del data[clean_name]
        _write_presets(data)
        return {"status": "deleted", "name": clean_name}
    return {"status": "not_found", "name": clean_name}


def execute_user_routine(name: str) -> dict[str, Any]:
    """Execute a saved preset/routine locally in milliseconds without LLM round-trips."""
    from friday.tools.pc_controls import (
        hibernate_pc,
        lock_screen,
        restart_now_safe,
        shutdown_now_safe,
        sleep_pc,
        turn_off_display,
    )
    from friday.tools.windows_manager import (
        close_all_windows,
        control_system_media,
        focus_or_open_app,
        manage_window_state,
        open_url_in_browser,
        send_hotkey_combo,
    )

    clean_name = (name or "").strip().lower()
    presets = load_presets()
    preset = presets.get(clean_name)
    if not preset:
        return {"status": "not_found", "name": clean_name, "available": list(presets.keys())}

    steps = preset["steps"]
    custom_reply = str(preset.get("reply") or "").strip()
    results: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        act = str(step.get("action") or "").strip().lower()
        target = str(step.get("target") or "").strip()
        try:
            if act == "open_app":
                res = focus_or_open_app(target)
            elif act == "open_url":
                res = open_url_in_browser(target)
            elif act == "close_app":
                res = manage_window_state("close", target)
            elif act == "close_all_apps":
                res = close_all_windows()
            elif act == "minimize_app":
                res = manage_window_state("minimize", target)
            elif act == "maximize_app":
                res = manage_window_state("maximize", target)
            elif act == "media":
                res = control_system_media(target, steps=int(step.get("steps") or 1))
            elif act == "hotkey":
                res = send_hotkey_combo(target, ensure_target=False)
            elif act == "wait":
                time.sleep(max(0.05, min(5.0, float(step.get("seconds") or 0.5))))
                res = {"status": "ok"}
            elif act == "say":
                if target:
                    custom_reply = target
                res = {"status": "ok", "reply": custom_reply}
            elif act == "click_ui":
                from friday.tools.ui_inspector import (
                    click_cached_ui_element,
                    click_ui_element,
                    find_ui_target,
                )

                app_hint = str(step.get("app") or "").strip()
                if app_hint:
                    focus_or_open_app(app_hint)
                    time.sleep(0.22)
                hit = find_ui_target(query=target)
                if hit.get("status") == "ok":
                    if hit.get("method") == "uia" and int(hit.get("element_id") or 0) > 0:
                        res = click_ui_element(int(hit["element_id"]))
                    else:
                        res = click_cached_ui_element(target)
                else:
                    res = {"status": "not_found", "error": f"Элемент «{target}» не найден в окне."}
            elif act == "browser_click_text":
                from friday.tools.web_forms import browser_click_text

                res = browser_click_text(query=target)
            elif act == "power":
                power_target = target.lower()
                raw_delay = step.get("delay_seconds")
                if power_target == "shutdown":
                    delay_sec = max(1, min(300, int(raw_delay if raw_delay is not None else 8)))
                    res = shutdown_now_safe(delay_sec=delay_sec)
                elif power_target == "restart":
                    delay_sec = max(1, min(300, int(raw_delay if raw_delay is not None else 8)))
                    res = restart_now_safe(delay_sec=delay_sec)
                elif power_target == "sleep":
                    res = sleep_pc(delay_sec=float(raw_delay if raw_delay is not None else 4.0))
                elif power_target == "hibernate":
                    res = hibernate_pc(delay_sec=float(raw_delay if raw_delay is not None else 4.0))
                elif power_target == "lock":
                    res = lock_screen()
                elif power_target == "display_off":
                    res = turn_off_display()
                else:
                    res = {"error": f"Неизвестное power-действие: {target}"}
            else:
                res = {"error": f"Неизвестный шаг: {act}"}
        except Exception as exc:
            res = {"error": str(exc)}
        results.append({"action": act, "target": target, "status": res.get("status", "ok")})

    return {
        "status": "ok",
        "name": clean_name,
        "executed": len(results),
        "results": results,
        "reply": custom_reply,
    }


def format_routines_for_prompt() -> str:
    presets = load_presets()
    if not presets:
        return ""
    items: list[str] = []
    for name, preset in presets.items():
        trigs = preset.get("triggers") or []
        if trigs:
            items.append(f'"{name}" ({", ".join(trigs[:3])})')
        else:
            items.append(f'"{name}"')
    return f"\nСохранённые быстрые пресеты пользователя: {'; '.join(items)}."


_APP_ALIAS_MAP: dict[str, str] = {
    "стим": "steam",
    "steam": "steam",
    "дискорд": "discord",
    "discord": "discord",
    "браузер": "brave",
    "брейв": "brave",
    "brave": "brave",
    "хром": "chrome",
    "chrome": "chrome",
    "телегу": "ayugram",
    "телеграм": "ayugram",
    "telegram": "ayugram",
    "аюграм": "ayugram",
    "ayugram": "ayugram",
    "спотифай": "spotify",
    "спотик": "spotify",
    "spotify": "spotify",
    "вс код": "code",
    "vscode": "code",
    "код": "code",
    "обс": "obs",
    "obs": "obs",
    "проводник": "explorer",
    "блокнот": "notepad",
    "калькулятор": "calculator",
}

_URL_ALIAS_MAP: dict[str, str] = {
    "ютуб": "https://www.youtube.com",
    "youtube": "https://www.youtube.com",
    "твич": "https://www.twitch.tv",
    "twitch": "https://www.twitch.tv",
    "вк": "https://vk.com",
    "vk": "https://vk.com",
    "яндекс": "https://ya.ru",
    "гугл": "https://www.google.com",
    "google": "https://www.google.com",
    "гитхаб": "https://github.com",
    "github": "https://github.com",
}

_ALLOWED_ROUTINE_ACTIONS = {
    "open_app",
    "open_url",
    "close_app",
    "close_all_apps",
    "minimize_app",
    "maximize_app",
    "media",
    "power",
    "hotkey",
    "wait",
    "say",
    "click_ui",
    "browser_click_text",
}


def _clean_target_token(raw: str) -> str:
    s = re.sub(r'^[\s«»"\']+|[\s«»"\'.!?]+$', "", (raw or "").strip())
    return s


def _map_app_alias(raw: str) -> str:
    clean = _clean_target_token(raw)
    return _APP_ALIAS_MAP.get(clean.lower(), clean)


def _split_targets(raw: str) -> list[str]:
    parts = re.split(r"\s*(?:,|;|\bи\b)\s*", (raw or "").strip())
    return [_clean_target_token(p) for p in parts if _clean_target_token(p)]


def _normalize_step(raw_step: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw_step, dict):
        return None
    act = str(raw_step.get("action") or "").strip().lower()
    if act not in _ALLOWED_ROUTINE_ACTIONS:
        return None
    target = str(raw_step.get("target") or "").strip()
    step: dict[str, Any] = {"action": act, "target": target}
    if act == "close_all_apps":
        step["target"] = ""
    elif act == "power" and raw_step.get("delay_seconds") is not None:
        try:
            step["delay_seconds"] = max(1, min(300, int(raw_step["delay_seconds"])))
        except (TypeError, ValueError):
            pass
    elif act == "wait":
        try:
            step["seconds"] = round(max(0.2, min(30.0, float(raw_step.get("seconds") or 1.0))), 1)
        except (TypeError, ValueError):
            step["seconds"] = 1.0
    elif act == "media" and raw_step.get("steps") is not None:
        try:
            step["steps"] = max(1, min(15, int(raw_step["steps"])))
        except (TypeError, ValueError):
            pass
    elif act == "click_ui":
        if not target:
            return None
        app_val = str(raw_step.get("app") or "").strip().lower()
        if app_val:
            step["app"] = app_val
        ctrl_val = str(raw_step.get("control_type") or "").strip()
        if ctrl_val:
            step["control_type"] = ctrl_val
    elif act == "browser_click_text":
        if not target:
            return None
    return step


def _parse_routine_locally(description: str) -> dict[str, Any]:
    text = (description or "").strip()
    if not text:
        return {"ok": False, "error": "Опиши сценарий словами."}

    triggers: list[str] = []
    name = ""
    body = text

    # Pattern 1: "когда скажу <trig> —/:/- <body>" or "сценарий <name> —/:/- <body>"
    m_trig = re.match(
        r"^(?:когда(?:\s+я)?\s+(?:скажу|говорю|произнесу)\s+|по\s+фразе\s+|если\s+скажу\s+)(.+?)\s*(?:[—–:\-]|,\s*(?:то|сделай|открой|запусти|закрой|сверни|разверни|включи|выключи|поставь|подожди))\s*(.+)$",
        text,
        re.IGNORECASE,
    )
    if m_trig:
        trig = _clean_target_token(m_trig.group(1)).lower()
        if trig:
            triggers = [trig]
            name = trig
        body = m_trig.group(2).strip()
    else:
        m_scen = re.match(
            r"^(?:сценарий|рутина|пресет|команда)\s+(.+?)\s*[—–:\-]\s*(.+)$",
            text,
            re.IGNORECASE,
        )
        if m_scen:
            trig = _clean_target_token(m_scen.group(1)).lower()
            if trig:
                triggers = [trig]
                name = trig
            body = m_scen.group(2).strip()
        else:
            m_dash = re.match(r"^([^,—–:\-]{2,42}?)\s*[—–:]\s*(.+)$", text)
            if m_dash:
                trig = _clean_target_token(m_dash.group(1)).lower()
                if trig and not re.match(r"^(?:открой|запусти|закрой|сверни|включи|выключи)", trig):
                    triggers = [trig]
                    name = trig
                    body = m_dash.group(2).strip()

    # Extract trailing/clause reply: "скажи <text>" / "ответь <text>"
    reply = ""
    m_rep = re.search(
        r"(?:^|[,;]\s*|\s+и\s+|\s+а\s+потом\s+)(?:скажи|ответь)(?:\s+мне|\s+в\s+ответ)?\s+(.+)$",
        body,
        re.IGNORECASE,
    )
    if m_rep:
        cand_rep = _clean_target_token(m_rep.group(1))
        if cand_rep:
            reply = cand_rep[0].upper() + cand_rep[1:] if len(cand_rep) > 1 else cand_rep
            body = body[: m_rep.start()].strip(" ,;")

    verb_re = r"(?:открой|запусти|включи|закрой|сверни|разверни|поставь|сделай|выключи|перезагрузи|погаси|усыпи|заблокируй|подожди|жди|нажми|скажи|ответь)"
    clauses = re.split(
        rf"\s*(?:,|;|->|→|\bа\s+потом\b|\bа\s+затем\b|\bпотом\b|\bзатем\b|\bи\b(?=\s+{verb_re}\b))\s*",
        body,
        flags=re.IGNORECASE,
    )

    steps: list[dict[str, Any]] = []
    for raw_clause in clauses:
        clause = _clean_target_token(raw_clause)
        if not clause:
            continue
        low = clause.lower()

        if re.search(r"закрой\s+(?:все\s+окна|все\s+программы|все\s+приложения|всё|все)\b", low):
            steps.append({"action": "close_all_apps", "target": ""})
            continue
        if re.search(r"(?:выключи\s+(?:комп|пк|компьютер|ноут|ноутбук)|заверши\s+работу)", low):
            m_sec = re.search(r"(\d+)\s*(?:сек|с\b)", low)
            step: dict[str, Any] = {"action": "power", "target": "shutdown"}
            if m_sec:
                step["delay_seconds"] = max(1, min(300, int(m_sec.group(1))))
            else:
                step["delay_seconds"] = 8
            steps.append(step)
            continue
        if re.search(r"перезагруз", low):
            steps.append({"action": "power", "target": "restart", "delay_seconds": 8})
            continue
        if re.search(r"(?:спящий\s+режим|усыпи|в\s+сон\b)", low):
            steps.append({"action": "power", "target": "sleep", "delay_seconds": 4})
            continue
        if re.search(r"заблокируй(?:\s+экран|\s+пк|\s+комп)?", low):
            steps.append({"action": "power", "target": "lock"})
            continue
        if re.search(r"(?:погаси|выключи)\s+экран", low):
            steps.append({"action": "power", "target": "display_off"})
            continue
        if re.search(r"(?:поставь\s+на\s+паузу|пауза\b|продолжи|музыка\s+пауза)", low):
            steps.append({"action": "media", "target": "play_pause"})
            continue
        if re.search(r"следующ\w*\s+трек", low):
            steps.append({"action": "media", "target": "next"})
            continue
        if re.search(r"предыдущ\w*\s+трек", low):
            steps.append({"action": "media", "target": "prev"})
            continue
        if re.search(r"(?:сделай\s+)?тише|убавь\s+звук", low):
            steps.append({"action": "media", "target": "volume_down", "steps": 3})
            continue
        if re.search(r"(?:сделай\s+)?громче|прибавь\s+звук", low):
            steps.append({"action": "media", "target": "volume_up", "steps": 3})
            continue
        if re.search(r"(?:выключи|убери)\s+звук|без\s+звука", low):
            steps.append({"action": "media", "target": "mute"})
            continue

        m_wait = re.match(r"^(?:подожди|жди|пауза)\s+(\d+(?:[.,]\d+)?)\s*(?:сек|с)?$", low)
        if m_wait:
            secs = float(m_wait.group(1).replace(",", "."))
            steps.append({"action": "wait", "seconds": max(0.2, min(30.0, secs))})
            continue

        m_open = re.match(r"^(?:открой|запусти|включи)\s+(.+)$", clause, re.IGNORECASE)
        if m_open:
            for item in _split_targets(m_open.group(1)):
                item_low = item.lower()
                if item_low in _URL_ALIAS_MAP:
                    steps.append({"action": "open_url", "target": _URL_ALIAS_MAP[item_low]})
                elif re.match(r"^https?://", item_low) or re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", item_low):
                    url = item if re.match(r"^https?://", item_low) else f"https://{item}"
                    steps.append({"action": "open_url", "target": url})
                else:
                    steps.append({"action": "open_app", "target": _map_app_alias(item)})
            continue

        m_min = re.match(r"^сверни\s+(.+)$", clause, re.IGNORECASE)
        if m_min:
            for item in _split_targets(m_min.group(1)):
                steps.append({"action": "minimize_app", "target": _map_app_alias(item)})
            continue

        m_max = re.match(r"^разверни\s+(.+)$", clause, re.IGNORECASE)
        if m_max:
            for item in _split_targets(m_max.group(1)):
                steps.append({"action": "maximize_app", "target": _map_app_alias(item)})
            continue

        m_close = re.match(r"^закрой\s+(.+)$", clause, re.IGNORECASE)
        if m_close:
            for item in _split_targets(m_close.group(1)):
                steps.append({"action": "close_app", "target": _map_app_alias(item)})
            continue

        m_hk = re.match(r"^(?:нажми|комбинация|хоткей)\s+(.+)$", clause, re.IGNORECASE)
        if m_hk:
            steps.append({"action": "hotkey", "target": m_hk.group(1).strip().lower()})
            continue

    normalized = [s for s in (_normalize_step(x) for x in steps) if s is not None]
    if not normalized:
        return {"ok": False, "error": "Не удалось распознать шаги. Попробуй формулировку вроде: «в доту — открой Steam и Discord, сверни браузер»."}

    final_name = (name or (triggers[0] if triggers else "") or "мой сценарий").strip().lower()
    if not triggers and final_name != "мой сценарий":
        triggers = [final_name]

    return {
        "ok": True,
        "name": final_name,
        "triggers": triggers,
        "reply": reply,
        "steps": normalized,
        "source": "local",
    }


def draft_routine_from_text(description: str, agent: Any = None) -> dict[str, Any]:
    """Generate a structured visual scenario draft from plain Russian description (AI + deterministic fallback)."""
    text = (description or "").strip()
    if not text:
        return {"ok": False, "error": "Опиши сценарий словами."}

    client = getattr(agent, "_client", None) if agent is not None else None
    if client is not None:
        prompt = (
            "Преобразуй описание пользовательского сценария Windows-ассистента в СТРОГИЙ JSON без markdown.\n"
            "Формат ответа: {\"name\": \"короткое имя\", \"triggers\": [\"фраза 1\"], \"reply\": \"ответ\", \"steps\": [...]}\n"
            "Допустимые action в steps:\n"
            "- open_app (target: brave/discord/steam/ayugram/spotify/code/...)\n"
            "- open_url (target: полный URL https://...)\n"
            "- close_app / minimize_app / maximize_app (target: имя программы)\n"
            "- close_all_apps (target: \"\")\n"
            "- media (target: play_pause|next|prev|volume_up|volume_down|mute)\n"
            "- power (target: shutdown|restart|sleep|hibernate|lock|display_off, опц. delay_seconds)\n"
            "- hotkey (target: win+d / ctrl+shift+m), wait (seconds), say (target: фраза)\n"
            f"Описание: {text}"
        )
        try:
            resp = client.models.generate_content(
                model=getattr(agent, "model", "gemini-2.5-flash"),
                contents=prompt,
            )
            raw_txt = str(getattr(resp, "text", "") or "").strip()
            raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE).strip()
            parsed = json.loads(raw_txt)
            if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
                norm_steps = [s for s in (_normalize_step(x) for x in parsed["steps"]) if s is not None]
                if norm_steps:
                    trigs = [str(t).strip().lower() for t in (parsed.get("triggers") or []) if str(t).strip()]
                    nm = str(parsed.get("name") or (trigs[0] if trigs else "мой сценарий")).strip().lower()
                    return {
                        "ok": True,
                        "name": nm,
                        "triggers": trigs,
                        "reply": str(parsed.get("reply") or "").strip(),
                        "steps": norm_steps,
                        "source": "ai",
                    }
        except Exception:
            pass

    return _parse_routine_locally(text)
