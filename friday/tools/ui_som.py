"""Set-of-Mark screenshot annotation and Quest Marker highlight helpers."""

from __future__ import annotations

import io
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont


def norm_bbox_to_screen_rect(
    bbox: list[float] | tuple[float, ...],
    window_rect: tuple[int, int, int, int] | list[int],
) -> tuple[int, int, int, int]:
    """Map normalized 0..1000 [x1, y1, x2, y2] (or [y1,x1,...] caller-ordered [x1,y1,x2,y2]) to screen pixels."""
    if len(bbox) != 4 or len(window_rect) != 4:
        raise ValueError("Expected 4-element bbox and window_rect.")
    wl, wt, wr, wb = [int(v) for v in window_rect]
    ww = max(10, wr - wl)
    wh = max(10, wb - wt)

    nx1, ny1, nx2, ny2 = [max(0.0, min(1000.0, float(v))) for v in bbox]
    lx, rx = sorted((nx1, nx2))
    ty, by = sorted((ny1, ny2))

    sx1 = wl + int(round((lx / 1000.0) * ww))
    sy1 = wt + int(round((ty / 1000.0) * wh))
    sx2 = wl + int(round((rx / 1000.0) * ww))
    sy2 = wt + int(round((by / 1000.0) * wh))

    if (sx2 - sx1) < 12:
        mid_x = (sx1 + sx2) // 2
        sx1, sx2 = mid_x - 6, mid_x + 6
    if (sy2 - sy1) < 12:
        mid_y = (sy1 + sy2) // 2
        sy1, sy2 = mid_y - 6, mid_y + 6
    return (sx1, sy1, sx2, sy2)


def _load_som_font(size_px: int = 12) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in ("C:/Windows/Fonts/seguisb.ttf", "C:/Windows/Fonts/arialbd.ttf"):
        try:
            return ImageFont.truetype(path, size_px)
        except Exception:
            pass
    return ImageFont.load_default()


def annotate_som_image(
    img: Image.Image,
    elements: list[dict[str, Any]],
    window_rect: tuple[int, int, int, int],
    scale: float = 1.0,
    max_marks: int = 45,
) -> tuple[bytes, dict[int, dict[str, Any]], str]:
    """Draw numbered Set-of-Mark badges [1..N] onto screenshot copy and return (jpeg_bytes, marks, text)."""
    canvas = img.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    font = _load_som_font(11)

    wl, wt, wr, wb = [int(v) for v in window_rect]
    win_w = max(1, wr - wl)
    win_area = max(1, win_w * (wb - wt))

    marks: dict[int, dict[str, Any]] = {}
    lines: list[str] = []
    badge_idx = 0

    for item in elements:
        if badge_idx >= max_marks:
            break
        rect = item.get("rect")
        if not rect or len(rect) != 4:
            continue
        rl, rt, rr, rb = [int(v) for v in rect]
        rw = rr - rl
        rh = rb - rt
        if rw < 6 or rh < 6:
            continue
        if (rw * rh) > win_area * 0.75:
            continue
        if item.get("control_type") == "EditControl" and rw > win_w * 0.45 and rh < 80:
            continue

        ix0 = max(0, min(canvas.width - 2, int(round((rl - wl) * scale))))
        iy0 = max(0, min(canvas.height - 2, int(round((rt - wt) * scale))))
        ix1 = max(ix0 + 2, min(canvas.width - 1, int(round((rr - wl) * scale))))
        iy1 = max(iy0 + 2, min(canvas.height - 1, int(round((rb - wt) * scale))))

        badge_idx += 1
        marks[badge_idx] = dict(item)
        lbl = str(item.get("name") or "(без названия)").strip()
        short_type = str(item.get("short_type") or "Control")
        lines.append(f"[{badge_idx}] {short_type} \"{lbl}\" @({item.get('x')}, {item.get('y')})")

        draw.rectangle([ix0, iy0, ix1, iy1], outline=(250, 204, 21), width=2)
        tag = str(badge_idx)
        tb = draw.textbbox((0, 0), tag, font=font)
        tw = max(10, tb[2] - tb[0])
        th = max(10, tb[3] - tb[1])
        bx0 = max(0, min(canvas.width - tw - 8, ix0))
        by0 = max(0, iy0 - th - 6 if iy0 >= th + 8 else iy0)
        bx1 = min(canvas.width - 1, bx0 + tw + 7)
        by1 = min(canvas.height - 1, by0 + th + 4)
        draw.rectangle([bx0, by0, bx1, by1], fill=(250, 204, 21), outline=(15, 23, 42), width=1)
        draw.text((bx0 + 3, by0 + 1 - tb[1]), tag, font=font, fill=(15, 23, 42))

    if badge_idx < 4:
        for frac in (200, 400, 600, 800):
            gx = int(round((frac / 1000.0) * canvas.width))
            gy = int(round((frac / 1000.0) * canvas.height))
            draw.line([(gx, 0), (gx, 10)], fill=(34, 211, 238), width=2)
            draw.line([(0, gy), (10, gy)], fill=(34, 211, 238), width=2)
            draw.text((gx + 3, 2), f"X{frac}", font=font, fill=(34, 211, 238))
            draw.text((3, gy + 2), f"Y{frac}", font=font, fill=(34, 211, 238))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=76, optimize=True)
    return buf.getvalue(), marks, "\n".join(lines)


def capture_active_window_som(
    filter_query: str = "",
    target_hwnd: int | None = None,
    full_screen: bool = False,
    max_marks: int = 45,
) -> dict[str, Any]:
    """Capture a Set-of-Mark annotated JPEG screenshot of the active/target window without clicking."""
    from PIL import ImageGrab
    import friday.tools.ui_inspector as _ui

    started = time.perf_counter()
    if target_hwnd is not None and int(target_hwnd) > 0:
        hwnd = int(target_hwnd)
        title = (_ui.win32gui.GetWindowText(hwnd) or "").strip()
    elif full_screen:
        fg = _ui.win32gui.GetForegroundWindow()
        hwnd = int(fg or 0)
        title = (_ui.win32gui.GetWindowText(hwnd) or "").strip() if hwnd else "Экран"
    else:
        try:
            target = _ui.ensure_external_foreground()
            hwnd = int(target["hwnd"])
            title = str(target.get("title") or "").strip()
        except RuntimeError as exc:
            return {"error": str(exc)}

    if full_screen:
        vl, vt, vr, vb = _ui._get_virtual_screen_bounds()
        try:
            img = ImageGrab.grab(bbox=(vl, vt, vr, vb), all_screens=True)
        except Exception:
            img = ImageGrab.grab(all_screens=False)
            vl, vt, vr, vb = 0, 0, img.width, img.height
        left, top, right, bottom = vl, vt, vr, vb
    else:
        if not hwnd or not _ui.win32gui.IsWindow(hwnd):
            return {"error": "Нет активного окна для Set-of-Mark скриншота."}
        left, top, right, bottom = _ui.win32gui.GetWindowRect(hwnd)
        vl, vt, vr, vb = _ui._get_virtual_screen_bounds()
        left = max(vl, min(vr - 10, left))
        top = max(vt, min(vb - 10, top))
        right = max(left + 10, min(vr, right))
        bottom = max(top + 10, min(vb, bottom))
        try:
            img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
        except Exception:
            img = ImageGrab.grab(bbox=(left, top, right, bottom))

    orig_w, orig_h = img.size
    max_w = 1024
    if orig_w > max_w:
        scale = max_w / float(orig_w)
        img = img.resize((max_w, max(1, int(orig_h * scale))), Image.Resampling.BILINEAR)
    else:
        scale = 1.0

    scan_res = _ui.scan_active_window_ui(filter_query=filter_query, target_hwnd=hwnd if hwnd else None)
    elements = [dict(v) for v in _ui._ELEMENT_CACHE.values()] if "error" not in scan_res else []

    win_rect = (left, top, right, bottom)
    jpeg_bytes, marks, marks_text = _ui.annotate_som_image(
        img=img,
        elements=elements,
        window_rect=win_rect,
        scale=scale,
        max_marks=max_marks,
    )

    _ui._SOM_MARK_CACHE.clear()
    _ui._SOM_MARK_CACHE.update(marks)
    _ui._SOM_META.clear()
    _ui._SOM_META.update(
        {
            "hwnd": hwnd,
            "window_title": title,
            "window_rect": list(win_rect),
            "scale": round(scale, 4),
        }
    )

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    return {
        "status": "ok",
        "hwnd": hwnd,
        "window_title": title,
        "window_rect": list(win_rect),
        "image_size": [img.width, img.height],
        "scale": round(scale, 4),
        "marks_count": len(marks),
        "som_marks": marks_text[:3400],
        "capture_ms": elapsed_ms,
        "hint": (
            "На скриншоте нарисованы жёлтые номера [1..N] поверх UI-элементов. "
            "Используй номера [N] из кэша UIA/SoM или точные координаты элементов."
        ),
        "_image_jpeg": jpeg_bytes,
    }


    return {"error": "Укажи query, element_id или координаты (x, y) для подсветки."}
