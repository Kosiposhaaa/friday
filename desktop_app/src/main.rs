#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::ffi::c_void;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};

use tao::dpi::LogicalSize;
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::window::{Theme, WindowBuilder};
use wry::{PageLoadEvent, WebViewBuilder};

#[derive(Debug, Clone, Copy)]
enum UserEvent {
    Minimize,
    ToggleMaximize,
    Close,
    Drag,
    Resize(usize),
    SetAlwaysOnTop(bool),
    Ready,
}

fn parse_resize_ht(edge: &str) -> Option<usize> {
    match edge.trim().to_ascii_lowercase().as_str() {
        "w" => Some(10),   // HTLEFT
        "e" => Some(11),   // HTRIGHT
        "n" => Some(12),   // HTTOP
        "nw" => Some(13),  // HTTOPLEFT
        "ne" => Some(14),  // HTTOPRIGHT
        "s" => Some(15),   // HTBOTTOM
        "sw" => Some(16),  // HTBOTTOMLEFT
        "se" => Some(17),  // HTBOTTOMRIGHT
        _ => None,
    }
}

#[cfg(target_os = "windows")]
fn start_win32_nc_drag(window: &tao::window::Window, ht_code: usize) {
    use tao::platform::windows::WindowExtWindows;

    #[repr(C)]
    struct Point {
        x: i32,
        y: i32,
    }

    #[link(name = "user32")]
    extern "system" {
        fn GetCursorPos(lp_point: *mut Point) -> i32;
        fn ReleaseCapture() -> i32;
        fn SendMessageW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
    }

    let hwnd = window.hwnd() as isize;
    if hwnd == 0 {
        return;
    }
    unsafe {
        let mut pt = Point { x: 0, y: 0 };
        if GetCursorPos(&mut pt) != 0 {
            let lx = (pt.x as i16) as u16 as isize;
            let ly = (pt.y as i16) as u16 as isize;
            let lparam = (ly << 16) | lx;
            ReleaseCapture();
            // WM_NCLBUTTONDOWN = 0x00A1
            SendMessageW(hwnd, 0x00A1, ht_code, lparam);
        }
    }
}

#[cfg(not(target_os = "windows"))]
fn start_win32_nc_drag(_window: &tao::window::Window, _ht_code: usize) {}

fn find_icon_path() -> Option<PathBuf> {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let direct = dir.join("friday.ico");
            if direct.is_file() {
                return Some(direct);
            }
        }
        let mut cur = exe.parent();
        for _ in 0..5 {
            if let Some(dir) = cur {
                let cand = dir.join("cache").join("friday_icon.ico");
                if cand.is_file() {
                    return Some(cand);
                }
                cur = dir.parent();
            } else {
                break;
            }
        }
    }
    let cwd_cand = PathBuf::from("cache").join("friday_icon.ico");
    if cwd_cand.is_file() {
        return Some(cwd_cand);
    }
    None
}

#[cfg(target_os = "windows")]
fn set_process_app_user_model_id() {
    #[link(name = "shell32")]
    extern "system" {
        fn SetCurrentProcessExplicitAppUserModelID(app_id: *const u16) -> i32;
    }
    use std::os::windows::ffi::OsStrExt;
    let wide: Vec<u16> = std::ffi::OsStr::new("Friday.AI.Assistant")
        .encode_wide()
        .chain(std::iter::once(0))
        .collect();
    unsafe {
        let _ = SetCurrentProcessExplicitAppUserModelID(wide.as_ptr());
    }
}

#[cfg(not(target_os = "windows"))]
fn set_process_app_user_model_id() {}

#[cfg(target_os = "windows")]
fn apply_window_icon(hwnd: isize) {
    use std::os::windows::ffi::OsStrExt;

    static ICON_APPLIED: AtomicBool = AtomicBool::new(false);
    if hwnd == 0 || ICON_APPLIED.load(Ordering::Acquire) {
        return;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleW(lp_module_name: *const u16) -> isize;
    }

    #[link(name = "user32")]
    extern "system" {
        fn GetSystemMetrics(n_index: i32) -> i32;
        fn LoadImageW(
            hinst: isize,
            name: *const u16,
            img_type: u32,
            cx: i32,
            cy: i32,
            fu_load: u32,
        ) -> isize;
        fn SendMessageW(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize;
        #[cfg(target_pointer_width = "64")]
        fn SetClassLongPtrW(hwnd: isize, n_index: i32, dw_new_long: isize) -> isize;
        #[cfg(not(target_pointer_width = "64"))]
        fn SetClassLongW(hwnd: isize, n_index: i32, dw_new_long: isize) -> isize;
    }

    unsafe {
        let big_cx = GetSystemMetrics(11).max(32); // SM_CXICON
        let big_cy = GetSystemMetrics(12).max(32); // SM_CYICON
        let sm_cx = GetSystemMetrics(49).max(16);  // SM_CXSMICON
        let sm_cy = GetSystemMetrics(50).max(16);  // SM_CYSMICON

        let hmod = GetModuleHandleW(std::ptr::null());
        // Resource ID #1 embedded by build.rs
        let mut hicon_big = LoadImageW(hmod, 1usize as *const u16, 1, big_cx, big_cy, 0);
        let mut hicon_small = LoadImageW(hmod, 1usize as *const u16, 1, sm_cx, sm_cy, 0);

        if hicon_big == 0 || hicon_small == 0 {
            if let Some(ico_path) = find_icon_path() {
                let wide: Vec<u16> = ico_path
                    .as_os_str()
                    .encode_wide()
                    .chain(std::iter::once(0))
                    .collect();
                if hicon_big == 0 {
                    // IMAGE_ICON=1, LR_LOADFROMFILE=0x10
                    hicon_big = LoadImageW(0, wide.as_ptr(), 1, big_cx, big_cy, 0x0010);
                }
                if hicon_small == 0 {
                    hicon_small = LoadImageW(0, wide.as_ptr(), 1, sm_cx, sm_cy, 0x0010);
                }
            }
        }

        if hicon_small != 0 {
            SendMessageW(hwnd, 0x0080, 0, hicon_small); // ICON_SMALL
            #[cfg(target_pointer_width = "64")]
            SetClassLongPtrW(hwnd, -34, hicon_small); // GCLP_HICONSM
            #[cfg(not(target_pointer_width = "64"))]
            SetClassLongW(hwnd, -34, hicon_small);
        }
        if hicon_big != 0 {
            SendMessageW(hwnd, 0x0080, 1, hicon_big); // ICON_BIG
            #[cfg(target_pointer_width = "64")]
            SetClassLongPtrW(hwnd, -14, hicon_big); // GCLP_HICON
            #[cfg(not(target_pointer_width = "64"))]
            SetClassLongW(hwnd, -14, hicon_big);
        }
        if hicon_big != 0 || hicon_small != 0 {
            ICON_APPLIED.store(true, Ordering::Release);
        }
    }
}

#[cfg(target_os = "windows")]
fn apply_win11_polish(window: &tao::window::Window) -> bool {
    use tao::platform::windows::WindowExtWindows;

    #[repr(C)]
    struct Margins {
        cx_left_width: i32,
        cx_right_width: i32,
        cy_top_height: i32,
        cy_bottom_height: i32,
    }

    #[link(name = "dwmapi")]
    extern "system" {
        fn DwmSetWindowAttribute(
            hwnd: isize,
            dw_attribute: u32,
            pv_attribute: *const c_void,
            cb_attribute: u32,
        ) -> i32;
        fn DwmExtendFrameIntoClientArea(hwnd: isize, p_mar_inset: *const Margins) -> i32;
    }

    #[link(name = "user32")]
    extern "system" {
        fn SetWindowPos(
            hwnd: isize,
            hwnd_insert_after: isize,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            u_flags: u32,
        ) -> i32;
    }

    let hwnd = window.hwnd() as isize;
    if hwnd == 0 {
        return false;
    }

    let mut has_acrylic = false;
    unsafe {
        // DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        let dark: i32 = 1;
        DwmSetWindowAttribute(
            hwnd,
            20,
            (&dark as *const i32).cast(),
            std::mem::size_of::<i32>() as u32,
        );
        // DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        let round: i32 = 2;
        DwmSetWindowAttribute(
            hwnd,
            33,
            (&round as *const i32).cast(),
            std::mem::size_of::<i32>() as u32,
        );
        // DWMWA_BORDER_COLOR = 34, DWMWA_COLOR_NONE = 0xFFFFFFFE (truly frameless edge)
        let border_col: u32 = 0xFFFF_FFFE;
        DwmSetWindowAttribute(
            hwnd,
            34,
            (&border_col as *const u32).cast(),
            std::mem::size_of::<u32>() as u32,
        );
        // DWMWA_SYSTEMBACKDROP_TYPE = 38, DWMSBT_TRANSIENTWINDOW (Acrylic) = 3 (Win11 22H2+)
        let backdrop: i32 = 3;
        let hr = DwmSetWindowAttribute(
            hwnd,
            38,
            (&backdrop as *const i32).cast(),
            std::mem::size_of::<i32>() as u32,
        );
        if hr == 0 {
            has_acrylic = true;
            // Extend glass frame into full client area only when Win11 Acrylic backdrop succeeded
            let margins = Margins {
                cx_left_width: -1,
                cx_right_width: -1,
                cy_top_height: -1,
                cy_bottom_height: -1,
            };
            DwmExtendFrameIntoClientArea(hwnd, &margins);
        }
        // SWP_FRAMECHANGED (0x0020) | SWP_NOACTIVATE (0x0010) | SWP_NOZORDER (0x0004) | SWP_NOMOVE (0x0002) | SWP_NOSIZE (0x0001)
        SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0037);
    }
    apply_window_icon(hwnd);
    strip_native_caption_buttons(window);
    has_acrylic
}

#[cfg(target_os = "windows")]
fn strip_native_caption_buttons(window: &tao::window::Window) {
    use tao::platform::windows::WindowExtWindows;

    #[link(name = "user32")]
    extern "system" {
        fn GetWindowLongW(hwnd: isize, n_index: i32) -> i32;
        fn SetWindowLongW(hwnd: isize, n_index: i32, dw_new_long: i32) -> i32;
        fn SetWindowPos(
            hwnd: isize,
            hwnd_insert_after: isize,
            x: i32,
            y: i32,
            cx: i32,
            cy: i32,
            u_flags: u32,
        ) -> i32;
    }

    let hwnd = window.hwnd() as isize;
    if hwnd == 0 {
        return;
    }
    unsafe {
        // WS_SYSMENU = 0x0008_0000
        let style = GetWindowLongW(hwnd, -16);
        if (style & 0x0008_0000) != 0 {
            SetWindowLongW(hwnd, -16, style & !0x0008_0000);
            // SWP_FRAMECHANGED | SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOMOVE | SWP_NOSIZE
            SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0037);
        }
    }
}

#[cfg(not(target_os = "windows"))]
fn strip_native_caption_buttons(_window: &tao::window::Window) {}

#[cfg(not(target_os = "windows"))]
fn apply_win11_polish(_window: &tao::window::Window) -> bool {
    false
}

const INIT_SCRIPT: &str = r#"
(function() {
  if (!window.pywebview) {
    window.pywebview = {
      api: {
        minimize: function() { window.ipc.postMessage('minimize'); },
        toggle_maximize: function() { window.ipc.postMessage('toggle_maximize'); },
        close: function() { window.ipc.postMessage('close'); },
        start_resize: function(edge) { window.ipc.postMessage('resize:' + String(edge || '')); },
        start_drag: function() { window.ipc.postMessage('drag'); },
        set_always_on_top: function(on) { window.ipc.postMessage(on ? 'pin:1' : 'pin:0'); }
      }
    };
  }
  if (!window.winMinimize) window.winMinimize = function() { window.pywebview.api.minimize(); };
  if (!window.winToggleMax) window.winToggleMax = function() { window.pywebview.api.toggle_maximize(); };
  if (!window.winClose) window.winClose = function() { window.pywebview.api.close(); };
  if (!window.winStartResize) window.winStartResize = function(edge) { window.pywebview.api.start_resize(edge); };
  if (document.documentElement) {
    document.documentElement.classList.add('is-desktop-app');
  }
  function notifyReady() {
    if (document.body) {
      document.body.classList.add('is-desktop-app', 'app-ready');
    }
    setTimeout(function() {
      try { window.ipc.postMessage('ready'); } catch (_e) {}
    }, 50);
    setTimeout(function() {
      if (document.documentElement) {
        document.documentElement.classList.add('win-entered');
      }
    }, 700);
  }
  function enableDesktopClass() {
    if (document.body) {
      document.body.classList.add('is-desktop-app');
    }
    if (document.readyState === 'complete') {
      notifyReady();
    } else {
      window.addEventListener('load', notifyReady, { once: true });
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', enableDesktopClass);
  } else {
    enableDesktopClass();
  }
  document.addEventListener('mousedown', function(ev) {
    if (ev.button !== 0 || ev.detail >= 2) return;
    if (ev.target.closest('button, input, select, textarea, a, [data-no-drag]')) return;
    if (ev.target.closest('.pywebview-drag-region')) {
      ev.preventDefault();
      window.ipc.postMessage('drag');
    }
  });
})();
"#;

fn main() {
    set_process_app_user_model_id();
    if std::env::var_os("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS").is_none() {
        std::env::set_var(
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "--disable-extensions --disable-background-networking --disable-sync --disable-component-update --disable-features=msEdgeSidebarV2,Translate,OptimizationHints,MediaRouter --disable-gpu-rasterization --disable-accelerated-2d-canvas --disable-accelerated-video-decode --disable-gpu-shader-disk-cache --num-raster-threads=1 --js-flags=--max-old-space-size=96 --renderer-process-limit=1",
        );
    }

    let url = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "http://127.0.0.1:18766".to_string());

    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let page_proxy = event_loop.create_proxy();

    let window = WindowBuilder::new()
        .with_title("Пятница")
        .with_inner_size(LogicalSize::new(980.0, 680.0))
        .with_min_inner_size(LogicalSize::new(380.0, 480.0))
        .with_decorations(false)
        .with_theme(Some(Theme::Dark))
        .with_background_color((14, 14, 18, 255))
        .with_visible(false)
        .with_resizable(true)
        .build(&event_loop)
        .expect("Failed to create settings window");

    let has_acrylic = apply_win11_polish(&window);

    let fallback_proxy = proxy.clone();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(3500));
        let _ = fallback_proxy.send_event(UserEvent::Ready);
    });

    let webview = match WebViewBuilder::new()
        .with_url(&url)
        .with_transparent(has_acrylic)
        .with_clipboard(true)
        .with_initialization_script_for_main_only(INIT_SCRIPT, false)
        .with_on_page_load_handler(move |ev, _| {
            if matches!(ev, PageLoadEvent::Finished) {
                let p = page_proxy.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(120));
                    let _ = p.send_event(UserEvent::Ready);
                });
            }
        })
        .with_ipc_handler(move |req| {
            let msg = req.body().as_str();
            if msg == "ready" {
                let _ = proxy.send_event(UserEvent::Ready);
            } else if msg == "minimize" {
                let _ = proxy.send_event(UserEvent::Minimize);
            } else if msg == "toggle_maximize" {
                let _ = proxy.send_event(UserEvent::ToggleMaximize);
            } else if msg == "close" {
                let _ = proxy.send_event(UserEvent::Close);
            } else if msg == "drag" {
                let _ = proxy.send_event(UserEvent::Drag);
            } else if let Some(pin_val) = msg.strip_prefix("pin:") {
                let on = matches!(pin_val.trim(), "1" | "true");
                let _ = proxy.send_event(UserEvent::SetAlwaysOnTop(on));
            } else if let Some(edge) = msg.strip_prefix("resize:") {
                if let Some(ht) = parse_resize_ht(edge) {
                    let _ = proxy.send_event(UserEvent::Resize(ht));
                }
            }
        })
        .build(&window)
    {
        Ok(wv) => wv,
        Err(_err) => {
            let _ = std::process::Command::new("cmd")
                .args(["/C", "start", "", &url])
                .spawn();
            return;
        }
    };

    let mut shown = false;
    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                *control_flow = ControlFlow::Exit;
            }
            Event::UserEvent(ue) => match ue {
                UserEvent::Ready => {
                    if !shown {
                        shown = true;
                        apply_win11_polish(&window);
                        window.set_visible(true);
                        window.set_focus();
                        strip_native_caption_buttons(&window);
                        let _ = webview.evaluate_script(
                            "requestAnimationFrame(function(){document.documentElement.classList.add('win-entered');});",
                        );
                    }
                }
                UserEvent::Minimize => window.set_minimized(true),
                UserEvent::ToggleMaximize => {
                    window.set_maximized(!window.is_maximized());
                    strip_native_caption_buttons(&window);
                }
                UserEvent::Close => *control_flow = ControlFlow::Exit,
                UserEvent::Drag => start_win32_nc_drag(&window, 2),
                UserEvent::Resize(ht) => start_win32_nc_drag(&window, ht),
                UserEvent::SetAlwaysOnTop(on) => {
                    window.set_always_on_top(on);
                    strip_native_caption_buttons(&window);
                }
            },
            Event::MainEventsCleared => {
                if shown {
                    strip_native_caption_buttons(&window);
                }
            }
            _ => {}
        }
    });
}
