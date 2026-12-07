"""VS Code project launcher, quick Git status, port killer, timers, reminders & PC shutdown."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from collections.abc import Callable

import psutil

from friday.config import PROJECT_ROOT, get_projects_dir
from friday.tools.pc_controls import cancel_pending_power_action

_PROTECTED_PORTS: set[int] = {1080, 18765, 18766, 18767}

_PROJECT_ALIASES: dict[str, str] = {
    "пятница": PROJECT_ROOT.name,
    "пятницу": PROJECT_ROOT.name,
    "friday": PROJECT_ROOT.name,
}


def resolve_project_dir(name_or_path: str = "") -> Path | None:
    """Resolve a project directory by explicit path or fuzzy match inside configured projects dir."""
    raw = (name_or_path or "").strip().strip("\"'")
    if not raw:
        return PROJECT_ROOT if PROJECT_ROOT.is_dir() else None

    cand = Path(raw).expanduser()
    if cand.is_dir():
        return cand.resolve()

    low = _PROJECT_ALIASES.get(raw.lower(), raw.lower())
    projects_root = get_projects_dir()
    if projects_root.is_dir():
        dirs = [d for d in projects_root.iterdir() if d.is_dir() and not d.name.startswith(".")]
        for d in dirs:
            if d.name.lower() == low:
                return d.resolve()
        for d in dirs:
            if low in d.name.lower():
                return d.resolve()
    return None


def _list_project_names() -> list[str]:
    projects_root = get_projects_dir()
    if not projects_root.is_dir():
        return []
    return sorted(
        d.name for d in projects_root.iterdir() if d.is_dir() and not d.name.startswith(".")
    )


def _find_vscode_cli() -> str | None:
    found = shutil.which("code") or shutil.which("code.cmd")
    if found and os.path.isfile(found):
        return found
    for env_key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.getenv(env_key, "")
        if not base:
            continue
        for cand in (
            Path(base) / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd",
            Path(base) / "Microsoft VS Code" / "bin" / "code.cmd",
        ):
            if cand.is_file():
                return str(cand)
    return None


def open_vscode_project(project: str = "") -> dict[str, Any]:
    """Open a project directory in VS Code natively via CLI (zero mouse/focus hacks)."""
    target = resolve_project_dir(project)
    if target is None:
        return {
            "status": "not_found",
            "query": project,
            "available_projects": _list_project_names()[:20],
            "error": f"Проект '{project}' не найден в {get_projects_dir()}.",
        }

    cli = _find_vscode_cli()
    if not cli:
        return {"status": "error", "error": "Не найден CLI VS Code (code.cmd)."}

    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [cli, str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        return {
            "status": "ok",
            "project": target.name,
            "path": str(target),
        }
    except Exception as exc:
        return {"status": "error", "path": str(target), "error": str(exc)}


def git_status_quick(project: str = "") -> dict[str, Any]:
    """Return short `git status -sb` and recent 3 commits for a project."""
    target = resolve_project_dir(project)
    if target is None:
        return {
            "status": "not_found",
            "available_projects": _list_project_names()[:20],
            "error": f"Проект '{project}' не найден.",
        }
    if not (target / ".git").exists():
        return {"status": "not_git_repo", "project": target.name, "path": str(target)}

    try:
        st_proc = subprocess.run(
            ["git", "-C", str(target), "status", "-sb"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        log_proc = subprocess.run(
            ["git", "-C", str(target), "log", "-n", "3", "--oneline"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
        )
        lines = [ln for ln in (st_proc.stdout or "").splitlines() if ln.strip()]
        branch = lines[0].removeprefix("## ").strip() if lines else ""
        changed = lines[1:] if len(lines) > 1 else []
        commits = [ln.strip() for ln in (log_proc.stdout or "").splitlines() if ln.strip()]
        return {
            "status": "ok",
            "project": target.name,
            "path": str(target),
            "branch": branch,
            "changed_count": len(changed),
            "changed_files": changed[:15],
            "recent_commits": commits,
        }
    except Exception as exc:
        return {"status": "error", "path": str(target), "error": str(exc)}


def inspect_port(port: int) -> dict[str, Any]:
    """Return processes currently listening or connected on a TCP/UDP port."""
    try:
        p = int(port)
    except (TypeError, ValueError):
        return {"status": "error", "error": f"Некорректный порт: {port}"}
    if p <= 0 or p > 65535:
        return {"status": "error", "error": f"Порт вне диапазона: {p}"}

    found: dict[int, dict[str, Any]] = {}
    for conn in psutil.net_connections(kind="inet"):
        laddr = conn.laddr
        if not laddr or getattr(laddr, "port", None) != p:
            continue
        pid = conn.pid
        if not pid or pid in found:
            continue
        name = ""
        cmdline = ""
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            cmdline = " ".join(proc.cmdline()[:4])[:120]
        except Exception:
            pass
        found[pid] = {
            "pid": pid,
            "name": name or f"pid:{pid}",
            "status": str(conn.status),
            "cmd": cmdline,
        }
    items = list(found.values())
    return {
        "status": "ok",
        "port": p,
        "protected": p in _PROTECTED_PORTS,
        "count": len(items),
        "processes": items,
    }


def kill_port_process(port: int) -> dict[str, Any]:
    """Terminate process(es) bound to a local port, protecting critical assistant/proxy ports."""
    info = inspect_port(port)
    if info.get("status") != "ok":
        return info
    p = int(info["port"])
    if p in _PROTECTED_PORTS:
        return {
            "status": "blocked",
            "port": p,
            "error": f"Порт {p} защищён (прокси или мост Пятницы) — не завершаю.",
        }
    procs = info.get("processes") or []
    if not procs:
        return {"status": "empty", "port": p, "message": f"На порту {p} сейчас ничего не запущено."}

    killed: list[dict[str, Any]] = []
    errors: list[str] = []
    for item in procs:
        pid = int(item["pid"])
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=2.5)
            except psutil.TimeoutExpired:
                proc.kill()
            killed.append({"pid": pid, "name": item["name"]})
        except Exception as exc:
            errors.append(f"{item['name']} ({pid}): {exc}")

    return {
        "status": "ok" if killed else "error",
        "port": p,
        "killed": killed,
        "errors": errors,
    }


class TimerManager:
    """Thread-safe in-memory voice timers and reminders with callback announcement."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timers: dict[str, dict[str, Any]] = {}
        self._notify_cb: Callable[[str], None] | None = None

    def set_notify_callback(self, cb: Callable[[str], None] | None) -> None:
        with self._lock:
            self._notify_cb = cb

    def emit_notification(self, text: str) -> None:
        with self._lock:
            cb = self._notify_cb
        if cb is not None:
            try:
                cb(text)
            except Exception:
                pass

    def set_reminder(self, seconds: int, message: str = "Таймер истёк.") -> dict[str, Any]:
        secs = max(1, min(86400, int(seconds)))
        clean_msg = (message or "Таймер истёк.").strip() or "Таймер истёк."
        tid = uuid.uuid4().hex[:6]
        fires_at = time.time() + secs

        def _on_fire() -> None:
            with self._lock:
                self._timers.pop(tid, None)
                cb = self._notify_cb
            if cb is not None:
                try:
                    cb(f"Напоминание: {clean_msg}")
                except Exception:
                    pass

        tmr = threading.Timer(secs, _on_fire)
        tmr.daemon = True
        with self._lock:
            self._timers[tid] = {
                "id": tid,
                "message": clean_msg,
                "seconds": secs,
                "fires_at": fires_at,
                "timer": tmr,
            }
        tmr.start()
        return {
            "status": "ok",
            "id": tid,
            "seconds": secs,
            "message": clean_msg,
            "fires_at": time.strftime("%H:%M:%S", time.localtime(fires_at)),
        }

    def list_timers(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            items = [
                {
                    "id": tid,
                    "message": entry["message"],
                    "remaining_sec": max(0, int(round(entry["fires_at"] - now))),
                    "fires_at": time.strftime("%H:%M:%S", time.localtime(entry["fires_at"])),
                }
                for tid, entry in self._timers.items()
            ]
        return {"status": "ok", "count": len(items), "timers": items}

    def cancel_timers(self, timer_id: str = "") -> dict[str, Any]:
        target_id = (timer_id or "").strip()
        low = target_id.lower()
        canceled = 0
        with self._lock:
            if not target_id or low in {"all", "все", "всё", "*"}:
                for entry in self._timers.values():
                    entry["timer"].cancel()
                    canceled += 1
                self._timers.clear()
            elif target_id in self._timers:
                entry = self._timers.pop(target_id)
                entry["timer"].cancel()
                canceled = 1
            else:
                matched_keys = [
                    tid
                    for tid, entry in self._timers.items()
                    if low in str(entry.get("message") or "").lower()
                ]
                for tid in matched_keys:
                    entry = self._timers.pop(tid, None)
                    if entry:
                        entry["timer"].cancel()
                        canceled += 1
        return {"status": "ok", "canceled": canceled}


_TIMER_MGR = TimerManager()


def set_timer_notify_callback(cb: Callable[[str], None] | None) -> None:
    _TIMER_MGR.set_notify_callback(cb)


def set_reminder(seconds: int, message: str = "Таймер истёк.") -> dict[str, Any]:
    return _TIMER_MGR.set_reminder(seconds=seconds, message=message)


def list_timers() -> dict[str, Any]:
    return _TIMER_MGR.list_timers()


def cancel_timers(timer_id: str = "") -> dict[str, Any]:
    return _TIMER_MGR.cancel_timers(timer_id=timer_id)


def watch_process_exit(process_name: str, label: str = "") -> dict[str, Any]:
    """Watch running process(es) by name/cmdline and notify when all matching PIDs exit."""
    raw = (process_name or "").strip().strip("\"'")
    query = raw.lower().removesuffix(".exe").strip()
    if not query:
        return {"status": "error", "error": "Укажи имя процесса или скрипта."}

    skip_pids = {os.getpid(), os.getppid()}
    matched_pids: list[int] = []
    matched_names: list[str] = []
    runners = {"python", "python3", "pythonw", "node", "powershell", "pwsh", "cmd"}

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or 0)
            if not pid or pid in skip_pids:
                continue
            pname = str(proc.info.get("name") or "").strip()
            stem = pname.lower().removesuffix(".exe")
            cmdline = " ".join(str(x) for x in (proc.info.get("cmdline") or [])[:4]).lower()
            hit = (query in stem) or (stem in runners and query in cmdline) or (len(query) >= 4 and query in cmdline)
            if hit:
                matched_pids.append(pid)
                if pname and pname not in matched_names:
                    matched_names.append(pname)
        except Exception:
            continue

    if not matched_pids:
        return {
            "status": "not_found",
            "process": raw,
            "error": f"Процесс «{raw}» сейчас не запущен.",
        }

    display = (label or "").strip() or (matched_names[0] if len(matched_names) == 1 else raw)
    target_pids = list(matched_pids)

    def _watcher() -> None:
        while True:
            time.sleep(2.0)
            alive = False
            for pid in target_pids:
                try:
                    if psutil.pid_exists(pid):
                        p = psutil.Process(pid)
                        if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                            alive = True
                            break
                except Exception:
                    continue
            if not alive:
                _TIMER_MGR.emit_notification(f"Процесс {display} завершился.")
                return

    threading.Thread(target=_watcher, name="friday-proc-watch", daemon=True).start()
    return {
        "status": "ok",
        "process": display,
        "pids": target_pids[:10],
        "count": len(target_pids),
    }


def schedule_shutdown(minutes: int) -> dict[str, Any]:
    """Schedule Windows shutdown after N minutes (1..720) via native `shutdown /s /t`."""
    mins = max(1, min(720, int(minutes)))
    secs = mins * 60
    proc = subprocess.run(
        ["shutdown", "/s", "/t", str(secs)],
        capture_output=True,
        text=True,
        timeout=5,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return {
            "status": "error",
            "returncode": proc.returncode,
            "error": (proc.stderr or proc.stdout or "Не удалось запланировать выключение.").strip(),
        }
    return {
        "status": "ok",
        "minutes": mins,
        "seconds": secs,
        "shutdown_at": time.strftime("%H:%M", time.localtime(time.time() + secs)),
    }


def cancel_shutdown() -> dict[str, Any]:
    """Abort any pending local or Windows scheduled shutdown/restart."""
    local_res = cancel_pending_power_action(run_os_abort=False)
    proc = subprocess.run(
        ["shutdown", "/a"],
        capture_output=True,
        text=True,
        timeout=5,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    had_local = bool(local_res.get("had_pending"))
    if had_local or proc.returncode == 0:
        return {
            "status": "ok",
            "canceled_action": local_res.get("canceled_action") or "shutdown",
            "returncode": proc.returncode,
            "message": "Отмена выключения выполнена.",
        }
    return {
        "status": "info",
        "canceled_action": "",
        "returncode": proc.returncode,
        "message": (proc.stdout or proc.stderr or "Активного выключения не найдено.").strip(),
    }
