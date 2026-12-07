"""Windows System Tray icon for Пятница (Friday AI core & quick toggles)."""

from __future__ import annotations

import ctypes
import io
import math
import threading
from typing import Any
from collections.abc import Callable

import pystray
from PIL import Image, ImageDraw

from friday.config import (
    get_assistant_name,
    is_tts_enabled,
    is_wake_word_enabled,
    save_tts_enabled,
    save_wake_word_enabled,
)

_RESAMPLING = getattr(Image, "Resampling", Image).LANCZOS


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def create_friday_icon(size: int = 64) -> Image.Image:
    """Render a crisp supersampled 256->size Friday AI core icon (obsidian + violet/cyan aura)."""
    s = 256
    cx = cy = s // 2
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark obsidian rounded squircle with subtle gradient rim
    draw.rounded_rectangle([10, 10, s - 10, s - 10], radius=64, fill=(8, 10, 19, 255))
    for i in range(6):
        col = _lerp_color((139, 92, 246), (34, 211, 238), i / 5.0)
        draw.rounded_rectangle(
            [10 + i, 10 + i, s - 10 - i, s - 10 - i],
            radius=max(12, 64 - i),
            outline=(*col, 220 if i < 3 else 110),
            width=2,
        )

    # Soft ambient aura behind core
    for r, alpha in ((82, 26), (62, 42), (44, 70)):
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(109, 90, 248, alpha))

    # Outer precision hexagon ring (gradient segments)
    hex_r = 86
    pts: list[tuple[float, float]] = []
    for k in range(6):
        ang = math.radians(-90 + k * 60)
        pts.append((cx + hex_r * math.cos(ang), cy + hex_r * math.sin(ang)))
    for k in range(6):
        p1 = pts[k]
        p2 = pts[(k + 1) % 6]
        col = _lerp_color((139, 92, 246), (34, 211, 238), k / 5.0)
        draw.line([p1, p2], fill=(*col, 245), width=9)

    # Segmented cyan orbital arcs
    arc_box = [cx - 56, cy - 56, cx + 56, cy + 56]
    draw.arc(arc_box, start=-35, end=75, fill=(34, 211, 238, 240), width=7)
    draw.arc(arc_box, start=145, end=255, fill=(167, 139, 250, 240), width=7)

    # Glowing center AI star/lens
    draw.ellipse([cx - 32, cy - 32, cx + 32, cy + 32], fill=(34, 211, 238, 95))
    star = [
        (cx, cy - 42),
        (cx + 12, cy - 12),
        (cx + 42, cy),
        (cx + 12, cy + 12),
        (cx, cy + 42),
        (cx - 12, cy + 12),
        (cx - 42, cy),
        (cx - 12, cy - 12),
    ]
    draw.polygon(star, fill=(248, 250, 255, 255))
    draw.ellipse([cx - 10, cy - 10, cx + 10, cy + 10], fill=(103, 232, 249, 255))

    # Orbital accent nodes on hexagon vertices
    vx1, vy1 = pts[1]
    vx2, vy2 = pts[4]
    draw.ellipse([vx1 - 9, vy1 - 9, vx1 + 9, vy1 + 9], fill=(34, 211, 238, 255))
    draw.ellipse([vx2 - 9, vy2 - 9, vx2 + 9, vy2 + 9], fill=(167, 139, 250, 255))

    return img.resize((size, size), _RESAMPLING)


def build_friday_ico_bytes() -> bytes:
    """Build multi-size Windows/browser .ico bytes from the Friday brand icon."""
    base = create_friday_icon(256)
    buf = io.BytesIO()
    base.save(
        buf,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return buf.getvalue()


def _enable_win32_dark_menus() -> None:
    """Enable native Windows 10/11 dark theme for Win32 tray context menus."""
    try:
        uxtheme = ctypes.WinDLL("uxtheme", use_last_error=False)
        # Ordinal 135: SetPreferredAppMode(AllowDark=1)
        set_mode = getattr(uxtheme, "#135", None) or ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_int)(
            (135, uxtheme)
        )
        set_mode(1)
        # Ordinal 136: FlushMenuThemes()
        flush = getattr(uxtheme, "#136", None) or ctypes.WINFUNCTYPE(None)((136, uxtheme))
        flush()
    except Exception:
        pass


class TarsTrayIcon:
    """Background system tray controller for Пятница."""

    def __init__(
        self,
        on_open_panel: Callable[[], None],
        on_show_spotlight: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        voice: Any = None,
        speaker: Any = None,
    ) -> None:
        self.on_open_panel = on_open_panel
        self.on_show_spotlight = on_show_spotlight
        self.on_exit = on_exit
        self.voice = voice
        self.speaker = speaker
        self._icon: pystray.Icon | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._icon is not None:
            return

        def _toggle_tts(_icon: Any, _item: Any) -> None:
            new_state = not is_tts_enabled()
            save_tts_enabled(new_state)
            if self.speaker is not None:
                self.speaker.set_enabled(new_state)

        def _toggle_wake(_icon: Any, _item: Any) -> None:
            new_state = not is_wake_word_enabled()
            save_wake_word_enabled(new_state)
            if self.voice is not None:
                self.voice.set_wake_enabled(new_state)

        def _stop_speech(_icon: Any, _item: Any) -> None:
            if self.speaker is not None:
                self.speaker.stop()

        def _open_panel(_icon: Any, _item: Any) -> None:
            self.on_open_panel()

        def _quit(_icon: Any, _item: Any) -> None:
            self.stop()
            if self.on_exit:
                self.on_exit()

        asst = get_assistant_name()
        menu = pystray.Menu(
            pystray.MenuItem("⚙ Настройки Пятницы", _open_panel, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                f"🔊 Голос {asst} (TTS)",
                _toggle_tts,
                checked=lambda _item: is_tts_enabled(),
            ),
            pystray.MenuItem(
                f"🎙 Wake-word «{asst}»",
                _toggle_wake,
                checked=lambda _item: is_wake_word_enabled(),
            ),
            pystray.MenuItem("⏹ Остановить речь", _stop_speech),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("✕ Выход", _quit),
        )

        _enable_win32_dark_menus()
        self._icon = pystray.Icon(asst, create_friday_icon(64), f"{asst} OS", menu)

        def _run_tray() -> None:
            _enable_win32_dark_menus()
            assert self._icon is not None
            self._icon.run()

        self._thread = threading.Thread(target=_run_tray, name="friday-tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None


FridayTrayIcon = TarsTrayIcon
