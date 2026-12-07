"""Lightweight thread-safe internal pub/sub Event Bus for Friday."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import threading
import time
from typing import Any
from collections.abc import Callable

from friday.logger import log_event

TOPIC_TOOL_STEP = "tool.step"
TOPIC_VOICE_STATUS = "voice.status"
TOPIC_VOICE_SPEAKING = "voice.speaking"
TOPIC_VOICE_TRANSCRIPT = "voice.transcript"
TOPIC_TASK_START = "task.start"
TOPIC_TASK_END = "task.end"
TOPIC_TASK_CANCEL = "task.cancel"
TOPIC_CONFIRM_OPEN = "confirm.open"
TOPIC_CONFIRM_RESOLVED = "confirm.resolved"
TOPIC_CONFIRM_CLEAR = "confirm.clear"
TOPIC_NOTIFY_ALERT = "notify.alert"
TOPIC_CHECKPOINT_CREATED = "checkpoint.created"
TOPIC_CHECKPOINT_ROLLED_BACK = "checkpoint.rolled_back"
TOPIC_CLIPBOARD_HIJACK = "clipboard.hijack"
TOPIC_UNDO_RECORDED = "undo.recorded"
TOPIC_UNDO_EXECUTED = "undo.executed"
TOPIC_LATENCY_TRACE = "latency.trace"
TOPIC_SCENE_SAVED = "scene.saved"
TOPIC_SCENE_RESTORED = "scene.restored"
TOPIC_MACRO_RECORD_START = "macro.record_start"
TOPIC_MACRO_RECORD_STEP = "macro.record_step"
TOPIC_MACRO_RECORD_STOP = "macro.record_stop"
TOPIC_PLUGIN_STATE_CHANGED = "plugin.state_changed"
TOPIC_ENGINEER_PROGRESS = "engineer.progress"


@dataclass(frozen=True)
class Event:
    """Immutable internal event envelope."""

    topic: str
    data: dict[str, Any]
    ts: float
    mono_ms: float
    source: str = ""


EventHandler = Callable[[Event], None]


def _topic_matches(pattern: str, topic: str) -> bool:
    if pattern == "*":
        return True
    if pattern == topic:
        return True
    if pattern.endswith(".*"):
        return topic.startswith(pattern[:-1])
    return False


class EventBus:
    """Thread-safe in-process pub/sub bus with wildcard patterns and ring-buffer history."""

    def __init__(self, history_size: int = 200) -> None:
        self._lock = threading.RLock()
        self._subs: dict[str, list[tuple[EventHandler, bool]]] = {}
        self._history: deque[Event] = deque(maxlen=max(1, int(history_size)))

    def subscribe(
        self,
        topic: str,
        handler: EventHandler,
        *,
        once: bool = False,
    ) -> Callable[[], None]:
        """Register handler for exact topic, prefix wildcard ('tool.*'), or '*'."""
        pat = (topic or "").strip()
        if not pat:
            raise ValueError("Event topic pattern must not be empty.")
        entry = (handler, bool(once))
        with self._lock:
            self._subs.setdefault(pat, []).append(entry)

        unsubscribed = False

        def _unsubscribe() -> None:
            nonlocal unsubscribed
            if unsubscribed:
                return
            unsubscribed = True
            with self._lock:
                entries = self._subs.get(pat)
                if not entries:
                    return
                try:
                    entries.remove(entry)
                except ValueError:
                    pass
                if not entries:
                    self._subs.pop(pat, None)

        return _unsubscribe

    def unsubscribe(self, topic: str, handler: EventHandler) -> bool:
        """Remove all registrations of handler for topic pattern."""
        pat = (topic or "").strip()
        if not pat:
            return False
        with self._lock:
            entries = self._subs.get(pat)
            if not entries:
                return False
            kept = [item for item in entries if item[0] != handler]
            removed = len(kept) != len(entries)
            if kept:
                self._subs[pat] = kept
            else:
                self._subs.pop(pat, None)
            return removed

    def emit(
        self,
        topic: str,
        data: dict[str, Any] | None = None,
        *,
        source: str = "",
    ) -> Event:
        """Publish an event to matching subscribers outside the lock."""
        clean_topic = (topic or "").strip()
        if not clean_topic:
            raise ValueError("Event topic must not be empty.")
        ev = Event(
            topic=clean_topic,
            data=dict(data) if data else {},
            ts=time.time(),
            mono_ms=round(time.perf_counter() * 1000.0, 3),
            source=str(source or ""),
        )
        matched: list[EventHandler] = []
        with self._lock:
            self._history.append(ev)
            empty_pats: list[str] = []
            for pat, entries in self._subs.items():
                if not _topic_matches(pat, clean_topic):
                    continue
                remaining: list[tuple[EventHandler, bool]] = []
                for handler, is_once in entries:
                    matched.append(handler)
                    if not is_once:
                        remaining.append((handler, is_once))
                if remaining:
                    self._subs[pat] = remaining
                else:
                    empty_pats.append(pat)
            for pat in empty_pats:
                self._subs.pop(pat, None)

        for handler in matched:
            try:
                handler(ev)
            except Exception as exc:
                log_event("WARN", f"event_bus[{ev.topic}]: {exc}")
        return ev

    def recent(self, topic_prefix: str = "", limit: int = 50) -> list[Event]:
        """Return recent events, optionally filtered by topic prefix (supports trailing '*')."""
        max_items = max(0, int(limit))
        if max_items == 0:
            return []
        pref = (topic_prefix or "").strip().rstrip("*")
        with self._lock:
            items = list(self._history)
        if pref:
            items = [ev for ev in items if ev.topic == pref or ev.topic.startswith(pref)]
        return items[-max_items:]

    def subscriber_count(self, topic: str | None = None) -> int:
        """Return count of active subscriptions (optionally matching a concrete topic)."""
        with self._lock:
            if topic is None:
                return sum(len(v) for v in self._subs.values())
            return sum(len(v) for pat, v in self._subs.items() if _topic_matches(pat, topic))

    def clear(self) -> None:
        """Clear all subscribers and buffered event history."""
        with self._lock:
            self._subs.clear()
            self._history.clear()


_BUS = EventBus()


def get_event_bus() -> EventBus:
    return _BUS


def subscribe(
    topic: str,
    handler: EventHandler,
    *,
    once: bool = False,
) -> Callable[[], None]:
    return _BUS.subscribe(topic, handler, once=once)


def unsubscribe(topic: str, handler: EventHandler) -> bool:
    return _BUS.unsubscribe(topic, handler)


def emit(
    topic: str,
    data: dict[str, Any] | None = None,
    *,
    source: str = "",
) -> Event:
    return _BUS.emit(topic, data=data, source=source)


def recent_events(topic_prefix: str = "", limit: int = 50) -> list[Event]:
    return _BUS.recent(topic_prefix=topic_prefix, limit=limit)
