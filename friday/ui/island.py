"""Liquid top-anchored MacBook Dynamic Island HUD for TARS using Win32 UpdateLayeredWindow."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import queue
import threading
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

import win32api
import win32con
import win32gui
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from friday.config import get_assistant_name, get_ui_appearance
from friday.core.text_utils import strip_emoji as _strip_emoji
from friday.i18n import t
from friday.tools.win32_utils import load_win32_dll
from friday.tools.windows_manager import register_own_hwnd


def _hex_to_rgb(color: str) -> tuple[int, int, int] | None:
    clean = (color or "").strip()
    if len(clean) == 7 and clean.startswith("#"):
        try:
            return (int(clean[1:3], 16), int(clean[3:5], 16), int(clean[5:7], 16))
        except ValueError:
            return None
    return None


def _is_achromatic(rgb: tuple[int, int, int] | None) -> bool:
    """Return True for neutral white/gray/black RGB colors (low channel spread) so semantic island colors stay vivid."""
    if rgb is None:
        return False
    return (max(rgb) - min(rgb)) < 28

# Win32 constants
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
WM_LBUTTONUP = 0x0202
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.wintypes.LONG), ("y", ctypes.wintypes.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.wintypes.LONG), ("cy", ctypes.wintypes.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD),
        ("biWidth", ctypes.wintypes.LONG),
        ("biHeight", ctypes.wintypes.LONG),
        ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD),
        ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.wintypes.LONG),
        ("biYPelsPerMeter", ctypes.wintypes.LONG),
        ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.wintypes.DWORD * 3),
    ]


# Configure isolated 64-bit safe Win32 ctypes signatures
_user32 = load_win32_dll("user32")
_gdi32 = load_win32_dll("gdi32")

_user32.GetDC.argtypes = [ctypes.wintypes.HWND]
_user32.GetDC.restype = ctypes.wintypes.HDC
_user32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int

_gdi32.CreateCompatibleDC.argtypes = [ctypes.wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = ctypes.wintypes.HDC
_gdi32.DeleteDC.argtypes = [ctypes.wintypes.HDC]
_gdi32.DeleteDC.restype = ctypes.wintypes.BOOL
_gdi32.SelectObject.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = ctypes.wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [ctypes.wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = ctypes.wintypes.BOOL
_gdi32.CreateDIBSection.argtypes = [
    ctypes.wintypes.HDC,
    ctypes.POINTER(_BITMAPINFO),
    ctypes.wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.wintypes.HANDLE,
    ctypes.wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = ctypes.wintypes.HBITMAP

_user32.UpdateLayeredWindow.argtypes = [
    ctypes.wintypes.HWND,
    ctypes.wintypes.HDC,
    ctypes.POINTER(_POINT),
    ctypes.POINTER(_SIZE),
    ctypes.wintypes.HDC,
    ctypes.POINTER(_POINT),
    ctypes.wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION),
    ctypes.wintypes.DWORD,
]
_user32.UpdateLayeredWindow.restype = ctypes.wintypes.BOOL


def _get_dpi_scale() -> float:
    try:
        dpi = _user32.GetDpiForSystem()
        if dpi and dpi >= 96:
            return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _load_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/seguisb.ttf", "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size_px)
            except Exception:
                pass
    return ImageFont.load_default()


def _fit_single_line(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: float,
    *,
    keep_tail: bool = False,
) -> str:
    """Trim a single line to fit max_width with an ellipsis, keeping either head or tail."""
    s = str(text or "")
    if not s or max_width <= 8 or draw.textlength(s, font=font) <= max_width:
        return s
    if keep_tail:
        tail = s.lstrip("… ").strip()
        while tail and draw.textlength("…" + tail, font=font) > max_width:
            tail = tail[1:].lstrip()
        return ("…" + tail) if tail else "…"
    head = s.rstrip("…").rstrip()
    while head and draw.textlength(head + "…", font=font) > max_width:
        head = head[:-1].rstrip()
    return (head + "…") if head else "…"


def _split_word_to_width(
    draw: ImageDraw.ImageDraw,
    word: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: float,
) -> list[str]:
    if not word or max_width <= 8 or draw.textlength(word, font=font) <= max_width:
        return [word] if word else []
    parts: list[str] = []
    cur = ""
    for ch in word:
        cand = cur + ch
        if cur and draw.textlength(cand, font=font) > max_width:
            parts.append(cur)
            cur = ch
        else:
            cur = cand
    if cur:
        parts.append(cur)
    return parts


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 2,
    *,
    keep_tail: bool = False,
) -> list[str]:
    raw_words = (text or "").replace("\n", " ").split()
    if not raw_words:
        return []
    tokens: list[str] = []
    for raw_w in raw_words:
        tokens.extend(_split_word_to_width(draw, raw_w, font, max_width))

    all_lines: list[str] = []
    cur = tokens[0]
    for tok in tokens[1:]:
        cand = f"{cur} {tok}"
        if draw.textlength(cand, font=font) <= max_width:
            cur = cand
        else:
            all_lines.append(cur)
            cur = tok
    all_lines.append(cur)

    if len(all_lines) <= max_lines:
        return all_lines
    if keep_tail:
        kept = list(all_lines[-max_lines:])
        kept[0] = _fit_single_line(draw, f"… {kept[0]}", font, max_width, keep_tail=True)
        return kept
    kept = list(all_lines[:max_lines])
    kept[-1] = _fit_single_line(draw, f"{kept[-1]} …", font, max_width, keep_tail=False)
    return kept


_STATE_STYLE: dict[str, tuple[tuple[int, int, int], str]] = {
    "listening": ((56, 189, 248), "Слушаю"),
    "dialog": ((56, 189, 248), ""),
    "thinking": ((251, 191, 36), "Думаю"),
    "acting": ((129, 140, 248), "Действую"),
    "speaking": ((52, 211, 153), "Говорю"),
    "done": ((52, 211, 153), "Готово"),
    "error": ((248, 113, 113), "Ошибка"),
    "warning": ((251, 113, 133), "Отсчёт"),
    "confirm": ((251, 146, 60), "Подтвердить"),
    "subtitle": ((34, 211, 238), "Субтитры"),
}


class DynamicIsland:
    """Floating obsidian glass Dynamic Island HUD (0% CPU when hidden)."""

    def __init__(self, on_click: Callable[[], bool] | None = None) -> None:
        self._on_click = on_click
        self._cmd_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._scale: float = _get_dpi_scale()

        s = self._scale
        self._font_main = _load_font(int(round(12.2 * s * 2)), bold=False)
        self._font_bold = _load_font(int(round(12.2 * s * 2)), bold=True)
        self._font_sub = _load_font(int(round(9.8 * s * 2)), bold=True)

        self._visible = False
        self._hiding = False
        self._needs_show = False
        self._state = "listening"
        self._text = ""
        self._elapsed_ms = 0.0
        self._auto_hide_at = 0.0
        self._auto_hide_dur = 0.0
        self._audio_level = 0.0
        self._smooth_level = 0.0

        # 2nd-order damped-spring state for fluid pop & retract
        self._cur_w = 96.0 * s
        self._cur_h = 0.0
        self._vel_w = 0.0
        self._vel_h = 0.0
        self._target_w = 175.0 * s
        self._target_h = 30.0 * s
        self._wrapped_lines: list[str] = []
        self._subtitle_primary_count: int = 1
        self._appearance_cfg: dict[str, Any] = get_ui_appearance()
        self._brand_name: str = get_assistant_name().upper()
        self._appearance_ts: float = time.monotonic()
        self._backdrop_cache: dict[tuple[Any, ...], tuple[Image.Image, Image.Image]] = {}
        self._confirm_callback: Callable[[bool], None] | None = None
        self._btn_yes_rect: tuple[int, int, int, int] | None = None
        self._btn_no_rect: tuple[int, int, int, int] | None = None

    def _get_cached_appearance(self, force: bool = False) -> dict[str, Any]:
        """Avoid disk/dotenv reads on rapid updates; refresh on appear or when >= 2.5s stale."""
        now = time.monotonic()
        if force or (now - self._appearance_ts) >= 2.5:
            self._appearance_cfg = get_ui_appearance()
            self._brand_name = get_assistant_name().upper()
            self._appearance_ts = now
        return self._appearance_cfg

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(ready,),
            name="tars-island",
            daemon=True,
        )
        self._thread.start()
        ready.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop_event.set()
        self._cmd_queue.put(("quit", None))
        self._wake_event.set()

    def show(
        self,
        state: str,
        text: str = "",
        auto_hide_ms: int = 0,
        elapsed_ms: float = 0.0,
    ) -> None:
        """Thread-safe liquid stretch/morph of the top-anchored Dynamic Island."""
        self._cmd_queue.put(("show", (state, text, auto_hide_ms, elapsed_ms)))
        self._wake_event.set()

    def show_confirm(
        self,
        text: str,
        on_decide: Callable[[bool], None],
        timeout_ms: int = 35000,
    ) -> None:
        """Show interactive [Да]/[Нет] confirmation card in the Dynamic Island."""
        self._cmd_queue.put(("show_confirm", (text, on_decide, int(max(3000, timeout_ms)))))
        self._wake_event.set()

    def clear_confirm(self) -> None:
        """Dismiss active confirmation card if currently shown."""
        self._cmd_queue.put(("clear_confirm", None))
        self._wake_event.set()

    def hide(self) -> None:
        """Thread-safe liquid retraction back into the top monitor bezel."""
        self._audio_level = 0.0
        self._cmd_queue.put(("hide", None))
        self._wake_event.set()

    def set_audio_level(self, level: float) -> None:
        """Update real-time normalized audio energy (0.0 .. 1.0) for live equalizer bars."""
        try:
            self._audio_level = max(0.0, min(1.0, float(level)))
        except (TypeError, ValueError):
            pass

    @staticmethod
    def _format_timing_badge(elapsed_ms: float) -> str:
        if elapsed_ms <= 0:
            return ""
        if elapsed_ms >= 1000.0:
            return f"{elapsed_ms / 1000.0:.1f}с"
        return f"{elapsed_ms:.0f}мс"

    @staticmethod
    def _screen_width() -> float:
        try:
            sw = float(win32api.GetSystemMetrics(0) or 1920)
            return sw if sw >= 640.0 else 1920.0
        except Exception:
            return 1920.0

    def _compute_layout(self, state: str, text: str, elapsed_ms: float) -> tuple[float, float, list[str]]:
        s = self._scale
        clean = _strip_emoji(text)
        brand = self._brand_name
        dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
        draw = ImageDraw.Draw(dummy)

        if state == "dialog":
            return 104.0 * s, 26.0 * s, []

        if state == "confirm":
            prompt_txt = clean or t("island.confirm_default")
            max_text_w_2x = int(310.0 * s * 2)
            lines = _wrap_text(draw, prompt_txt, self._font_main, max_width=max_text_w_2x, max_lines=2)
            longest_line_w = max((draw.textlength(ln, font=self._font_main) / 2.0 for ln in lines), default=120.0)
            body_w = max(290.0 * s, min(400.0 * s, 42.0 * s + longest_line_w + 22.0 * s))
            return body_w, 68.0 * s, lines

        if state == "subtitle":
            max_body_w = min(640.0 * s, max(360.0 * s, self._screen_width() * 0.72))
            max_text_w_2x = int(max(180.0 * s, max_body_w - 56.0 * s) * 2)
            raw_str = text or ""
            if "\n" in raw_str:
                p_raw, sec_raw = raw_str.split("\n", 1)
                p_clean = _strip_emoji(p_raw) or "…"
                sec_clean = _strip_emoji(sec_raw)
                p_lines = _wrap_text(
                    draw,
                    p_clean,
                    self._font_bold,
                    max_width=max_text_w_2x,
                    max_lines=3 if sec_clean else 4,
                    keep_tail=True,
                )
                if not p_lines:
                    p_lines = ["…"]
                self._subtitle_primary_count = len(p_lines)
                lines = list(p_lines)
                if sec_clean:
                    sec_lines = _wrap_text(
                        draw,
                        sec_clean,
                        self._font_main,
                        max_width=max_text_w_2x,
                        max_lines=1,
                        keep_tail=True,
                    )
                    if sec_lines:
                        lines.append(sec_lines[0])
            else:
                sub_clean = clean or "Субтитры..."
                lines = _wrap_text(
                    draw,
                    sub_clean,
                    self._font_bold,
                    max_width=max_text_w_2x,
                    max_lines=4,
                    keep_tail=True,
                )
                if not lines:
                    lines = ["Субтитры..."]
                self._subtitle_primary_count = len(lines)

            primary_n = self._subtitle_primary_count
            longest_line_w = max(
                (
                    draw.textlength(
                        ln,
                        font=self._font_bold if idx < primary_n else self._font_main,
                    )
                    / 2.0
                    for idx, ln in enumerate(lines)
                ),
                default=140.0,
            )
            body_w = max(240.0 * s, min(max_body_w, 34.0 * s + longest_line_w + 22.0 * s))
            body_h = (34.0 + 16.0 * max(0, len(lines) - 1)) * s
            return body_w, body_h, lines

        if state in {"listening", "thinking", "acting", "speaking"}:
            default_label = t(f"island.{state}")
            if default_label == f"island.{state}":
                _, default_label = _STATE_STYLE.get(state, ((56, 189, 248), brand))
            measure_font = self._font_bold if state == "listening" else self._font_main
            left_pad = 38.0 * s if state in {"listening", "speaking"} else 32.0 * s
            max_body_w = 360.0 * s
            max_text_w_2x = int((max_body_w - left_pad - 18.0 * s) * 2)
            label = _fit_single_line(
                draw,
                clean or f"{default_label}...",
                measure_font,
                max_text_w_2x,
                keep_tail=(state == "listening"),
            )
            text_w = draw.textlength(label, font=measure_font) / 2.0
            raw_w = left_pad + text_w + 18.0 * s
            if state == "listening":
                step_px = max(20.0, 24.0 * s)
                raw_w = math.ceil(raw_w / step_px) * step_px
            body_w = max(152.0 * s, min(max_body_w, raw_w))
            return body_w, 30.0 * s, [label]

        if not clean:
            clean = t("island.done") + "."
        max_text_w_2x = int(295.0 * s * 2)
        lines = _wrap_text(draw, clean, self._font_main, max_width=max_text_w_2x, max_lines=3, keep_tail=False)
        longest_line_w = max((draw.textlength(ln, font=self._font_main) / 2.0 for ln in lines), default=70.0)
        if len(lines) <= 1:
            badge = self._format_timing_badge(elapsed_ms)
            badge_w = (draw.textlength(badge, font=self._font_sub) / 2.0 + 18.0 * s) if badge else 0.0
            body_w = max(158.0 * s, min(385.0 * s, 36.0 * s + longest_line_w + badge_w + 18.0 * s))
            return body_w, 32.0 * s, lines
        body_w = max(200.0 * s, min(390.0 * s, 34.0 * s + longest_line_w + 20.0 * s))
        body_h = (46.0 + 16.0 * max(0, len(lines) - 2)) * s
        return body_w, body_h, lines

    def render_frame_image(
        self,
        state: str,
        lines: list[str],
        width: int,
        height: int,
        phase: float,
        elapsed_ms: float = 0.0,
        side_pad: int = 14,
        bot_pad: int = 14,
        progress: float = 1.0,
        audio_level: float = 0.0,
        appearance: dict[str, Any] | None = None,
        fast_motion: bool = False,
    ) -> Image.Image:
        """Render slim 2x-supersampled floating obsidian glass Dynamic Island pill."""
        s = self._scale
        body_w = max(72, int(round(width)))
        ph = max(4, int(round(height)))
        top_pad = int(round(6 * s))

        total_w = body_w + side_pad * 2
        total_h = ph + top_pad + bot_pad

        ss = 2
        cw, ch = total_w * ss, total_h * ss
        sp = side_pad * ss
        tp = top_pad * ss
        ph_ss = ph * ss

        px0 = sp
        py0 = tp
        px1 = cw - sp - 1
        py1 = tp + ph_ss - 1
        if py1 <= py0 + 2:
            py1 = py0 + 2
        pill_r = max(2, min(int(round(17 * s * ss)), (py1 - py0) // 2))

        # 1. Appearance & accent selection (no .env reads on frame hot-path)
        app_cfg = appearance if isinstance(appearance, dict) else self._appearance_cfg
        style_name = str(app_cfg.get("island_style") or "glass").strip().lower()
        accent, _ = _STATE_STYLE.get(state, ((56, 189, 248), self._brand_name))
        custom_rgb = _hex_to_rgb(str(app_cfg.get("island_accent") or ""))
        if custom_rgb is None and state in {"listening", "thinking", "dialog"}:
            panel_rgb = _hex_to_rgb(str(app_cfg.get("accent") or ""))
            if panel_rgb is not None and not _is_achromatic(panel_rgb):
                custom_rgb = panel_rgb
        if custom_rgb is not None and state in {"listening", "thinking", "acting", "speaking", "dialog", "done"}:
            accent = custom_rgb

        # 2. Cached static backdrop (shadow blur + glass body + top sheen blur + hairline rim)
        rim_key = accent if style_name == "neon" else None
        cache_key = (cw, ch, sp, tp, py1, pill_r, ph, style_name, rim_key)
        cached_bg = self._backdrop_cache.get(cache_key)
        if cached_bg is not None:
            backdrop, mask = cached_bg
            canvas = backdrop.copy()
        else:
            mask = Image.new("L", (cw, ch), 0)
            m_draw = ImageDraw.Draw(mask)
            m_draw.rounded_rectangle([px0, py0, px1, py1], radius=pill_r, fill=255)

            backdrop = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            if ph >= int(8 * s):
                sh_off = int(round(3.0 * s * ss))
                if fast_motion:
                    b_draw = ImageDraw.Draw(backdrop)
                    for pad_px, a_sh in ((6 * ss, 26), (3 * ss, 52), (1 * ss, 76)):
                        sx0 = max(0, px0 - pad_px)
                        sy0 = max(0, py0 + sh_off - pad_px // 2)
                        sx1 = min(cw - 1, px1 + pad_px)
                        sy1 = min(ch - 1, py1 + sh_off + pad_px)
                        if sx1 > sx0 and sy1 > sy0:
                            b_draw.rounded_rectangle([sx0, sy0, sx1, sy1], radius=pill_r + pad_px // 2, fill=(0, 0, 0, a_sh))
                else:
                    sh_mask = Image.new("L", (cw, ch), 0)
                    sh_mask.paste(mask, (0, sh_off))
                    sh_mask = sh_mask.filter(ImageFilter.GaussianBlur(radius=int(round(5.5 * s * ss))))
                    shadow_fill = Image.new("RGBA", (cw, ch), (0, 0, 0, 115))
                    shadow_fill.putalpha(ImageChops.multiply(shadow_fill.getchannel("A"), sh_mask))
                    backdrop.alpha_composite(shadow_fill)

            if style_name == "oled":
                body_rgba = (0, 0, 0, 250)
                sheen_alpha = 12
                rim_rgba = (255, 255, 255, 30)
            elif style_name == "graphite":
                body_rgba = (26, 26, 30, 238)
                sheen_alpha = 18
                rim_rgba = (255, 255, 255, 42)
            elif style_name == "neon":
                body_rgba = (12, 12, 16, 232)
                sheen_alpha = 20
                rim_rgba = (*accent, 130)
            else:
                body_rgba = (16, 16, 20, 224)
                sheen_alpha = 26
                rim_rgba = (255, 255, 255, 52)

            glass_body = Image.new("RGBA", (cw, ch), body_rgba)
            glass_body.putalpha(mask)
            backdrop.alpha_composite(glass_body)

            if ph >= int(12 * s):
                sheen_h = max(4, (py1 - py0) // 2)
                if fast_motion:
                    b_draw = ImageDraw.Draw(backdrop)
                    b_draw.rounded_rectangle(
                        [px0 + 2, py0 + 1, px1 - 2, py0 + sheen_h],
                        radius=max(2, pill_r - 2),
                        fill=(255, 255, 255, max(8, sheen_alpha // 2)),
                    )
                else:
                    sheen = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                    sh_draw = ImageDraw.Draw(sheen)
                    sh_draw.rounded_rectangle([px0 + 2, py0 + 1, px1 - 2, py0 + sheen_h], radius=max(2, pill_r - 2), fill=(255, 255, 255, sheen_alpha))
                    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=int(round(2.5 * s * ss))))
                    sheen.putalpha(ImageChops.darker(sheen.getchannel("A"), mask))
                    backdrop.alpha_composite(sheen)

                rim = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                r_draw = ImageDraw.Draw(rim)
                rim_w = max(2, int(round(1.0 * s * ss)))
                r_draw.rounded_rectangle([px0, py0, px1, py1], radius=pill_r, outline=rim_rgba, width=rim_w)
                backdrop.alpha_composite(rim)

            if not fast_motion:
                if len(self._backdrop_cache) >= 64:
                    self._backdrop_cache.pop(next(iter(self._backdrop_cache)))
                self._backdrop_cache[cache_key] = (backdrop, mask)
            canvas = backdrop.copy()

        # 3. Accent aura (zero per-frame blur) & centered typography
        cy = (py0 + py1) / 2.0
        icon_cx = px0 + int(round(16 * s * ss))
        if state != "confirm":
            self._btn_yes_rect = None
            self._btn_no_rect = None

        def _draw_radial_aura(draw: ImageDraw.ImageDraw, cx_pt: float, cy_pt: float, r_base: float, alpha_peak: int) -> None:
            for mult, k_a in ((1.35, 0.35), (0.95, 0.55), (0.55, 0.85)):
                rr = int(round(r_base * mult))
                draw.ellipse([cx_pt - rr, cy_pt - rr, cx_pt + rr, cy_pt + rr], fill=(*accent, int(round(alpha_peak * k_a))))

        content_alpha = max(0.0, min(1.0, (ph - 12.0 * s) / (14.0 * s)))
        if content_alpha > 0.02:
            if state == "dialog":
                cx = (px0 + px1) / 2.0
                cy_bars = py0 + (py1 - py0) * 0.44
                inner = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                i_draw = ImageDraw.Draw(inner)
                _draw_radial_aura(i_draw, cx, cy_bars, 16 * s * ss, 44)
                bar_count = 5
                bar_w = max(2, int(round(2.4 * s * ss)))
                gap = int(round(2.4 * s * ss))
                total_bars_w = bar_count * bar_w + (bar_count - 1) * gap
                bx_start = int(round(cx - total_bars_w / 2.0))
                live_lvl = max(0.0, min(1.0, float(audio_level)))
                for idx in range(bar_count):
                    env = 0.58 + 0.42 * (1.0 - abs(idx - 2) / 2.2)
                    wave_val = 0.36 + 0.24 * math.sin(phase * 4.5 + idx * 1.1) + 0.12 * math.sin(phase * 7.2 - idx * 0.7)
                    reactive = wave_val * (0.45 + 0.85 * live_lvl) + 0.35 * live_lvl
                    bh = int(round((3.2 + 9.2 * max(0.0, min(1.2, reactive)) * env) * s * ss))
                    bx0_b = bx_start + idx * (bar_w + gap)
                    by0_b = int(round(cy_bars - bh / 2.0))
                    col = (min(255, accent[0] + idx * 5), min(255, accent[1] + idx * 4), min(255, accent[2]), 245)
                    i_draw.rounded_rectangle([bx0_b, by0_b, bx0_b + bar_w, by0_b + bh], radius=bar_w // 2, fill=col)

                prog = max(0.0, min(1.0, float(progress)))
                max_bar_w = max(12, int(round((px1 - px0) * 0.58)))
                cur_bar_w = int(round(max_bar_w * prog))
                if cur_bar_w >= 2:
                    bar_h = max(2, int(round(1.4 * s * ss)))
                    bar_y = py1 - int(round(3.4 * s * ss))
                    bar_x0 = int(round(cx - cur_bar_w / 2.0))
                    i_draw.rounded_rectangle([bar_x0, bar_y, bar_x0 + cur_bar_w, bar_y + bar_h], radius=bar_h // 2, fill=(*accent, 200))
                if content_alpha < 0.99:
                    fade_lut = [int(round(i * content_alpha)) for i in range(256)]
                    inner_a = inner.getchannel("A").point(fade_lut)
                else:
                    inner_a = inner.getchannel("A")
                inner.putalpha(ImageChops.darker(inner_a, mask))
                canvas.alpha_composite(inner)
                return canvas.resize((total_w, total_h), Image.Resampling.BILINEAR)

            inner = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            i_draw = ImageDraw.Draw(inner)
            _draw_radial_aura(i_draw, icon_cx, cy, 14 * s * ss, 28)

            if state in {"listening", "speaking"}:
                bar_count = 5
                bar_w = max(2, int(round(2.4 * s * ss)))
                gap = int(round(2.2 * s * ss))
                total_bars_w = bar_count * bar_w + (bar_count - 1) * gap
                bx_start = icon_cx - total_bars_w // 2 + int(round(2 * s * ss))
                live_lvl = max(0.0, min(1.0, float(audio_level)))
                for idx in range(bar_count):
                    env = 0.58 + 0.42 * (1.0 - abs(idx - 2) / 2.2)
                    wave_val = 0.40 + 0.28 * math.sin(phase * 7.2 + idx * 1.15) + 0.12 * math.sin(phase * 11.5 - idx * 0.8)
                    reactive = wave_val * (0.45 + 0.90 * live_lvl) + 0.40 * live_lvl
                    bh = int(round((3.8 + 11.2 * max(0.0, min(1.25, reactive)) * env) * s * ss))
                    bx0_b = bx_start + idx * (bar_w + gap)
                    by0_b = int(round(cy - bh / 2.0))
                    col = (
                        min(255, accent[0] + idx * 8),
                        min(255, accent[1] + idx * 4),
                        min(255, accent[2] + idx * 2),
                        250,
                    )
                    i_draw.rounded_rectangle(
                        [bx0_b, by0_b, bx0_b + bar_w, by0_b + bh],
                        radius=bar_w // 2,
                        fill=col,
                    )
                text_left = px0 + int(round(36 * s * ss))
            elif state in {"thinking", "acting"}:
                pulse = 0.5 + 0.5 * math.sin(phase * 4.8)
                halo_r = int(round((5.8 + 2.2 * pulse) * s * ss))
                i_draw.ellipse(
                    [icon_cx - halo_r, cy - halo_r, icon_cx + halo_r, cy + halo_r],
                    fill=(*accent, int(44 + 40 * pulse)),
                )
                core_r = int(round(3.4 * s * ss))
                i_draw.ellipse(
                    [icon_cx - core_r, cy - core_r, icon_cx + core_r, cy + core_r],
                    fill=(*accent, 255),
                )
                orbit_r = int(round(6.2 * s * ss))
                ox = icon_cx + orbit_r * math.cos(phase * 5.2)
                oy = cy + orbit_r * math.sin(phase * 5.2)
                dot_r = max(2, int(round(1.7 * s * ss)))
                i_draw.ellipse([ox - dot_r, oy - dot_r, ox + dot_r, oy + dot_r], fill=(244, 247, 252, 235))
                text_left = px0 + int(round(30 * s * ss))
            elif state != "confirm":
                if state == "subtitle":
                    pulse = 0.5 + 0.5 * math.sin(phase * 4.2)
                    halo_r = int(round((6.0 + 2.0 * pulse) * s * ss))
                    i_draw.ellipse(
                        [icon_cx - halo_r, cy - halo_r, icon_cx + halo_r, cy + halo_r],
                        fill=(*accent, int(44 + 38 * pulse)),
                    )
                else:
                    halo_r = int(round(6.8 * s * ss))
                    i_draw.ellipse([icon_cx - halo_r, cy - halo_r, icon_cx + halo_r, cy + halo_r], fill=(*accent, 52))
                core_r = int(round(3.6 * s * ss))
                i_draw.ellipse([icon_cx - core_r, cy - core_r, icon_cx + core_r, cy + core_r], fill=(*accent, 255))
                text_left = px0 + int(round(29 * s * ss))

            if state == "confirm":
                top_cy = py0 + int(round(20 * s * ss))
                _draw_radial_aura(i_draw, icon_cx, top_cy, 14 * s * ss, 34)
                halo_r = int(round(6.8 * s * ss))
                i_draw.ellipse([icon_cx - halo_r, top_cy - halo_r, icon_cx + halo_r, top_cy + halo_r], fill=(*accent, 64))
                core_r = int(round(3.6 * s * ss))
                i_draw.ellipse([icon_cx - core_r, top_cy - core_r, icon_cx + core_r, top_cy + core_r], fill=(*accent, 255))
                text_left = px0 + int(round(30 * s * ss))
                c_lines = [_strip_emoji(ln) for ln in (lines[:2] or [t("island.confirm_default")])]
                l_step = int(round(14.5 * s * ss))
                b_first = i_draw.textbbox((0, 0), c_lines[0], font=self._font_bold if len(c_lines) == 1 else self._font_main)
                t_y0 = py0 + int(round(8 * s * ss)) - b_first[1]
                for idx, cln in enumerate(c_lines):
                    f_use = self._font_bold if (idx == 0 and len(c_lines) == 1) else self._font_main
                    i_draw.text((text_left, t_y0 + idx * l_step), cln, font=f_use, fill=(244, 246, 250, 255))

                # Interactive [Yes/Да] / [No/Нет] pill buttons
                yes_txt = t("island.btn_yes")
                no_txt = t("island.btn_no")
                btn_h = max(24, int(round(20 * s * ss)))
                btn_w = max(56, int(round(56 * s * ss)))
                btn_gap = int(round(7 * s * ss))
                btn_y1 = py1 - int(round(7 * s * ss))
                btn_y0 = btn_y1 - btn_h
                no_x1 = px1 - int(round(12 * s * ss))
                no_x0 = no_x1 - btn_w
                yes_x1 = no_x0 - btn_gap
                yes_x0 = yes_x1 - btn_w
                btn_r = max(4, btn_h // 2)

                i_draw.rounded_rectangle([yes_x0, btn_y0, yes_x1, btn_y1], radius=btn_r, fill=(16, 185, 129, 235))
                yb = i_draw.textbbox((0, 0), yes_txt, font=self._font_sub)
                i_draw.text(
                    (yes_x0 + (btn_w - (yb[2] - yb[0])) / 2.0 - yb[0], btn_y0 + (btn_h - (yb[3] - yb[1])) / 2.0 - yb[1]),
                    yes_txt,
                    font=self._font_sub,
                    fill=(9, 9, 11, 255),
                )
                i_draw.rounded_rectangle([no_x0, btn_y0, no_x1, btn_y1], radius=btn_r, fill=(239, 68, 68, 220))
                nb = i_draw.textbbox((0, 0), no_txt, font=self._font_sub)
                i_draw.text(
                    (no_x0 + (btn_w - (nb[2] - nb[0])) / 2.0 - nb[0], btn_y0 + (btn_h - (nb[3] - nb[1])) / 2.0 - nb[1]),
                    no_txt,
                    font=self._font_sub,
                    fill=(255, 255, 255, 255),
                )
                self._btn_yes_rect = (yes_x0 // ss, btn_y0 // ss, yes_x1 // ss, btn_y1 // ss)
                self._btn_no_rect = (no_x0 // ss, btn_y0 // ss, no_x1 // ss, btn_y1 // ss)
            elif state in {"listening", "thinking", "acting", "speaking"}:
                label = _strip_emoji(lines[0] if lines else "")
                font = self._font_bold if state == "listening" else self._font_main
                avail_w = max(40.0, (px1 - text_left) - int(round(10 * s * ss)))
                label = _fit_single_line(i_draw, label, font, avail_w, keep_tail=(state == "listening"))
                bbox = i_draw.textbbox((0, 0), label, font=font)
                th = bbox[3] - bbox[1]
                ty = int(round(cy - th / 2.0 - bbox[1]))
                i_draw.text((text_left, ty), label, font=font, fill=(244, 246, 250, 255))
            elif len(lines) <= 1:
                clean_ln = _strip_emoji(lines[0] if lines else "Готово.")
                one_font = self._font_bold if state == "subtitle" else self._font_main
                one_fill = (246, 248, 252, 255) if state == "subtitle" else (244, 246, 250, 255)
                badge = "" if state == "subtitle" else self._format_timing_badge(elapsed_ms)
                badge_reserve = 0.0
                if badge:
                    b_w = i_draw.textlength(badge, font=self._font_sub)
                    b_bbox = i_draw.textbbox((0, 0), badge, font=self._font_sub)
                    b_th = b_bbox[3] - b_bbox[1]
                    pad_x = int(round(6 * s * ss))
                    pad_y = int(round(3.5 * s * ss))
                    rx1 = px1 - int(round(10 * s * ss))
                    rx0 = int(round(rx1 - b_w - pad_x * 2))
                    ry0 = int(round(cy - (b_th / 2.0) - pad_y))
                    ry1 = int(round(cy + (b_th / 2.0) + pad_y))
                    if rx0 > text_left + int(round(20 * s * ss)):
                        badge_reserve = (px1 - rx0) + int(round(8 * s * ss))
                        i_draw.rounded_rectangle([rx0, ry0, rx1, ry1], radius=max(2, (ry1 - ry0) // 2), fill=(255, 255, 255, 16))
                        b_ty = int(round(cy - b_th / 2.0 - b_bbox[1]))
                        i_draw.text((rx0 + pad_x, b_ty), badge, font=self._font_sub, fill=(180, 190, 208, 210))
                avail_w = max(40.0, (px1 - text_left) - int(round(10 * s * ss)) - badge_reserve)
                clean_ln = _fit_single_line(i_draw, clean_ln, one_font, avail_w, keep_tail=(state == "subtitle"))
                bbox = i_draw.textbbox((0, 0), clean_ln, font=one_font)
                th = bbox[3] - bbox[1]
                ty = int(round(cy - th / 2.0 - bbox[1]))
                i_draw.text((text_left, ty), clean_ln, font=one_font, fill=one_fill)
            else:
                line_step = int(round(16.0 * s * ss))
                render_lines = [_strip_emoji(ln) for ln in lines[:4]]
                avail_w = max(40.0, (px1 - text_left) - int(round(10 * s * ss)))
                primary_n = max(1, min(len(render_lines), int(getattr(self, "_subtitle_primary_count", 1))))

                def _line_style(idx: int) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, tuple[int, int, int, int]]:
                    if state == "subtitle":
                        if idx < primary_n:
                            return self._font_bold, (246, 248, 252, 255)
                        return self._font_main, (196, 210, 228, 235)
                    return self._font_main, (244, 246, 250, 255)

                fitted: list[tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont, tuple[int, int, int, int]]] = []
                for idx, raw_ln in enumerate(render_lines):
                    ln_font, ln_fill = _line_style(idx)
                    safe_ln = _fit_single_line(i_draw, raw_ln, ln_font, avail_w, keep_tail=(state == "subtitle"))
                    fitted.append((safe_ln, ln_font, ln_fill))

                b0 = i_draw.textbbox((0, 0), fitted[0][0] or " ", font=fitted[0][1])
                b_last = i_draw.textbbox((0, 0), fitted[-1][0] or " ", font=fitted[-1][1])
                total_text_h = (len(fitted) - 1) * line_step + (b_last[3] - b_last[1])
                start_y = int(round(cy - total_text_h / 2.0 - b0[1] - 0.5 * s * ss))
                for idx, (clean_ln, ln_font, ln_fill) in enumerate(fitted):
                    i_draw.text((text_left, start_y + idx * line_step), clean_ln, font=ln_font, fill=ln_fill)

            prog = max(0.0, min(1.0, float(progress)))
            if prog < 0.995:
                cx = (px0 + px1) / 2.0
                max_bar_w = max(16, int(round((px1 - px0) * 0.62)))
                cur_bar_w = int(round(max_bar_w * prog))
                if cur_bar_w >= 2:
                    bar_h = max(2, int(round(1.4 * s * ss)))
                    bar_y = py1 - int(round(3.2 * s * ss))
                    bar_x0 = int(round(cx - cur_bar_w / 2.0))
                    i_draw.rounded_rectangle([bar_x0, bar_y, bar_x0 + cur_bar_w, bar_y + bar_h], radius=bar_h // 2, fill=(*accent, 195))

            if content_alpha < 0.99:
                fade_lut = [int(round(i * content_alpha)) for i in range(256)]
                inner_a = inner.getchannel("A").point(fade_lut)
            else:
                inner_a = inner.getchannel("A")
            inner.putalpha(ImageChops.darker(inner_a, mask))
            canvas.alpha_composite(inner)

        return canvas.resize((total_w, total_h), Image.Resampling.BILINEAR)

    def _create_window(self) -> int:
        hinst = win32api.GetModuleHandle(None)
        class_name = "TarsDynamicIslandClass"

        def _pt_in_rect(cx: int, cy: int, rect: tuple[int, int, int, int] | None) -> bool:
            if not rect:
                return False
            x0, y0, x1, y1 = rect
            pad = 6
            return (x0 - pad) <= cx <= (x1 + pad) and (y0 - pad) <= cy <= (y1 + pad)

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_LBUTTONUP:
                if self._state == "confirm":
                    cx = ctypes.c_short(lparam & 0xFFFF).value
                    cy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    decision: bool | None = None
                    if _pt_in_rect(cx, cy, self._btn_yes_rect):
                        decision = True
                    elif _pt_in_rect(cx, cy, self._btn_no_rect):
                        decision = False
                    if decision is not None:
                        cb = self._confirm_callback
                        self._confirm_callback = None
                        self._btn_yes_rect = None
                        self._btn_no_rect = None
                        if cb is not None:
                            threading.Thread(target=cb, args=(decision,), name="island-confirm-cb", daemon=True).start()
                        self.hide()
                    return 0
                if self._on_click is not None:
                    try:
                        if self._on_click():
                            return 0
                    except Exception:
                        pass
                self.hide()
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        wc = win32gui.WNDCLASS()
        wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
        wc.lpfnWndProc = _wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        try:
            win32gui.RegisterClass(wc)
        except Exception:
            pass

        ex_style = (
            win32con.WS_EX_LAYERED
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE
        )
        hwnd = win32gui.CreateWindowEx(
            ex_style,
            class_name,
            "Пятница Dynamic Island",
            win32con.WS_POPUP,
            0,
            0,
            240,
            60,
            0,
            0,
            hinst,
            None,
        )
        register_own_hwnd(hwnd)
        return hwnd

    def _blit_layered(self, img: Image.Image, x: int, y: int, opacity: float = 1.0) -> None:
        if not self._hwnd:
            return
        w, h = img.size
        raw_bgra = img.tobytes("raw", "BGRa")
        master_alpha = max(0, min(255, int(round(opacity * 255))))

        screen_dc = _user32.GetDC(None)
        mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits:
            _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(None, screen_dc)
            return

        old_bmp = _gdi32.SelectObject(mem_dc, hbmp)
        try:
            ctypes.memmove(bits, raw_bgra, len(raw_bgra))
            pt_dst = _POINT(int(x), int(y))
            sz = _SIZE(int(w), int(h))
            pt_src = _POINT(0, 0)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, master_alpha, AC_SRC_ALPHA)
            _user32.UpdateLayeredWindow(
                self._hwnd,
                screen_dc,
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                mem_dc,
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
        finally:
            _gdi32.SelectObject(mem_dc, old_bmp)
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(None, screen_dc)

    def _run_loop(self, ready: threading.Event) -> None:
        try:
            self._hwnd = self._create_window()
        except Exception:
            self._hwnd = 0
        ready.set()
        if not self._hwnd:
            return

        side_pad = int(round(14 * self._scale))
        bot_pad = int(round(14 * self._scale))
        stiffness = 300.0
        damping = 24.0
        last_tick = time.perf_counter()

        try:
            while not self._stop_event.is_set():
                win32gui.PumpWaitingMessages()

                queued_cmds: list[tuple[str, Any]] = []
                try:
                    while True:
                        queued_cmds.append(self._cmd_queue.get_nowait())
                except queue.Empty:
                    pass

                for idx_cmd, (cmd, payload) in enumerate(queued_cmds):
                    if cmd == "quit":
                        return
                    if cmd == "show" and idx_cmd + 1 < len(queued_cmds) and queued_cmds[idx_cmd + 1][0] == "show":
                        continue
                    if cmd in {"show", "show_confirm"}:
                        if cmd == "show_confirm":
                            text, on_decide, auto_ms = payload
                            state = "confirm"
                            elapsed_ms = 0.0
                            self._confirm_callback = on_decide
                        else:
                            state, text, auto_ms, elapsed_ms = payload
                            if state != "confirm":
                                self._confirm_callback = None
                                self._btn_yes_rect = None
                                self._btn_no_rect = None
                        self._state = state
                        self._text = text
                        self._elapsed_ms = float(elapsed_ms or 0.0)
                        self._auto_hide_dur = (auto_ms / 1000.0) if auto_ms > 0 else 0.0
                        self._auto_hide_at = (
                            time.monotonic() + self._auto_hide_dur if auto_ms > 0 else 0.0
                        )
                        app_cfg = self._get_cached_appearance(force=not self._visible)
                        tw, th, lines = self._compute_layout(state, text, self._elapsed_ms)
                        scale_mult = max(0.80, min(1.35, float(app_cfg.get("island_scale", 100)) / 100.0))
                        self._target_w = tw * scale_mult
                        self._target_h = th * scale_mult
                        self._wrapped_lines = lines
                        self._hiding = False
                        if not self._visible:
                            self._cur_w = 96.0 * self._scale
                            self._cur_h = 2.0
                            self._vel_w = 0.0
                            self._vel_h = 260.0 * self._scale
                            self._visible = True
                            self._needs_show = True
                    elif cmd == "clear_confirm":
                        self._confirm_callback = None
                        self._btn_yes_rect = None
                        self._btn_no_rect = None
                        if self._state == "confirm" and self._visible and not self._hiding:
                            self._hiding = True
                            self._auto_hide_at = 0.0
                            self._target_h = 0.0
                            self._target_w = 88.0 * self._scale
                    elif cmd == "hide":
                        self._confirm_callback = None
                        self._btn_yes_rect = None
                        self._btn_no_rect = None
                        if self._visible and not self._hiding:
                            self._hiding = True
                            self._auto_hide_at = 0.0
                            self._target_h = 0.0
                            self._target_w = 88.0 * self._scale

                if not self._visible:
                    self._wake_event.wait(timeout=0.5)
                    self._wake_event.clear()
                    last_tick = time.perf_counter()
                    continue

                now_mono = time.monotonic()
                if self._auto_hide_at > 0 and now_mono >= self._auto_hide_at and not self._hiding:
                    self._hiding = True
                    self._auto_hide_at = 0.0
                    self._target_h = 0.0
                    self._target_w = 88.0 * self._scale

                frame_start = time.perf_counter()
                now_perf = frame_start
                dt = min(0.033, max(0.008, now_perf - last_tick))
                last_tick = now_perf

                # 2nd-order damped-spring physics (crisp pop & retract)
                acc_w = (self._target_w - self._cur_w) * stiffness - self._vel_w * damping
                self._vel_w += acc_w * dt
                self._cur_w = max(72.0 * self._scale, self._cur_w + self._vel_w * dt)

                acc_h = (self._target_h - self._cur_h) * stiffness - self._vel_h * damping
                self._vel_h += acc_h * dt
                self._cur_h = max(0.0, self._cur_h + self._vel_h * dt)

                if abs(self._target_w - self._cur_w) < 0.8 and abs(self._vel_w) < 8.0:
                    self._cur_w = self._target_w
                    self._vel_w = 0.0
                if abs(self._target_h - self._cur_h) < 0.8 and abs(self._vel_h) < 8.0:
                    self._cur_h = self._target_h
                    self._vel_h = 0.0

                if self._hiding and self._cur_h <= 2.5:
                    self._visible = False
                    self._hiding = False
                    self._needs_show = False
                    self._vel_w = 0.0
                    self._vel_h = 0.0
                    win32gui.ShowWindow(self._hwnd, SW_HIDE)
                    self._wake_event.clear()
                    continue

                timed_prog = (
                    max(0.0, min(1.0, (self._auto_hide_at - now_mono) / self._auto_hide_dur))
                    if (self._state in {"dialog", "done", "warning", "confirm", "subtitle"} and self._auto_hide_dur > 0 and self._auto_hide_at > 0)
                    else 1.0
                )
                target_lvl = self._audio_level if self._state in {"listening", "dialog", "speaking"} else 0.0
                alpha_lvl = 0.45 if target_lvl > self._smooth_level else 0.18
                self._smooth_level += alpha_lvl * (target_lvl - self._smooth_level)
                app_cfg = self._get_cached_appearance(force=self._needs_show)
                fast_motion = abs(self._target_w - self._cur_w) > 1.5 or abs(self._target_h - self._cur_h) > 1.5
                img = self.render_frame_image(
                    state=self._state,
                    lines=self._wrapped_lines,
                    width=int(round(self._cur_w)),
                    height=int(round(self._cur_h)),
                    phase=now_mono,
                    elapsed_ms=self._elapsed_ms,
                    side_pad=side_pad,
                    bot_pad=bot_pad,
                    progress=timed_prog,
                    audio_level=self._smooth_level,
                    appearance=app_cfg,
                    fast_motion=fast_motion,
                )
                sw = win32api.GetSystemMetrics(0)
                sh = win32api.GetSystemMetrics(1)
                x = (sw - img.width) // 2
                pos = str(app_cfg.get("island_position") or "top").strip().lower()
                y = max(0, sh - img.height - int(round(48 * self._scale))) if pos == "bottom" else 0
                alpha_f = max(0.65, min(1.0, float(app_cfg.get("island_opacity", 94)) / 100.0))
                self._blit_layered(img, x, y, alpha_f)
                if self._needs_show:
                    self._needs_show = False
                    win32gui.SetWindowPos(
                        self._hwnd,
                        win32con.HWND_TOPMOST,
                        0,
                        0,
                        0,
                        0,
                        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                    )
                    win32gui.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)

                time.sleep(max(0.003, 0.0166 - (time.perf_counter() - frame_start)))
        finally:
            if self._hwnd:
                try:
                    win32gui.DestroyWindow(self._hwnd)
                except Exception:
                    pass
                self._hwnd = 0
