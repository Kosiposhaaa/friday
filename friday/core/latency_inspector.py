"""Live Latency Inspector («Рентген мозга»): per-turn VAD->STT->Router/LLM->Tool->TTS timeline & route reasons."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import statistics
import threading
import time
from typing import Any
import uuid

from friday.core.event_bus import TOPIC_LATENCY_TRACE, emit

STAGE_ORDER: tuple[str, ...] = ("vad", "stt", "router", "llm", "tool", "tts")


def _clean_text(text: str, limit: int = 120) -> str:
    return " ".join((text or "").split()).strip()[:limit]


@dataclass
class _ActiveTrace:
    id: str
    ts: float
    t0_mono: float
    source: str
    query: str
    route: str = ""
    model: str = ""
    reason: str = ""
    status: str = "in_progress"
    stages: list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None


class LatencyInspector:
    """Thread-safe ring buffer of per-turn latency timelines and routing decisions."""

    def __init__(self, max_traces: int = 40) -> None:
        self._lock = threading.Lock()
        self._max_traces = max(1, int(max_traces))
        self._active: dict[str, Any] | None = None
        self._traces: deque[dict[str, Any]] = deque(maxlen=self._max_traces)

    def begin_turn(
        self,
        source: str = "agent",
        query: str = "",
        vad_ms: float = 0.0,
    ) -> str:
        """Start tracking a new turn and return its trace id."""
        turn_id = uuid.uuid4().hex[:8]
        now_t = time.time()
        now_m = time.perf_counter()
        stages: list[dict[str, Any]] = []
        vad_val = round(max(0.0, float(vad_ms or 0.0)), 1)
        if vad_val > 0.0:
            stages.append({
                "stage": "vad",
                "label": "VAD",
                "start_ms": 0.0,
                "duration_ms": vad_val,
                "detail": "захват речи",
            })
        with self._lock:
            self._active = {
                "id": turn_id,
                "ts": now_t,
                "t0_mono": now_m,
                "source": str(source or "agent").strip() or "agent",
                "query": _clean_text(query, 120),
                "route": "",
                "model": "",
                "reason": "",
                "status": "in_progress",
                "stages": stages,
                "tools": [],
            }
        return turn_id

    def begin_turn_if_needed(
        self,
        source: str = "agent",
        query: str = "",
    ) -> tuple[str, bool]:
        """Join an existing in-flight turn or create a new one; returns (turn_id, is_owner)."""
        with self._lock:
            if self._active is not None:
                if query and not self._active.get("query"):
                    self._active["query"] = _clean_text(query, 120)
                return str(self._active["id"]), False
        tid = self.begin_turn(source=source, query=query)
        return tid, True

    def update_query(self, query: str, *, turn_id: str = "") -> None:
        clean = _clean_text(query, 120)
        if not clean:
            return
        with self._lock:
            act = self._active
            if act is None or (turn_id and act["id"] != turn_id):
                return
            act["query"] = clean

    def record_stage(
        self,
        stage: str,
        duration_ms: float,
        *,
        label: str = "",
        detail: str = "",
        turn_id: str = "",
    ) -> None:
        norm = (stage or "").strip().lower()
        if norm not in STAGE_ORDER:
            norm = "router"
        dur = round(max(0.0, float(duration_ms or 0.0)), 1)
        with self._lock:
            act = self._active
            if act is None or (turn_id and act["id"] != turn_id):
                return
            start_ms = round(max(0.0, (time.perf_counter() - float(act["t0_mono"])) * 1000.0 - dur), 1)
            act["stages"].append({
                "stage": norm,
                "label": str(label or norm.upper())[:48],
                "start_ms": start_ms,
                "duration_ms": dur,
                "detail": _clean_text(detail, 120),
            })

    def set_route(
        self,
        route: str,
        *,
        model: str = "",
        reason: str = "",
        turn_id: str = "",
    ) -> None:
        with self._lock:
            act = self._active
            if act is None or (turn_id and act["id"] != turn_id):
                return
            if route:
                act["route"] = str(route).strip()
            if model:
                act["model"] = str(model).strip()
            if reason:
                act["reason"] = _clean_text(reason, 180)

    def record_tool(
        self,
        name: str,
        elapsed_ms: float,
        *,
        ok: bool = True,
        detail: str = "",
        turn_id: str = "",
    ) -> None:
        dur = round(max(0.0, float(elapsed_ms or 0.0)), 1)
        t_name = str(name or "tool").strip()[:48]
        t_detail = _clean_text(detail, 80)
        with self._lock:
            act = self._active
            if act is None or (turn_id and act["id"] != turn_id):
                return
            act["tools"].append({
                "name": t_name,
                "elapsed_ms": dur,
                "ok": bool(ok),
                "detail": t_detail,
            })
            start_ms = round(max(0.0, (time.perf_counter() - float(act["t0_mono"])) * 1000.0 - dur), 1)
            act["stages"].append({
                "stage": "tool",
                "label": t_name,
                "start_ms": start_ms,
                "duration_ms": dur,
                "detail": t_detail or ("ok" if ok else "error"),
            })

    @staticmethod
    def _recompute_totals(rec: dict[str, Any]) -> None:
        totals = {s: 0.0 for s in STAGE_ORDER}
        for st in rec.get("stages") or []:
            k = str(st.get("stage") or "")
            if k in totals:
                totals[k] = round(totals[k] + float(st.get("duration_ms") or 0.0), 1)
        rec["stage_totals_ms"] = totals
        rec["total_with_tts_ms"] = round(float(rec.get("total_ms") or 0.0) + totals["tts"], 1)

    def record_tts(
        self,
        duration_ms: float,
        *,
        engine: str = "",
        cached: bool = False,
        detail: str = "",
        turn_id: str = "",
    ) -> None:
        """Attach TTS latency either to the active trace or to the latest completed trace (< 15s)."""
        dur = round(max(0.0, float(duration_ms or 0.0)), 1)
        lbl = f"{engine} (кэш)" if (engine and cached) else (engine or "TTS")
        tts_entry = {
            "stage": "tts",
            "label": str(lbl)[:48],
            "duration_ms": dur,
            "detail": _clean_text(detail or ("cached" if cached else "stream"), 120),
        }
        with self._lock:
            act = self._active
            if act is not None and (not turn_id or act["id"] == turn_id):
                start_ms = round(max(0.0, (time.perf_counter() - float(act["t0_mono"])) * 1000.0 - dur), 1)
                act["stages"].append({**tts_entry, "start_ms": start_ms})
                return

            if not self._traces:
                return
            latest = self._traces[-1]
            if turn_id and latest.get("id") != turn_id:
                return
            if (time.time() - float(latest.get("ts") or 0.0)) > 15.0:
                return
            has_tts = any(st.get("stage") == "tts" for st in (latest.get("stages") or []))
            if has_tts:
                return
            start_ms = float(latest.get("total_ms") or 0.0)
            latest["stages"].append({**tts_entry, "start_ms": start_ms})
            self._recompute_totals(latest)

    def finish_turn(
        self,
        *,
        status: str = "ok",
        model: str = "",
        turn_id: str = "",
    ) -> dict[str, Any] | None:
        """Finalize active trace, store in history ring buffer, and emit latency.trace event."""
        with self._lock:
            act = self._active
            if act is None:
                return None
            if turn_id and act["id"] != turn_id:
                return None
            self._active = None
            total_ms = round(max(0.0, (time.perf_counter() - float(act["t0_mono"])) * 1000.0), 1)
            final_model = str(model or act.get("model") or "").strip()
            final_route = str(act.get("route") or "direct").strip()
            final_reason = str(act.get("reason") or "").strip()
            if not final_reason:
                final_reason = f"маршрут {final_route}"
            rec: dict[str, Any] = {
                "id": act["id"],
                "ts": act["ts"],
                "source": act["source"],
                "query": act["query"],
                "route": final_route,
                "model": final_model,
                "reason": final_reason,
                "status": str(status or "ok"),
                "total_ms": total_ms,
                "stages": list(act["stages"]),
                "tools": list(act["tools"]),
            }
            self._recompute_totals(rec)
            self._traces.append(rec)
            out = dict(rec)

        emit(TOPIC_LATENCY_TRACE, out, source="latency_inspector")
        return out

    def get_snapshot(self, limit: int = 20) -> dict[str, Any]:
        """Return newest-first traces and aggregate latency KPIs."""
        lim = max(1, min(40, int(limit or 20)))
        with self._lock:
            all_traces = list(self._traces)
        newest_first = list(reversed(all_traces))[:lim]

        cnt = len(all_traces)
        if cnt > 0:
            totals = [float(t.get("total_ms") or 0.0) for t in all_traces]
            avg_total = round(sum(totals) / cnt, 1)
            p50_total = round(float(statistics.median(totals)), 1)
            fast_cnt = sum(1 for t in all_traces if t.get("route") == "fast_path")
            fast_pct = round((fast_cnt / cnt) * 100.0, 1)
            avg_by_stage: dict[str, float] = {}
            for s in STAGE_ORDER:
                vals = [
                    float((t.get("stage_totals_ms") or {}).get(s) or 0.0)
                    for t in all_traces
                    if float((t.get("stage_totals_ms") or {}).get(s) or 0.0) > 0.0
                ]
                avg_by_stage[s] = round(sum(vals) / len(vals), 1) if vals else 0.0
            last = all_traces[-1]
            last_route = str(last.get("route") or "")
            last_model = str(last.get("model") or "")
            last_reason = str(last.get("reason") or "")
        else:
            avg_total = 0.0
            p50_total = 0.0
            fast_pct = 0.0
            avg_by_stage = {s: 0.0 for s in STAGE_ORDER}
            last_route = ""
            last_model = ""
            last_reason = ""

        return {
            "ok": True,
            "traces": newest_first,
            "summary": {
                "count": cnt,
                "avg_total_ms": avg_total,
                "p50_total_ms": p50_total,
                "fast_path_pct": fast_pct,
                "avg_by_stage": avg_by_stage,
                "last_route": last_route,
                "last_model": last_model,
                "last_reason": last_reason,
            },
        }

    def clear(self) -> None:
        with self._lock:
            self._active = None
            self._traces.clear()


_INSPECTOR = LatencyInspector()


def get_latency_inspector() -> LatencyInspector:
    return _INSPECTOR


def begin_latency_turn(
    source: str = "agent",
    query: str = "",
    vad_ms: float = 0.0,
) -> str:
    return _INSPECTOR.begin_turn(source=source, query=query, vad_ms=vad_ms)


def begin_latency_turn_if_needed(
    source: str = "agent",
    query: str = "",
) -> tuple[str, bool]:
    return _INSPECTOR.begin_turn_if_needed(source=source, query=query)


def update_latency_query(query: str, *, turn_id: str = "") -> None:
    _INSPECTOR.update_query(query, turn_id=turn_id)


def record_latency_stage(
    stage: str,
    duration_ms: float,
    *,
    label: str = "",
    detail: str = "",
    turn_id: str = "",
) -> None:
    _INSPECTOR.record_stage(stage, duration_ms, label=label, detail=detail, turn_id=turn_id)


def set_latency_route(
    route: str,
    *,
    model: str = "",
    reason: str = "",
    turn_id: str = "",
) -> None:
    _INSPECTOR.set_route(route, model=model, reason=reason, turn_id=turn_id)


def record_latency_tool(
    name: str,
    elapsed_ms: float,
    *,
    ok: bool = True,
    detail: str = "",
    turn_id: str = "",
) -> None:
    _INSPECTOR.record_tool(name, elapsed_ms, ok=ok, detail=detail, turn_id=turn_id)


def record_latency_tts(
    duration_ms: float,
    *,
    engine: str = "",
    cached: bool = False,
    detail: str = "",
    turn_id: str = "",
) -> None:
    _INSPECTOR.record_tts(duration_ms, engine=engine, cached=cached, detail=detail, turn_id=turn_id)


def finish_latency_turn(
    *,
    status: str = "ok",
    model: str = "",
    turn_id: str = "",
) -> dict[str, Any] | None:
    return _INSPECTOR.finish_turn(status=status, model=model, turn_id=turn_id)


def get_latency_snapshot(limit: int = 20) -> dict[str, Any]:
    return _INSPECTOR.get_snapshot(limit=limit)


def clear_latency_traces() -> None:
    _INSPECTOR.clear()
