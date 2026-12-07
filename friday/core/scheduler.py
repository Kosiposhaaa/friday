"""Autonomous background Cron & Natural-Language Scheduler for Пятница."""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from collections.abc import Callable

from friday.config import PROJECT_ROOT
from friday.core.storage_utils import atomic_write_json
from friday.logger import log_event

SCHEDULER_PATH: Path = PROJECT_ROOT / "cache" / "cron_jobs.json"

_LOCK = threading.Lock()
_DELIVER_ALLOWED = {"island", "telegram", "voice", "panel"}

_WEEKDAY_MAP: dict[str, int] = {
    "воскресень": 0, "вс": 0, "sunday": 0, "sun": 0,
    "понедельник": 1, "пн": 1, "monday": 1, "mon": 1,
    "вторник": 2, "вт": 2, "tuesday": 2, "tue": 2,
    "сред": 3, "ср": 3, "wednesday": 3, "wed": 3,
    "четверг": 4, "чт": 4, "thursday": 4, "thu": 4,
    "пятниц": 5, "пт": 5, "friday": 5, "fri": 5,
    "суббот": 6, "сб": 6, "saturday": 6, "sat": 6,
}


def _parse_cron_field(field: str, min_v: int, max_v: int, is_dow: bool = False) -> set[int]:
    out: set[int] = set()
    for part in (field or "").split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty cron token in '{field}'")
        step = 1
        if "/" in token:
            base, step_s = token.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"Invalid step '{step_s}'")
        else:
            base = token

        if base == "*":
            lo, hi = min_v, max_v
        elif "-" in base:
            lo_s, hi_s = base.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
        else:
            val = int(base)
            lo = hi = (0 if is_dow and val == 7 else val)

        if is_dow and hi == 7:
            hi = 7
        if lo < min_v or hi > (7 if is_dow else max_v) or lo > hi:
            raise ValueError(f"Cron value out of range '{token}'")

        for n in range(lo, hi + 1, step):
            out.add(0 if (is_dow and n == 7) else n)
    return out


def cron_matches(expr: str, dt: datetime) -> bool:
    """Return True if 5-field cron expression matches dt (dow: 0=Sun..6=Sat)."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(f"Expected 5 cron fields, got {len(parts)}: '{expr}'")
    minutes = _parse_cron_field(parts[0], 0, 59)
    hours = _parse_cron_field(parts[1], 0, 23)
    days = _parse_cron_field(parts[2], 1, 31)
    months = _parse_cron_field(parts[3], 1, 12)
    dows = _parse_cron_field(parts[4], 0, 6, is_dow=True)

    cron_dow = (dt.weekday() + 1) % 7
    if dt.minute not in minutes or dt.hour not in hours or dt.month not in months:
        return False

    dom_star = parts[2].strip() == "*"
    dow_star = parts[4].strip() == "*"
    dom_ok = dt.day in days
    dow_ok = cron_dow in dows
    if not dom_star and not dow_star:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def _extract_hhmm(text: str, default_h: int = 9, default_m: int = 0) -> tuple[int, int]:
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", text)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    m_h = re.search(r"\bв\s+(\d{1,2})\s*(?:ч|час\w*)?\b", text)
    if m_h:
        hh = int(m_h.group(1))
        if 0 <= hh <= 23:
            return hh, 0
    return default_h, default_m


def parse_schedule_spec(spec: str, now: datetime | None = None) -> dict[str, Any]:
    """Parse 5-field cron OR Russian/English schedule text into normalized schedule spec."""
    raw = (spec or "").strip()
    if not raw:
        raise ValueError("Пустое расписание. Укажи например: 'каждое утро в 8:30', 'каждые 30 минут' или '30 8 * * *'.")

    cur = now or datetime.now()
    low = re.sub(r"\s+", " ", raw.lower()).strip()

    # 1. Explicit 5-field cron expression
    parts = raw.split()
    if len(parts) == 5:
        cron_matches(raw, cur)
        return {"kind": "cron", "cron": " ".join(parts), "label": raw}

    # 2. Intervals ("каждые 30 минут", "каждый час", "every 15m")
    if re.search(r"(?:кажд\w*\s+(?:час|60\s*мин)|every\s+hour|every\s+1h)", low):
        return {"kind": "interval", "every_minutes": 60, "label": "каждый час"}
    m_int_m = re.search(r"(?:кажд\w*|every)\s+(\d+)\s*(?:мин\w*|m\b|min\w*)", low)
    if m_int_m:
        mins = max(1, min(10080, int(m_int_m.group(1))))
        return {"kind": "interval", "every_minutes": mins, "label": f"каждые {mins} мин"}
    m_int_h = re.search(r"(?:кажд\w*|every)\s+(\d+)\s*(?:час\w*|ч\b|h\b|hour\w*)", low)
    if m_int_h:
        hrs = max(1, min(168, int(m_int_h.group(1))))
        return {"kind": "interval", "every_minutes": hrs * 60, "label": f"каждые {hrs} ч"}

    # 3. One-shot relative ("через 20 минут", "через 2 часа", "завтра в 9:00", "сегодня в 18:30")
    m_in = re.search(r"через\s+(\d+)\s*(мин\w*|час\w*|ч\b)", low)
    if m_in:
        num = max(1, int(m_in.group(1)))
        unit = m_in.group(2)
        delta = timedelta(hours=num) if unit.startswith("ч") else timedelta(minutes=num)
        target = (cur + delta).replace(second=0, microsecond=0)
        return {"kind": "once", "once_at": target.isoformat(timespec="minutes"), "label": f"один раз ({target:%d.%m %H:%M})"}

    if "завтра" in low:
        hh, mm = _extract_hhmm(low, 9, 0)
        target = (cur + timedelta(days=1)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        return {"kind": "once", "once_at": target.isoformat(timespec="minutes"), "label": f"завтра в {hh:02d}:{mm:02d}"}

    if "сегодня" in low:
        hh, mm = _extract_hhmm(low, cur.hour, cur.minute)
        target = cur.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= cur:
            target += timedelta(days=1)
        return {"kind": "once", "once_at": target.isoformat(timespec="minutes"), "label": f"сегодня в {hh:02d}:{mm:02d}"}

    m_iso = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[T\s](\d{1,2}):(\d{2})(?::\d{2})?", raw)
    if m_iso:
        dt_val = datetime.strptime(f"{m_iso.group(1)} {int(m_iso.group(2)):02d}:{int(m_iso.group(3)):02d}", "%Y-%m-%d %H:%M")
        return {"kind": "once", "once_at": dt_val.isoformat(timespec="minutes"), "label": f"разово ({dt_val:%d.%m %H:%M})"}

    # 4. Recurring natural-language cron
    hh, mm = _extract_hhmm(low, 9, 0)
    for stem, dow in _WEEKDAY_MAP.items():
        if re.search(rf"(?:кажд\w*\s+|по\s+|every\s+){re.escape(stem)}", low):
            expr = f"{mm} {hh} * * {dow}"
            return {"kind": "cron", "cron": expr, "label": raw}

    if any(w in low for w in ("по будн", "в будн", "weekdays")):
        return {"kind": "cron", "cron": f"{mm} {hh} * * 1-5", "label": f"по будням в {hh:02d}:{mm:02d}"}
    if any(w in low for w in ("по выходн", "в выходн", "weekends")):
        return {"kind": "cron", "cron": f"{mm} {hh} * * 6,0", "label": f"по выходным в {hh:02d}:{mm:02d}"}
    if any(w in low for w in ("кажд", "ежедневн", "every day", "daily")):
        return {"kind": "cron", "cron": f"{mm} {hh} * * *", "label": f"ежедневно в {hh:02d}:{mm:02d}"}

    raise ValueError(
        f"Не поняла расписание '{raw}'. Используй 'каждое утро в 8:30', 'по будням в 9:00', "
        "'каждые 30 минут', 'через 20 минут' или cron вроде '30 8 * * *'."
    )


def _normalize_deliver(deliver: list[str] | str | None) -> list[str]:
    if isinstance(deliver, str):
        parts = [p.strip().lower() for p in re.split(r"[,;\s]+", deliver) if p.strip()]
    elif isinstance(deliver, (list, tuple)):
        parts = [str(p or "").strip().lower() for p in deliver if str(p or "").strip()]
    else:
        parts = []
    clean = [p for p in dict.fromkeys(parts) if p in _DELIVER_ALLOWED]
    return clean or ["island", "telegram"]


def _load_jobs_unlocked(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or SCHEDULER_PATH
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return [j for j in raw if isinstance(j, dict)] if isinstance(raw, list) else []
    except Exception:
        return []


def _save_jobs_unlocked(jobs: list[dict[str, Any]], path: Path | None = None) -> None:
    target = path or SCHEDULER_PATH
    atomic_write_json(target, jobs)


def list_cron_jobs(path: Path | None = None) -> list[dict[str, Any]]:
    """Return all saved scheduled tasks."""
    with _LOCK:
        return [dict(j) for j in _load_jobs_unlocked(path)]


def _find_job_index(jobs: list[dict[str, Any]], job_ref: str) -> int:
    ref = (job_ref or "").strip().lower()
    if not ref:
        return -1
    for idx, j in enumerate(jobs):
        if str(j.get("id") or "").lower() == ref:
            return idx
    for idx, j in enumerate(jobs):
        if str(j.get("name") or "").strip().lower() == ref:
            return idx
    for idx, j in enumerate(jobs):
        if ref in str(j.get("name") or "").strip().lower():
            return idx
    return -1


def create_cron_job(
    name: str,
    schedule: str,
    prompt: str,
    mode: str = "agent",
    deliver: list[str] | str = "island,telegram",
    *,
    path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create and persist a scheduled cron, interval, or one-shot task."""
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        return {"status": "error", "error": "Укажи текст задачи/напоминания (prompt)."}

    try:
        parsed = parse_schedule_spec(schedule, now=now)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    clean_name = (name or "").strip() or clean_prompt[:42].strip()
    clean_mode = "notify" if str(mode or "").strip().lower() in {"notify", "direct", "text"} else "agent"
    clean_deliver = _normalize_deliver(deliver)
    cur_dt = now or datetime.now()

    job: dict[str, Any] = {
        "id": uuid.uuid4().hex[:8],
        "name": clean_name,
        "schedule_raw": (schedule or "").strip(),
        "schedule_label": parsed["label"],
        "kind": parsed["kind"],
        "cron": parsed.get("cron", ""),
        "every_minutes": int(parsed.get("every_minutes") or 0),
        "once_at": parsed.get("once_at", ""),
        "prompt": clean_prompt,
        "mode": clean_mode,
        "deliver": clean_deliver,
        "enabled": True,
        "created_at": cur_dt.isoformat(timespec="seconds"),
        "last_run_at": "",
        "last_run_slot": "",
        "last_result": "",
        "run_count": 0,
    }

    with _LOCK:
        jobs = _load_jobs_unlocked(path)
        jobs.append(job)
        _save_jobs_unlocked(jobs, path)

    return {"status": "created", "job": dict(job)}


def delete_cron_job(job_ref: str, *, path: Path | None = None) -> dict[str, Any]:
    """Delete a scheduled task by ID or name."""
    with _LOCK:
        jobs = _load_jobs_unlocked(path)
        idx = _find_job_index(jobs, job_ref)
        if idx < 0:
            return {"status": "not_found", "error": f"Задача '{job_ref}' не найдена."}
        removed = jobs.pop(idx)
        _save_jobs_unlocked(jobs, path)
    return {"status": "deleted", "id": removed.get("id"), "name": removed.get("name")}


def toggle_cron_job(
    job_ref: str,
    enabled: bool | None = None,
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """Enable, disable, or toggle a scheduled task."""
    with _LOCK:
        jobs = _load_jobs_unlocked(path)
        idx = _find_job_index(jobs, job_ref)
        if idx < 0:
            return {"status": "not_found", "error": f"Задача '{job_ref}' не найдена."}
        new_val = (not bool(jobs[idx].get("enabled", True))) if enabled is None else bool(enabled)
        jobs[idx]["enabled"] = new_val
        _save_jobs_unlocked(jobs, path)
        job_copy = dict(jobs[idx])
    return {"status": "ok", "enabled": new_val, "job": job_copy}


class CronScheduler:
    """Background tick-driven runner executing due cron jobs and delivering results."""

    def __init__(self) -> None:
        self._agent_runner: Callable[[str], str] | None = None
        self._on_deliver: Callable[[dict[str, Any], str], None] | None = None
        self._poll_sec: float = 20.0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running_jobs: set[str] = set()
        self._run_lock = threading.Lock()

    def configure(
        self,
        agent_runner: Callable[[str], str] | None = None,
        on_deliver: Callable[[dict[str, Any], str], None] | None = None,
        poll_sec: float = 20.0,
    ) -> None:
        self._agent_runner = agent_runner
        self._on_deliver = on_deliver
        self._poll_sec = max(5.0, float(poll_sec or 20.0))

    def start(
        self,
        agent_runner: Callable[[str], str] | None = None,
        on_deliver: Callable[[dict[str, Any], str], None] | None = None,
        poll_sec: float = 20.0,
    ) -> None:
        self.configure(agent_runner=agent_runner, on_deliver=on_deliver, poll_sec=poll_sec)
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            while not self._stop_event.wait(self._poll_sec):
                try:
                    self.check_and_run_due_jobs()
                except Exception as exc:
                    log_event("CRON_ERR", f"scheduler tick: {exc}")

        self._thread = threading.Thread(target=_loop, name="friday-cron-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _is_due(self, job: dict[str, Any], cur: datetime, slot_key: str) -> bool:
        if not job.get("enabled", True):
            return False
        kind = str(job.get("kind") or "cron")
        if kind == "cron":
            if job.get("last_run_slot") == slot_key:
                return False
            try:
                return cron_matches(str(job.get("cron") or ""), cur)
            except Exception:
                return False
        if kind == "interval":
            mins = max(1, int(job.get("every_minutes") or 0))
            last_iso = str(job.get("last_run_at") or "").strip()
            anchor_iso = last_iso or str(job.get("created_at") or "").strip()
            if not anchor_iso:
                return True
            try:
                anchor = datetime.fromisoformat(anchor_iso)
                return cur >= anchor + timedelta(minutes=mins)
            except Exception:
                return True
        if kind == "once":
            once_iso = str(job.get("once_at") or "").strip()
            if not once_iso:
                return False
            try:
                target = datetime.fromisoformat(once_iso)
                return cur >= target
            except Exception:
                return False
        return False

    def execute_job(
        self,
        job_id: str,
        *,
        now: datetime | None = None,
        path: Path | None = None,
    ) -> dict[str, Any]:
        """Run one job synchronously and record result + delivery."""
        with _LOCK:
            jobs = _load_jobs_unlocked(path)
            idx = _find_job_index(jobs, job_id)
            if idx < 0:
                return {"status": "not_found", "error": f"Задача '{job_id}' не найдена."}
            job = dict(jobs[idx])

        cur = now or datetime.now()
        slot_key = cur.strftime("%Y-%m-%d %H:%M")
        prompt = str(job.get("prompt") or "").strip()
        mode = str(job.get("mode") or "agent")

        with self._run_lock:
            if job["id"] in self._running_jobs:
                return {"status": "busy", "id": job["id"]}
            self._running_jobs.add(job["id"])

        try:
            if mode == "notify" or self._agent_runner is None:
                result_text = prompt
            else:
                result_text = str(self._agent_runner(prompt) or "").strip() or f"Выполнено: {job.get('name')}"
        except Exception as exc:
            result_text = f"Ошибка задачи «{job.get('name')}»: {exc}"
        finally:
            with self._run_lock:
                self._running_jobs.discard(job["id"])

        with _LOCK:
            jobs_after = _load_jobs_unlocked(path)
            j_idx = _find_job_index(jobs_after, job["id"])
            if j_idx >= 0:
                jobs_after[j_idx]["last_run_at"] = cur.isoformat(timespec="seconds")
                jobs_after[j_idx]["last_run_slot"] = slot_key
                jobs_after[j_idx]["last_result"] = result_text[:400]
                jobs_after[j_idx]["run_count"] = int(jobs_after[j_idx].get("run_count") or 0) + 1
                if jobs_after[j_idx].get("kind") == "once":
                    jobs_after[j_idx]["enabled"] = False
                _save_jobs_unlocked(jobs_after, path)
                updated_job = dict(jobs_after[j_idx])
            else:
                updated_job = job

        if self._on_deliver is not None:
            try:
                self._on_deliver(updated_job, result_text)
            except Exception as exc:
                log_event("CRON_ERR", f"deliver {job.get('id')}: {exc}")

        return {"status": "ok", "id": job["id"], "name": job.get("name"), "result": result_text}

    def check_and_run_due_jobs(
        self,
        now: datetime | None = None,
        *,
        path: Path | None = None,
    ) -> list[str]:
        """Evaluate all enabled jobs against `now` and execute any that are due."""
        cur = now or datetime.now()
        slot_key = cur.strftime("%Y-%m-%d %H:%M")
        jobs = list_cron_jobs(path=path)
        ran: list[str] = []
        for job in jobs:
            if self._is_due(job, cur, slot_key):
                res = self.execute_job(str(job["id"]), now=cur, path=path)
                if res.get("status") == "ok":
                    ran.append(str(job["id"]))
        return ran


_SCHEDULER = CronScheduler()


def start_cron_scheduler(
    agent_runner: Callable[[str], str] | None = None,
    on_deliver: Callable[[dict[str, Any], str], None] | None = None,
    poll_sec: float = 20.0,
) -> None:
    """Start the global background cron scheduler."""
    _SCHEDULER.start(agent_runner=agent_runner, on_deliver=on_deliver, poll_sec=poll_sec)


def stop_cron_scheduler() -> None:
    """Stop the global background cron scheduler."""
    _SCHEDULER.stop()


def check_and_run_due_jobs(
    now: datetime | None = None,
    *,
    path: Path | None = None,
) -> list[str]:
    """Run one due-check pass on the global scheduler (useful for tests & manual ticks)."""
    return _SCHEDULER.check_and_run_due_jobs(now=now, path=path)


def run_cron_job_now(job_ref: str, *, path: Path | None = None) -> dict[str, Any]:
    """Immediately execute a scheduled task by ID or name."""
    with _LOCK:
        jobs = _load_jobs_unlocked(path)
        idx = _find_job_index(jobs, job_ref)
        if idx < 0:
            return {"status": "not_found", "error": f"Задача '{job_ref}' не найдена."}
        jid = str(jobs[idx]["id"])
    return _SCHEDULER.execute_job(jid, path=path)
