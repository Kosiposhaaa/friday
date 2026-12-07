"""Runtime state container for Friday's main process orchestration."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import threading
import time
from typing import Any

from friday.config import get_dialog_window_sec, get_ui_language
from friday.core.agent import _detect_turn_language


@dataclass
class RuntimeContext:
    """Shared mutable state connecting Voice, Agent, Overlay, Panel, and Bridges."""

    args: Any
    agent: Any
    speaker: Any = None
    log_cb: Any = None
    overlay_holder: dict[str, Any] = field(default_factory=dict)
    voice_holder: dict[str, Any] = field(default_factory=dict)
    panel_holder: dict[str, Any] = field(default_factory=dict)
    banner_ready: threading.Event = field(default_factory=threading.Event)
    task_active: threading.Event = field(default_factory=threading.Event)
    task_step_count: list[int] = field(default_factory=lambda: [0])
    last_island_label: list[str] = field(default_factory=lambda: [""])
    last_island_ts: list[float] = field(default_factory=lambda: [0.0])
    pending_region_lock: threading.Lock = field(default_factory=threading.Lock)
    pending_region_img: list[tuple[bytes, float] | None] = field(default_factory=lambda: [None])

    @property
    def overlay(self) -> Any:
        return self.overlay_holder.get("overlay")

    @property
    def voice(self) -> Any:
        return self.voice_holder.get("voice")

    @property
    def panel(self) -> Any:
        return self.panel_holder.get("panel")

    def task_is_en(self, override_text: str | None = None) -> bool:
        txt = (
            override_text
            if override_text is not None
            else getattr(self.agent, "_current_user_text", "")
        )
        tl = _detect_turn_language(txt)
        if tl:
            return tl != "ru"
        return get_ui_language() != "ru"

    def sync_panel_idle_or_dialog(self, opened_dialog: bool) -> None:
        wp = self.panel
        if wp is None:
            return
        if opened_dialog:
            lbl = "Listening for follow-up..." if self.task_is_en() else "Слушаю продолжение..."
            wp.set_voice_state("dialog", lbl)
        else:
            wp.set_voice_state("idle", "")

    def store_pending_region_image(self, img_bytes: bytes) -> None:
        with self.pending_region_lock:
            self.pending_region_img[0] = (bytes(img_bytes), time.monotonic())

    def consume_pending_region_image(self, max_age_sec: float = 35.0) -> list[tuple[bytes, str]] | None:
        with self.pending_region_lock:
            item = self.pending_region_img[0]
            self.pending_region_img[0] = None
        if not item:
            return None
        img_bytes, ts = item
        if (time.monotonic() - ts) > max_age_sec or not img_bytes:
            return None
        return [(img_bytes, "image/jpeg")]

    @staticmethod
    def region_preview_meta(region_imgs: list[tuple[bytes, str]] | None) -> dict[str, Any] | None:
        if not region_imgs:
            return None
        raw_b, mime = region_imgs[0]
        return {"images": [f"data:{mime};base64,{base64.b64encode(raw_b).decode('ascii')}"]}

    def show_dialog_island_if_open(self, opened_d: bool, has_pending_power: Any) -> None:
        ov = self.overlay
        if opened_d and ov is not None and not has_pending_power():
            sec_d = max(2, get_dialog_window_sec())
            ov.show_island("dialog", "", auto_hide_ms=sec_d * 1000)
