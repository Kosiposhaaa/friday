"""Screen Region Capture ('Обведи и прикажи' — S2) with frozen dimmed multi-monitor overlay."""

from __future__ import annotations

import io
import threading
import tkinter as tk
from typing import Any

from PIL import Image, ImageEnhance, ImageGrab, ImageTk

from friday.config import get_ui_appearance
from friday.tools.win32_utils import get_virtual_screen_xywh, load_win32_dll

_CAPTURE_LOCK = threading.Lock()


def crop_image_region(
    img: Image.Image,
    box: tuple[int, int, int, int],
    max_dim: int = 1600,
) -> bytes:
    """Crop a normalized region from img, downscale if > max_dim, and encode as RGB JPEG bytes."""
    x1, y1, x2, y2 = box
    left, right = sorted((int(round(x1)), int(round(x2))))
    top, bottom = sorted((int(round(y1)), int(round(y2))))

    iw, ih = img.size
    left = max(0, min(iw, left))
    right = max(0, min(iw, right))
    top = max(0, min(ih, top))
    bottom = max(0, min(ih, bottom))

    w = right - left
    h = bottom - top
    if w < 8 or h < 8:
        raise ValueError("Selected region is too small (< 8x8 px).")

    cropped = img.crop((left, top, right, bottom)).convert("RGB")
    if max(w, h) > max_dim:
        scale = float(max_dim) / float(max(w, h))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    cropped.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


def _virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (vx, vy, vw, vh) for the full Windows virtual desktop."""
    return get_virtual_screen_xywh()


def capture_screen_region_interactive(timeout_sec: float = 45.0) -> dict[str, Any] | None:
    """Freeze the screen in a dimmed borderless overlay so the user can drag-select a region.

    Returns dict with keys: bytes, mime, width, height, box; or None if cancelled/busy.
    """
    if not _CAPTURE_LOCK.acquire(blocking=False):
        return None

    result_box: list[dict[str, Any] | None] = [None]

    def _run_tk() -> None:
        root: tk.Tk | None = None
        try:
            vx, vy, vw, vh = _virtual_screen_bounds()
            raw_img = ImageGrab.grab(all_screens=True).convert("RGB")
            img_w, img_h = raw_img.size
            if vw <= 0 or vh <= 0:
                vw, vh = img_w, img_h

            dim_img = ImageEnhance.Brightness(raw_img).enhance(0.45)
            accent = str(get_ui_appearance().get("accent") or "#e4e4e7")
            if not (len(accent) == 7 and accent.startswith("#")):
                accent = "#e4e4e7"

            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.geometry(f"{img_w}x{img_h}{vx:+d}{vy:+d}")
            root.configure(bg="#000000", cursor="crosshair")
            root.update_idletasks()
            try:
                user32 = load_win32_dll("user32")
                hwnd = int(root.winfo_id())
                if hwnd:
                    # HWND_TOPMOST = -1, SWP_SHOWWINDOW = 0x0040
                    user32.SetWindowPos(hwnd, -1, int(vx), int(vy), int(img_w), int(img_h), 0x0040)
            except Exception:
                pass
            root.lift()
            root.focus_force()

            canvas = tk.Canvas(
                root,
                width=img_w,
                height=img_h,
                highlightthickness=0,
                bd=0,
                bg="#000000",
                cursor="crosshair",
            )
            canvas.pack(fill="both", expand=True)

            tk_dim = ImageTk.PhotoImage(dim_img, master=root)
            canvas.create_image(0, 0, anchor="nw", image=tk_dim)

            hint_x = (
                max(220, min(img_w - 220, -vx + 960))
                if vx < 0
                else max(220, min(img_w - 220, img_w // 2))
            )
            hint_bg = canvas.create_rectangle(
                hint_x - 210, 18, hint_x + 210, 50,
                fill="#111116", outline=accent, width=1,
            )
            hint_txt = canvas.create_text(
                hint_x, 34,
                text="Обведи область экрана  •  Esc или ПКМ — отмена",
                fill="#f4f4f5",
                font=("Segoe UI", 10, "bold"),
            )

            state: dict[str, Any] = {
                "start": None,
                "rect_id": None,
                "crop_id": None,
                "crop_photo": None,
                "badge_bg": None,
                "badge_txt": None,
            }

            def _cancel(_ev: Any = None) -> None:
                result_box[0] = None
                try:
                    if root is not None:
                        root.destroy()
                except Exception:
                    pass

            def _on_press(ev: Any) -> None:
                state["start"] = (int(ev.x), int(ev.y))
                canvas.itemconfigure(hint_bg, state="hidden")
                canvas.itemconfigure(hint_txt, state="hidden")

            def _on_drag(ev: Any) -> None:
                if not state["start"]:
                    return
                x0, y0 = state["start"]
                x1, y1 = int(ev.x), int(ev.y)
                left, right = sorted((max(0, min(img_w, x0)), max(0, min(img_w, x1))))
                top, bottom = sorted((max(0, min(img_h, y0)), max(0, min(img_h, y1))))
                w, h = right - left, bottom - top

                for k in ("crop_id", "rect_id", "badge_bg", "badge_txt"):
                    if state[k] is not None:
                        canvas.delete(state[k])
                        state[k] = None

                if w >= 4 and h >= 4:
                    bright = raw_img.crop((left, top, right, bottom))
                    photo = ImageTk.PhotoImage(bright, master=root)
                    state["crop_photo"] = photo
                    state["crop_id"] = canvas.create_image(left, top, anchor="nw", image=photo)
                    state["rect_id"] = canvas.create_rectangle(
                        left, top, right, bottom, outline=accent, width=2
                    )
                    lbl = f"{w} × {h}"
                    by = top - 16 if top > 28 else bottom + 16
                    bx = min(max(left + 44, 48), img_w - 48)
                    state["badge_bg"] = canvas.create_rectangle(
                        bx - 42, by - 11, bx + 42, by + 11,
                        fill="#111116", outline=accent, width=1,
                    )
                    state["badge_txt"] = canvas.create_text(
                        bx, by, text=lbl, fill="#f4f4f5", font=("Segoe UI", 9, "bold")
                    )

            def _on_release(ev: Any) -> None:
                if not state["start"]:
                    _cancel()
                    return
                x0, y0 = state["start"]
                x1, y1 = int(ev.x), int(ev.y)
                try:
                    jpg = crop_image_region(raw_img, (x0, y0, x1, y1))
                    left, right = sorted((max(0, min(img_w, x0)), max(0, min(img_w, x1))))
                    top, bottom = sorted((max(0, min(img_h, y0)), max(0, min(img_h, y1))))
                    result_box[0] = {
                        "bytes": jpg,
                        "mime": "image/jpeg",
                        "width": right - left,
                        "height": bottom - top,
                        "box": (left, top, right, bottom),
                    }
                except ValueError:
                    result_box[0] = None
                try:
                    if root is not None:
                        root.destroy()
                except Exception:
                    pass

            canvas.bind("<ButtonPress-1>", _on_press)
            canvas.bind("<B1-Motion>", _on_drag)
            canvas.bind("<ButtonRelease-1>", _on_release)
            canvas.bind("<Button-3>", _cancel)
            root.bind("<Escape>", _cancel)
            root.after(int(max(5.0, float(timeout_sec)) * 1000), _cancel)

            root.mainloop()
        except Exception:
            result_box[0] = None
        finally:
            if root is not None:
                try:
                    root.destroy()
                except Exception:
                    pass

    try:
        worker = threading.Thread(target=_run_tk, name="friday-region-capture", daemon=True)
        worker.start()
        worker.join(timeout=float(timeout_sec) + 3.0)
        return result_box[0]
    finally:
        _CAPTURE_LOCK.release()
