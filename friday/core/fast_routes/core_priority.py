"""Core highest-priority fast routes: time/math, power cancel, AyuGram away, presets."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.fast_helpers import StepCallback


def route_time_math(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Instant local clock, calendar date & Russian arithmetic calculator."""
    td_ans = fr._answer_local_time_date(low_no_wake)
    if td_ans is not None:
        fr._emit(on_step, "fast_time_date", {}, {"status": "ok"}, time.perf_counter())
        return td_ans

    math_ans = fr._eval_local_russian_math(low_no_wake)
    if math_ans is not None:
        fr._emit(on_step, "fast_calculator", {}, {"status": "ok"}, time.perf_counter())
        return math_ans
    return None


def route_cancel_power(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Highest-priority shutdown/restart cancellation (before presets and 'стоп')."""
    pending_power = fr.has_pending_power_action()
    is_explicit_power_cancel = bool(
        re.fullmatch(
            r"(?:отмени(?:ть)?|отмена|убери|останови|сбрось)\s+(?:авто)?(?:таймер\s+)?(?:выключени[ея]|перезагрузк[уи])(?:\s+(?:пк|компа|компьютера|ноута))?|"
            r"не\s+(?:выключай|перезагружай)(?:\s+(?:пк|комп|компьютер|ноут))?",
            low_no_wake,
        )
    )
    is_short_power_cancel = bool(
        pending_power
        and re.fullmatch(
            r"(?:отмена|отмени(?:ть)?|отменяй|отбой|стоп|стой|не\s+надо|подожди|хватит|cancel|stop)",
            low_no_wake,
        )
    )
    if is_explicit_power_cancel or is_short_power_cancel:
        t0 = time.perf_counter()
        res = fr.cancel_shutdown()
        fr._emit(on_step, "fast_shutdown_cancel", {}, res, t0)
        act = str(res.get("canceled_action") or (pending_power.get("action") if pending_power else "") or "")
        if act == "restart":
            return "Перезагрузка отменена."
        if act == "shutdown":
            return "Выключение отменено."
        return "Отменила."
    return None


def route_ayugram_away(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Away Auto-Reply mode status / enable / disable & report."""
    if re.fullmatch(
        r"(?:сколько\s+(?:там\s+)?ответов\s+(?:на\s+)?автоответчик\w*|статус\s+автоответчик\w*|кому\s+ответил\s+автоответчик\w*|кто\s+писал\s+(?:на\s+)?автоответчик\w*)",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        t0 = time.perf_counter()
        active_away = fr.is_ayugram_away_mode()
        report = fr.peek_away_report()
        fr._emit(on_step, "fast_ayugram_away_status", {"active": active_away, "replies": len(report)}, {"status": "ok"}, t0)
        state_lbl = "включён" if active_away else "выключен"
        if not report:
            return f"Автоответчик {state_lbl}, ответов пока не было."
        who = ", ".join(dict.fromkeys(str(it.get("sender") or "контакт") for it in report))
        return f"Автоответчик {state_lbl}, ответила {len(report)} раз ({who})."

    away_on_m = re.fullmatch(
        r"(?:(?:я\s+)?(?:(?:сейчас|пока)\s+)?(?:отош[её]л|отойду|уш[её]л|ухожу|отлучусь)|"
        r"меня\s+(?:пока\s+|сейчас\s+)?нет(?:\s+на\s+месте|\s+дома)?)"
        r"(?:\s+((?:ненадолго|на\s+.+|в\s+.+|по\s+.+|до\s+.+)))?|"
        r"(?:включи|поставь|запусти)\s+(?:режим\s+)?автоответчик\w*|режим\s+автоответчик\w*",
        low_no_wake,
    )
    if away_on_m:
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        away_reason = (away_on_m.group(1) or "").strip()
        t0 = time.perf_counter()
        res = fr.set_ayugram_away_mode(True, reason=away_reason)
        fr._emit(on_step, "fast_ayugram_away", {"action": "away_mode", "enabled": True, "reason": away_reason}, res, t0)
        reason_note = f" (статус: {away_reason})" if away_reason else ""
        return (
            f"Хорошо, режим автоответчика включён{reason_note}. Если напишут VIP-контакты — пообщаюсь с ними сама "
            "с подписью «Пятница, ИИ-ассистент»."
        )

    away_off_m = re.fullmatch(
        r"(?:я\s+)?(?:уже\s+)?(?:вернулся|на\s+месте|приш[её]л|вернулась|пришла|тут|здесь)|"
        r"(?:выключи|отключи|выруби|останови)\s+(?:режим\s+)?автоответчик\w*",
        low_no_wake,
    )
    if away_off_m and (
        "автоответчик" in low_no_wake or (fr.is_plugin_enabled("ayugram") and fr.is_ayugram_away_mode())
    ):
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        t0 = time.perf_counter()
        res = fr.set_ayugram_away_mode(False)
        report = fr.pop_away_report()
        fr._emit(
            on_step,
            "fast_ayugram_away",
            {"action": "away_mode", "enabled": False, "replies": len(report)},
            res,
            t0,
        )
        if not report:
            return "С возвращением! Автоответчик выключила — пока тебя не было, VIP-контакты не писали."
        summary_lines = [
            f"{item['sender']} написал(а): «{str(item.get('incoming') or '')[:60]}» → "
            f"я ответила: «{str(item.get('reply') or '').splitlines()[0][:70]}»"
            for item in report[:5]
        ]
        if len(report) > 5:
            summary_lines.append(f"И ещё {len(report) - 5} сообщений.")
        return "С возвращением! Автоответчик выключила. Пока тебя не было:\n" + "\n".join(summary_lines)

    return None


def route_dismiss_and_presets(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Quick dismissal («спасибо») and user-defined local intent presets/routines."""
    if re.fullmatch(
        r"(?:спасибо(?:\s+вс[её])?|вс[её]\s+спасибо|вс[её][,\s]+хватит|окей\s+вс[её]|ок\s+вс[её]|ладно\s+вс[её])",
        low_no_wake,
    ):
        return "Пожалуйста."

    matched_preset = fr.match_routine_by_intent(low_no_wake)
    if matched_preset:
        t0 = time.perf_counter()
        res = fr.execute_user_routine(matched_preset)
        fr._emit(on_step, "fast_routine", {"name": matched_preset}, res, t0)
        custom_reply = str(res.get("reply") or "").strip()
        if custom_reply:
            return custom_reply
        return f"Пресет «{matched_preset}» выполнен ({res.get('executed', 0)} шагов)."

    return None
