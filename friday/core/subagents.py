"""Managed background subagent pool with Free-Tier / Paid-Key concurrency control."""

from __future__ import annotations

from collections import deque
import re
import threading
import time
import uuid
from typing import Any
from collections.abc import Callable

from friday.config import get_max_steps, get_max_subagents
from friday.logger import log_event

_LOCAL = threading.local()
_DELIVER_ALLOWED = {"chat", "island", "telegram", "voice", "panel", "call"}


def is_inside_subagent() -> bool:
    """Return True when executing inside a delegated background subagent thread."""
    return bool(getattr(_LOCAL, "in_subagent", False))


def _normalize_deliver(deliver: list[str] | str | None) -> list[str]:
    if isinstance(deliver, str):
        parts = [p.strip().lower() for p in re.split(r"[,;\s]+", deliver) if p.strip()]
    elif isinstance(deliver, (list, tuple)):
        parts = [str(p or "").strip().lower() for p in deliver if str(p or "").strip()]
    else:
        parts = []
    clean = [p for p in dict.fromkeys(parts) if p in _DELIVER_ALLOWED]
    return clean or ["island", "telegram"]


class SubagentManager:
    """Thread-safe FIFO queue + worker pool enforcing max parallel subagents (1..6)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._order: deque[str] = deque(maxlen=25)
        self._queue: deque[str] = deque()
        self._running_ids: set[str] = set()
        self._cancelled_ids: set[str] = set()
        self._active_workers: dict[str, Any] = {}
        self._worker_overrides: dict[str, Any] = {}
        self._rr_seq: int = 0
        self._worker_factory: Callable[[dict[str, Any], int], Any] | None = None
        self._on_deliver: Callable[[dict[str, Any]], None] | None = None

    def configure(
        self,
        worker_factory: Callable[[dict[str, Any], int], Any] | None = None,
        on_deliver: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        with self._lock:
            self._worker_factory = worker_factory
            self._on_deliver = on_deliver

    def _public_task(self, t: dict[str, Any]) -> dict[str, Any]:
        out = {
            "id": t["id"],
            "title": t["title"],
            "goal": t["goal"],
            "deliver": list(t["deliver"]),
            "status": t["status"],
            "created_at": t["created_at"],
            "started_at": t["started_at"],
            "finished_at": t["finished_at"],
            "elapsed_ms": t["elapsed_ms"],
            "result": t["result"],
            "error": t["error"],
            "key_offset": t["key_offset"],
        }
        if t.get("backend"):
            out["backend"] = t["backend"]
        if t.get("workdir"):
            out["workdir"] = t["workdir"]
        return out

    def spawn(
        self,
        goal: str,
        title: str = "",
        deliver: list[str] | str = "island,telegram",
        worker_override: Any = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if is_inside_subagent():
            return {
                "status": "error",
                "error": "Субагент не может запускать других субагентов.",
            }

        clean_goal = (goal or "").strip()
        if not clean_goal:
            return {"status": "error", "error": "Укажи задачу (goal) для фонового субагента."}

        clean_title = (title or "").strip() or clean_goal[:48].strip()
        clean_deliver = _normalize_deliver(deliver)
        task_id = f"bg_{uuid.uuid4().hex[:6]}"

        with self._lock:
            # Trim stale completed tasks beyond deque maxlen
            if len(self._order) == self._order.maxlen:
                evict_id = self._order[0]
                if evict_id not in self._running_ids and evict_id not in self._queue:
                    self._tasks.pop(evict_id, None)

            key_offset = self._rr_seq
            self._rr_seq += 1
            task = {
                "id": task_id,
                "title": clean_title,
                "goal": clean_goal,
                "deliver": clean_deliver,
                "status": "queued",
                "created_at": time.strftime("%H:%M:%S"),
                "started_at": "",
                "finished_at": "",
                "elapsed_ms": 0.0,
                "result": "",
                "error": "",
                "key_offset": key_offset,
            }
            if isinstance(meta, dict):
                if meta.get("backend"):
                    task["backend"] = str(meta["backend"])
                if meta.get("workdir"):
                    task["workdir"] = str(meta["workdir"])
            if worker_override is not None:
                self._worker_overrides[task_id] = worker_override
            self._tasks[task_id] = task
            self._order.append(task_id)
            self._queue.append(task_id)
            self._pump_queue_locked()
            cur_status = task["status"]
            q_pos = (list(self._queue).index(task_id) + 1) if task_id in self._queue else 0
            max_par = get_max_subagents()

        return {
            "status": cur_status,
            "task_id": task_id,
            "title": clean_title,
            "max_parallel": max_par,
            "queue_position": q_pos,
            "note": (
                f"Задача «{clean_title}» запущена в фоне (ID: {task_id})."
                if cur_status == "running"
                else f"Задача «{clean_title}» поставлена в очередь #{q_pos} (лимит потоков: {max_par})."
            ),
        }

    def _pump_queue_locked(self) -> None:
        limit = max(1, get_max_subagents())
        while len(self._running_ids) < limit and self._queue:
            tid = self._queue.popleft()
            task = self._tasks.get(tid)
            if not task or tid in self._cancelled_ids:
                continue
            task["status"] = "running"
            task["started_at"] = time.strftime("%H:%M:%S")
            self._running_ids.add(tid)
            th = threading.Thread(
                target=self._run_worker,
                args=(tid,),
                name=f"friday-subagent-{tid}",
                daemon=True,
            )
            th.start()

    def _run_worker(self, task_id: str) -> None:
        _LOCAL.in_subagent = True
        t0 = time.perf_counter()
        worker: Any = None
        deliver_cb: Callable[[dict[str, Any]], None] | None = None
        snapshot: dict[str, Any] | None = None

        try:
            with self._lock:
                task = self._tasks.get(task_id)
                if not task:
                    return
                override = self._worker_overrides.pop(task_id, None)
                factory = self._worker_factory
                deliver_cb = self._on_deliver
                key_offset = int(task.get("key_offset") or 0)
                goal = str(task.get("goal") or "")

            if task_id in self._cancelled_ids:
                raise RuntimeError("__cancelled__")

            if override is not None:
                worker = override
            elif factory is None:
                from friday.core.agent import FridayAgent

                worker = FridayAgent(persist_history=False, key_offset=key_offset)
            else:
                worker = factory(dict(task), key_offset)

            with self._lock:
                self._active_workers[task_id] = worker

            if hasattr(worker, "ask") and callable(worker.ask):
                steps_cap = min(10, max(4, get_max_steps()))
                reply_txt = str(worker.ask(goal, max_steps=steps_cap) or "").strip()
            elif callable(worker):
                reply_txt = str(worker(goal) or "").strip()
            else:
                raise TypeError("Worker factory must return callable or agent with .ask()")

            cancelled = (task_id in self._cancelled_ids) or bool(getattr(worker, "is_cancelled", False))
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            with self._lock:
                self._active_workers.pop(task_id, None)
                self._running_ids.discard(task_id)
                t_rec = self._tasks.get(task_id)
                if t_rec is not None:
                    t_rec["finished_at"] = time.strftime("%H:%M:%S")
                    t_rec["elapsed_ms"] = elapsed_ms
                    if cancelled:
                        t_rec["status"] = "cancelled"
                    else:
                        t_rec["status"] = "done"
                        t_rec["result"] = reply_txt[:3000]
                        snapshot = self._public_task(t_rec)
                self._pump_queue_locked()
        except Exception as exc:
            is_canc = str(exc) == "__cancelled__" or (task_id in self._cancelled_ids)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            with self._lock:
                self._active_workers.pop(task_id, None)
                self._running_ids.discard(task_id)
                t_rec = self._tasks.get(task_id)
                if t_rec is not None:
                    t_rec["finished_at"] = time.strftime("%H:%M:%S")
                    t_rec["elapsed_ms"] = elapsed_ms
                    if is_canc:
                        t_rec["status"] = "cancelled"
                    else:
                        t_rec["status"] = "error"
                        t_rec["error"] = str(exc)[:400]
                        snapshot = self._public_task(t_rec)
                self._pump_queue_locked()
        finally:
            _LOCAL.in_subagent = False

        if snapshot is not None and deliver_cb is not None:
            try:
                deliver_cb(snapshot)
            except Exception as exc:
                log_event("SUBAGENT_ERR", f"deliver {task_id}: {exc}")

    def list_tasks(self, include_finished: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for tid in reversed(self._order):
                t = self._tasks.get(tid)
                if not t:
                    continue
                if not include_finished and t["status"] not in {"queued", "running"}:
                    continue
                out.append(self._public_task(t))
            return out

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            t = self._tasks.get((task_id or "").strip())
            if not t:
                return {"status": "not_found", "error": f"Задача '{task_id}' не найдена."}
            return self._public_task(t)

    def cancel(self, task_ref: str) -> dict[str, Any]:
        ref = (task_ref or "").strip().lower()
        if not ref:
            return {"status": "not_found", "error": "Укажи ID или название задачи."}

        with self._lock:
            target: dict[str, Any] | None = None
            for tid in reversed(self._order):
                t = self._tasks.get(tid)
                if not t:
                    continue
                if tid.lower() == ref or t["title"].lower() == ref or ref in t["title"].lower():
                    target = t
                    break
            if target is None:
                return {"status": "not_found", "error": f"Задача '{task_ref}' не найдена."}

            tid = target["id"]
            self._cancelled_ids.add(tid)
            if tid in self._queue:
                self._queue = deque(x for x in self._queue if x != tid)
                self._worker_overrides.pop(tid, None)
                target["status"] = "cancelled"
                target["finished_at"] = time.strftime("%H:%M:%S")
                return {"status": "cancelled", "task": self._public_task(target)}

            worker = self._active_workers.get(tid)
            if worker is not None and hasattr(worker, "cancel"):
                try:
                    worker.cancel()
                except Exception:
                    pass
            return {"status": "cancelling", "task": self._public_task(target)}

    def stop_all(self) -> None:
        with self._lock:
            for tid in list(self._queue):
                t = self._tasks.get(tid)
                if t:
                    t["status"] = "cancelled"
                    t["finished_at"] = time.strftime("%H:%M:%S")
            self._queue.clear()
            self._worker_overrides.clear()
            for tid, worker in list(self._active_workers.items()):
                self._cancelled_ids.add(tid)
                if hasattr(worker, "cancel"):
                    try:
                        worker.cancel()
                    except Exception:
                        pass


_SUBAGENT_MGR = SubagentManager()


def configure_subagents(
    worker_factory: Callable[[dict[str, Any], int], Any] | None = None,
    on_deliver: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Configure background subagent factory and completion delivery callback."""
    _SUBAGENT_MGR.configure(worker_factory=worker_factory, on_deliver=on_deliver)


def spawn_subagent(
    goal: str,
    title: str = "",
    deliver: list[str] | str = "island,telegram",
    worker_override: Any = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Queue or launch a background subagent task."""
    return _SUBAGENT_MGR.spawn(
        goal=goal,
        title=title,
        deliver=deliver,
        worker_override=worker_override,
        meta=meta,
    )


def list_subagents(include_finished: bool = True) -> list[dict[str, Any]]:
    """Return active and recent background subagent tasks."""
    return _SUBAGENT_MGR.list_tasks(include_finished=include_finished)


def get_subagent_status(task_id: str) -> dict[str, Any]:
    """Return status snapshot for a single background subagent task."""
    return _SUBAGENT_MGR.get_task(task_id)


def cancel_subagent(task_ref: str) -> dict[str, Any]:
    """Cancel a queued or running background subagent task by ID or title."""
    return _SUBAGENT_MGR.cancel(task_ref)


def stop_subagents() -> None:
    """Cancel all queued and running subagent workers on application shutdown."""
    _SUBAGENT_MGR.stop_all()
