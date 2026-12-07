"""Background Engineer layer: headless CLI coding agents (Claude Code, Codex, Gemini CLI) + built-in fallback."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any
from collections.abc import Callable

from friday.config import (
    ENGINEER_BACKENDS,
    get_engineer_backend,
    get_engineer_effort,
    get_engineer_model,
    get_engineer_net_mode,
    get_engineer_proxy,
    get_engineer_timeout_sec,
    get_engineer_workdir,
    get_max_steps,
    get_projects_dir,
    get_proxy_url,
    is_engineer_confirm_required,
)
from friday.core.confirm_gate import request_confirmation
from friday.core.event_bus import TOPIC_ENGINEER_PROGRESS, emit
from friday.core.plugin_manager import disabled_plugin_error, is_plugin_enabled
from friday.core.subagents import spawn_subagent
from friday.logger import log_event
from friday.tools.checkpoint import create_checkpoint
from friday.tools.dev_and_timers import resolve_project_dir
from friday.tools.explorer_fs import resolve_user_path

_CLI_SPECS: dict[str, dict[str, Any]] = {
    "claude_code": {
        "bin": "claude",
        "label": "Claude Code",
        "stdin_prompt": True,
    },
    "codex": {
        "bin": "codex",
        "label": "Codex CLI",
        "stdin_prompt": False,
    },
    "gemini_cli": {
        "bin": "gemini",
        "label": "Gemini CLI",
        "stdin_prompt": False,
    },
}

_AUTO_PRIORITY: tuple[str, ...] = ("claude_code", "codex", "gemini_cli", "builtin")


def _resolve_windows_native_exe(exe_path: str) -> str:
    """Unwrap npm .cmd/.bat shims on Windows to their direct .exe binary to avoid cmd.exe UTF-8 pipe hangs."""
    raw = (exe_path or "").strip()
    if not raw or sys.platform != "win32":
        return raw
    path = Path(raw)
    if path.suffix.lower() not in {".cmd", ".bat"} or not path.is_file():
        return raw
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return raw
    m = re.search(r'"?(?:%~?dp0%?|%~dp0)[\\/]([^"\r\n]+?\.exe)"?', text, re.I)
    if not m:
        return raw
    rel = m.group(1).strip().lstrip("\\/")
    candidate = (path.parent / rel).resolve()
    if candidate.is_file():
        return str(candidate)
    return raw


def detect_engineer_backends() -> dict[str, dict[str, Any]]:
    """Fast non-blocking detection of installed CLI coding agents via PATH lookup."""
    out: dict[str, dict[str, Any]] = {
        "builtin": {
            "id": "builtin",
            "label": "Встроенный (ключ Пятницы)",
            "available": True,
            "path": "friday.core.agent",
        }
    }
    for bid, spec in _CLI_SPECS.items():
        exe = shutil.which(spec["bin"]) or ""
        if exe:
            exe = _resolve_windows_native_exe(exe)
        out[bid] = {
            "id": bid,
            "label": spec["label"],
            "available": bool(exe),
            "path": exe,
        }
    return out


def resolve_effective_backend(
    preferred: str | None = None,
    detected: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Resolve requested/configured backend ('auto'|...) into concrete (backend_id, exe_path)."""
    req = (preferred if preferred is not None else get_engineer_backend()).strip().lower()
    if req not in ENGINEER_BACKENDS:
        req = "auto"
    if req == "off":
        return "off", ""

    avail = detected if detected is not None else detect_engineer_backends()
    if req == "auto":
        for cand in _AUTO_PRIORITY:
            info = avail.get(cand) or {}
            if info.get("available"):
                return cand, str(info.get("path") or "")
        return "builtin", "friday.core.agent"

    info = avail.get(req) or {}
    if info.get("available"):
        return req, str(info.get("path") or "")
    return "unavailable", ""


def _is_forbidden_workdir(path: Path) -> bool:
    raw_norm = str(path).replace("/", "\\").rstrip("\\").lower()
    if not raw_norm or (len(raw_norm) == 2 and raw_norm[1] == ":"):
        return True
    try:
        resolved = path.resolve()
    except Exception:
        resolved = path
    low = str(resolved).replace("/", "\\").rstrip("\\").lower()
    if not low or (len(low) == 2 and low[1] == ":"):
        return True
    win_dir = os.environ.get("WINDIR", r"C:\Windows").replace("/", "\\").rstrip("\\").lower()
    pf = os.environ.get("ProgramFiles", r"C:\Program Files").replace("/", "\\").rstrip("\\").lower()
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)").replace("/", "\\").rstrip("\\").lower()
    for bad in (win_dir, pf, pf86):
        if bad and (low == bad or low.startswith(bad + "\\")):
            return True
    return False


def resolve_engineer_workdir(project_or_path: str = "", *, create: bool = True) -> Path:
    """Resolve safe working directory for Background Engineer, rejecting OS/drive-root paths."""
    raw = (project_or_path or "").strip().strip("\"'")
    if raw:
        if _is_forbidden_workdir(Path(raw)):
            raise ValueError(f"Небезопасная рабочая папка для инженера: {raw}")
        proj = resolve_project_dir(raw)
        target = proj if proj is not None else resolve_user_path(raw)
    else:
        cfg_dir = get_engineer_workdir()
        target = Path(cfg_dir) if cfg_dir else (get_projects_dir() / "friday_lab")

    if _is_forbidden_workdir(target):
        raise ValueError(f"Небезопасная рабочая папка для инженера: {target}")
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def discover_claude_model_presets(settings_path: Path | None = None) -> list[dict[str, str]]:
    """Read safe model names/aliases from ~/.claude/settings.json without exposing tokens or keys."""
    p = settings_path if settings_path is not None else (Path.home() / ".claude" / "settings.json")
    default_m = ""
    opus_m = ""
    sonnet_m = ""
    haiku_m = ""
    try:
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict):
                env_d = raw.get("env") if isinstance(raw.get("env"), dict) else {}
                default_m = str(raw.get("model") or env_d.get("ANTHROPIC_MODEL") or "").strip()
                opus_m = str(env_d.get("ANTHROPIC_DEFAULT_OPUS_MODEL") or "").strip()
                sonnet_m = str(env_d.get("ANTHROPIC_DEFAULT_SONNET_MODEL") or env_d.get("ANTHROPIC_MODEL") or "").strip()
                haiku_m = str(env_d.get("ANTHROPIC_DEFAULT_HAIKU_MODEL") or env_d.get("ANTHROPIC_SMALL_FAST_MODEL") or "").strip()
    except Exception:
        pass
    def_lbl = f"Как в Claude Code ({default_m})" if default_m else "Как в Claude Code (по умолчанию)"
    return [
        {"value": "", "label": def_lbl},
        {"value": "opus", "label": f"Opus ({opus_m})" if opus_m else "Opus (макс. качество)"},
        {"value": "sonnet", "label": f"Sonnet ({sonnet_m})" if sonnet_m else "Sonnet (баланс скорости/качества)"},
        {"value": "haiku", "label": f"Haiku ({haiku_m})" if haiku_m else "Haiku (быстрая)"},
    ]


def build_engineer_model_presets() -> dict[str, list[dict[str, str]]]:
    """Return model preset lists keyed by engineer backend."""
    return {
        "claude_code": discover_claude_model_presets(),
        "codex": [
            {"value": "", "label": "Как в Codex CLI (по умолчанию)"},
            {"value": "o4-mini", "label": "o4-mini (быстрая)"},
            {"value": "gpt-5-codex", "label": "gpt-5-codex"},
            {"value": "gpt-5", "label": "gpt-5"},
        ],
        "gemini_cli": [
            {"value": "", "label": "Как в Gemini CLI (по умолчанию)"},
            {"value": "gemini-2.5-flash", "label": "gemini-2.5-flash (быстрая)"},
            {"value": "gemini-2.5-pro", "label": "gemini-2.5-pro (умная)"},
        ],
        "builtin": [
            {"value": "", "label": "Как в настройках Пятницы"},
        ],
    }


def _build_cli_command(
    backend: str,
    exe_path: str,
    prompt: str,
    *,
    smoke_test: bool = False,
    model: str = "",
    effort: str = "default",
) -> tuple[list[str], str | None]:
    """Build subprocess argv and optional stdin text for the chosen CLI coding agent."""
    exe_path = _resolve_windows_native_exe(exe_path)
    clean_model = (model or "").strip()
    clean_effort = (effort or "default").strip().lower()
    if backend == "claude_code":
        cmd = [
            exe_path,
            "-p",
            "--permission-mode",
            "bypassPermissions",
        ]
        if clean_model:
            cmd.extend(["--model", clean_model])
        if not smoke_test and clean_effort in {"low", "medium", "high"}:
            cmd.extend(["--effort", clean_effort])
        if smoke_test:
            cmd.extend(["--output-format", "text", "--tools", ""])
        else:
            cmd.extend(["--verbose", "--output-format", "stream-json", "--include-partial-messages"])
        return (cmd, prompt)
    if backend == "codex":
        cmd = [exe_path, "exec", "--full-auto"]
        if clean_model:
            cmd.extend(["--model", clean_model])
        if clean_effort in {"low", "medium", "high"}:
            cmd.extend(["-c", f'model_reasoning_effort="{clean_effort}"'])
        cmd.append(prompt)
        return (cmd, None)
    if backend == "gemini_cli":
        cmd = [exe_path]
        if clean_model:
            cmd.extend(["--model", clean_model])
        cmd.extend(["-p", prompt])
        return (cmd, None)
    raise ValueError(f"Unsupported CLI backend: {backend}")


def _format_tool_progress(tname: str, arg_hint: str = "", kb: float = 0.0) -> str:
    """Format concise Russian status text for a CLI tool call, optionally with streamed KB."""
    suffix = f" ({kb:.1f} КБ)" if kb >= 0.4 else ""
    if tname in {"Write", "Edit", "MultiEdit"}:
        base = f"Пишет {arg_hint}…" if arg_hint else "Пишет файл…"
    elif tname == "Read":
        base = f"Читает {arg_hint}…" if arg_hint else "Читает файлы…"
    elif tname in {"Bash", "PowerShell"}:
        base = f"Выполняет: {arg_hint}…" if arg_hint else "Выполняет команду…"
    elif tname in {"Glob", "Grep"}:
        base = f"Ищет {arg_hint}…" if arg_hint else "Ищет по файлам…"
    elif tname in {"WebSearch", "WebFetch"}:
        base = "Ищет в сети…"
    elif tname:
        base = f"Шаг: {tname}…"
    else:
        base = "Работает…"
    return f"{base}{suffix}" if suffix and tname in {"Write", "Edit", "MultiEdit"} else base


def _extract_partial_tool_hint(tname: str, json_head: str) -> str:
    """Best-effort extraction of filename or short command from incomplete tool input JSON."""
    if not json_head:
        return ""
    if tname in {"Write", "Edit", "MultiEdit", "Read"}:
        m = re.search(r'"(?:file_path|path)"\s*:\s*"([^"\\]+(?:\\.[^"\\]*)*)"', json_head)
        if m:
            raw_path = m.group(1).replace("\\\\", "\\").replace("\\/", "/").strip()
            return Path(raw_path).name if raw_path else ""
    elif tname in {"Bash", "PowerShell"}:
        m = re.search(r'"command"\s*:\s*"([^"\\]+(?:\\.[^"\\]*)*)"', json_head)
        if m:
            cmd_txt = re.sub(r"\s+", " ", m.group(1).replace('\\"', '"').replace("\\n", " ")).strip()
            return (cmd_txt[:34] + "…") if len(cmd_txt) > 34 else cmd_txt
    elif tname in {"Glob", "Grep"}:
        m = re.search(r'"pattern"\s*:\s*"([^"\\]+)"', json_head)
        if m:
            pat = m.group(1).strip()
            return (pat[:28] + "…") if len(pat) > 28 else pat
    return ""


def _extract_claude_stream_progress(event: dict[str, Any]) -> tuple[str | None, str | None, bool]:
    """Parse one stream-json object from Claude Code into (progress_msg, final_text, is_error)."""
    etype = str(event.get("type") or "").strip().lower()
    if etype == "system" and str(event.get("subtype") or "").lower() == "init":
        return "Запускает сессию…", None, False
    if etype == "assistant":
        msg = event.get("message") if isinstance(event.get("message"), dict) else {}
        blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
        last_progress: str | None = None
        text_parts: list[str] = []
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "").lower()
            if btype == "tool_use":
                tname = str(blk.get("name") or "").strip()
                inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                fpath = str(inp.get("file_path") or inp.get("path") or "").strip()
                fname = Path(fpath).name if fpath else ""
                cmd_hint = ""
                if not fname and tname in {"Bash", "PowerShell"}:
                    raw_cmd = re.sub(r"\s+", " ", str(inp.get("command") or "")).strip()
                    cmd_hint = (raw_cmd[:34] + "…") if len(raw_cmd) > 34 else raw_cmd
                last_progress = _format_tool_progress(tname, fname or cmd_hint)
            elif btype == "text" and blk.get("text"):
                text_parts.append(str(blk["text"]))
        if last_progress is not None:
            return last_progress, None, False
        if text_parts:
            return "Формулирует ответ…", "\n".join(text_parts).strip(), False
    if etype == "result":
        res_txt = str(event.get("result") or "").strip()
        is_err = bool(event.get("is_error"))
        return None, res_txt or None, is_err
    return None, None, False


class _ClaudeStreamTracker:
    """Stateful parser handling both Claude --include-partial-messages deltas and complete JSON lines."""

    def __init__(self) -> None:
        self._active_type = ""
        self._tool_name = ""
        self._tool_json_head = ""
        self._char_count = 0
        self._last_hint = ""
        self._last_emit_ts = 0.0

    def process(self, event: dict[str, Any], *, now: float | None = None) -> tuple[str | None, str | None, bool]:
        """Process a parsed JSON event into (progress_msg, final_text, is_error)."""
        ts = time.monotonic() if now is None else now
        etype = str(event.get("type") or "").strip().lower()
        if etype == "stream_event":
            inner = event.get("event") if isinstance(event.get("event"), dict) else {}
            itype = str(inner.get("type") or "").strip().lower()
            if itype == "content_block_start":
                blk = inner.get("content_block") if isinstance(inner.get("content_block"), dict) else {}
                btype = str(blk.get("type") or "").strip().lower()
                self._active_type = btype
                self._char_count = 0
                self._tool_json_head = ""
                self._last_hint = ""
                self._last_emit_ts = ts
                if btype == "thinking":
                    self._tool_name = ""
                    return "Думает…", None, False
                if btype == "tool_use":
                    self._tool_name = str(blk.get("name") or "").strip()
                    return _format_tool_progress(self._tool_name), None, False
                if btype == "text":
                    self._tool_name = ""
                    return "Формулирует ответ…", None, False
                return None, None, False
            if itype == "content_block_delta":
                delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
                dtype = str(delta.get("type") or "").strip().lower()
                if dtype == "thinking_delta":
                    chunk = str(delta.get("thinking") or "")
                    self._char_count += len(chunk)
                    if (ts - self._last_emit_ts) >= 2.0 and self._char_count >= 400:
                        self._last_emit_ts = ts
                        return f"Думает… ({self._char_count / 1024.0:.1f} КБ)", None, False
                elif dtype == "input_json_delta":
                    chunk = str(delta.get("partial_json") or "")
                    self._char_count += len(chunk)
                    if len(self._tool_json_head) < 600:
                        self._tool_json_head += chunk[: 600 - len(self._tool_json_head)]
                    hint = _extract_partial_tool_hint(self._tool_name, self._tool_json_head)
                    hint_changed = bool(hint and hint != self._last_hint)
                    if hint_changed or ((ts - self._last_emit_ts) >= 2.0 and self._char_count >= 400):
                        if hint:
                            self._last_hint = hint
                        self._last_emit_ts = ts
                        return _format_tool_progress(self._tool_name, self._last_hint, self._char_count / 1024.0), None, False
                elif dtype == "text_delta":
                    chunk = str(delta.get("text") or "")
                    self._char_count += len(chunk)
                    if (ts - self._last_emit_ts) >= 2.0 and self._char_count >= 400:
                        self._last_emit_ts = ts
                        return f"Формулирует ответ… ({self._char_count / 1024.0:.1f} КБ)", None, False
                return None, None, False
            return None, None, False
        return _extract_claude_stream_progress(event)


_CLI_STRIP_PROXY_VARS: tuple[str, ...] = (
    "ALL_PROXY",
    "all_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
)


def _build_cli_env(net_mode: str = "direct", custom_proxy: str = "") -> dict[str, str]:
    """Return subprocess environment with 'direct', 'friday_proxy', or 'custom' proxy routing."""
    env = os.environ.copy()
    for var in _CLI_STRIP_PROXY_VARS:
        env.pop(var, None)

    mode = (net_mode or "direct").strip().lower()
    proxy_url = ""
    if mode == "friday_proxy":
        proxy_url = (get_proxy_url() or "").strip()
        if proxy_url:
            try:
                from friday.network import ensure_local_proxy_running

                ensure_local_proxy_running(proxy_url)
            except Exception:
                pass
    elif mode == "custom":
        proxy_url = (custom_proxy or "").strip()

    if proxy_url:
        for var in _CLI_STRIP_PROXY_VARS:
            env[var] = proxy_url
        env.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
        env.setdefault("no_proxy", "localhost,127.0.0.1,::1")
    return env


def _clean_cli_env() -> dict[str, str]:
    """Return process environment without Friday's proxy variables so local CLI agents run directly."""
    return _build_cli_env("direct")


def _run_subprocess_cli(
    cmd: list[str],
    *,
    cwd: Path,
    stdin_text: str | None,
    timeout_sec: int,
    cancel_event: threading.Event,
    stream_json: bool = False,
    on_progress: Callable[[str], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    net_mode: str = "direct",
    custom_proxy: str = "",
) -> tuple[int, str, str, bool]:
    """Run CLI subprocess completely headless (CREATE_NO_WINDOW) with cancel, streaming & activity timeout."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_build_cli_env(net_mode, custom_proxy),
        creationflags=flags,
    )
    out_holder: list[bytes] = [b"", b""]
    streamed_text: list[str] = []
    last_progress: list[str] = [""]
    last_activity: list[float] = [time.monotonic()]
    last_ui_ts: list[float] = [time.monotonic()]
    tracker = _ClaudeStreamTracker()
    use_stream = bool(
        stream_json
        and proc.stdout is not None
        and getattr(proc.stdout, "_mock_name", None) is None
        and callable(getattr(proc.stdout, "readline", None))
    )

    def _emit_prog(msg: str) -> None:
        clean_m = (msg or "").strip()
        if not clean_m or clean_m == last_progress[0]:
            return
        last_progress[0] = clean_m
        last_ui_ts[0] = time.monotonic()
        if on_progress is not None:
            try:
                on_progress(clean_m)
            except Exception:
                pass

    def _communicate() -> None:
        try:
            if use_stream:
                if proc.stdin is not None:
                    try:
                        if stdin_text is not None:
                            proc.stdin.write(stdin_text.encode("utf-8"))
                            proc.stdin.flush()
                    finally:
                        try:
                            proc.stdin.close()
                        except Exception:
                            pass
                assert proc.stdout is not None
                raw_lines: list[bytes] = []
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    last_activity[0] = time.monotonic()
                    if isinstance(line, str):
                        raw_lines.append(line.encode("utf-8", errors="replace"))
                        line_str = line.strip()
                    else:
                        raw_lines.append(line)
                        line_str = line.decode("utf-8", errors="replace").strip()
                    if not line_str or not line_str.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line_str)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    prog, txt, _is_err = tracker.process(ev)
                    if prog:
                        _emit_prog(prog)
                    if txt:
                        streamed_text.append(txt)
                se = proc.stderr.read() if proc.stderr is not None else b""
                proc.wait()
                out_holder[0] = b"".join(raw_lines)
                out_holder[1] = se or b""
            else:
                in_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
                so, se = proc.communicate(input=in_bytes)
                out_holder[0] = so or b""
                out_holder[1] = se or b""
        except Exception:
            pass

    reader = threading.Thread(target=_communicate, name="friday-eng-io", daemon=True)
    reader.start()

    start_ts = time.monotonic()
    base_timeout = max(5, int(timeout_sec))
    idle_limit = max(60, min(base_timeout, 240)) if use_stream else base_timeout
    hard_limit = max(base_timeout, min(1800, base_timeout * 4)) if use_stream else base_timeout
    timed_out = False
    timeout_reason = ""
    while reader.is_alive():
        if cancel_event.is_set():
            _terminate_proc(proc)
            reader.join(timeout=1.5)
            return -1, "", "Отменено пользователем.", False
        now = time.monotonic()
        if use_stream:
            if (now - last_activity[0]) >= idle_limit:
                timed_out = True
                timeout_reason = f"Не было ответа от модели {idle_limit}с."
            elif (now - start_ts) >= hard_limit:
                timed_out = True
                timeout_reason = f"Превышен общий лимит {hard_limit}с."
            elif on_heartbeat is not None and (now - last_ui_ts[0]) >= 5.0:
                last_ui_ts[0] = now
                try:
                    on_heartbeat()
                except Exception:
                    pass
        elif (now - start_ts) >= base_timeout:
            timed_out = True
            timeout_reason = f"Превышен лимит {base_timeout}с."
        if timed_out:
            _terminate_proc(proc)
            reader.join(timeout=1.5)
            break
        reader.join(timeout=0.2)

    if use_stream and streamed_text:
        stdout_txt = streamed_text[-1].strip()
    else:
        stdout_txt = out_holder[0].decode("utf-8", errors="replace").strip()
    stderr_txt = out_holder[1].decode("utf-8", errors="replace").strip()
    if timed_out and not stderr_txt:
        step_note = f" Последний шаг: {last_progress[0]}" if last_progress[0] else ""
        stderr_txt = f"{timeout_reason}{step_note}".strip()
    elif timed_out and timeout_reason and timeout_reason not in stderr_txt:
        stderr_txt = f"{timeout_reason} {stderr_txt}".strip()
    return int(proc.returncode or 0), stdout_txt, stderr_txt, timed_out


def _terminate_proc(proc: subprocess.Popen[bytes]) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        pass


class EngineerWorker:
    """Subagent-compatible headless worker executing tasks via CLI agent or built-in FridayAgent."""

    def __init__(
        self,
        *,
        backend: str,
        exe_path: str,
        workdir: Path,
        timeout_sec: int = 300,
        key_offset: int = 0,
        auto_checkpoint: bool = True,
        smoke_test: bool = False,
        task_title: str = "",
        model: str = "",
        effort: str = "default",
        net_mode: str = "direct",
        custom_proxy: str = "",
    ) -> None:
        self.backend = backend
        self.exe_path = exe_path
        self.workdir = workdir
        self.timeout_sec = max(5, int(timeout_sec))
        self.key_offset = int(key_offset)
        self.auto_checkpoint = auto_checkpoint
        self.smoke_test = smoke_test
        self.task_title = task_title.strip()
        self.model = (model or "").strip()
        self.effort = (effort or "default").strip().lower()
        self.net_mode = (net_mode or "direct").strip().lower()
        self.custom_proxy = (custom_proxy or "").strip()
        self._cancel_event = threading.Event()
        self._inner_agent: Any = None

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def cancel(self) -> None:
        """Abort running background engineer task."""
        self._cancel_event.set()
        if self._inner_agent is not None and hasattr(self._inner_agent, "cancel"):
            try:
                self._inner_agent.cancel()
            except Exception:
                pass

    def _maybe_checkpoint(self) -> None:
        if not self.auto_checkpoint:
            return
        if not (self.workdir / ".git").exists():
            return
        try:
            create_checkpoint(project=str(self.workdir), label="before-engineer")
        except Exception as exc:
            log_event("WARN", f"engineer_pre_checkpoint: {exc}")

    def ask(self, goal: str, max_steps: int | None = None) -> str:
        """Execute engineering goal inside workdir without touching user windows or mouse."""
        if self._cancel_event.is_set():
            return ""
        self._maybe_checkpoint()

        if self.backend == "builtin":
            from friday.core.agent import FridayAgent

            ag = FridayAgent(persist_history=False, key_offset=self.key_offset)
            self._inner_agent = ag
            if self._cancel_event.is_set():
                ag.cancel()
                return ""
            wrapped_goal = (
                f"Рабочая папка проекта: {self.workdir}\n"
                "Работай строго через инструменты в фоне (`system` fs_read/fs_write/fs_mkdir/git_checkpoint, "
                "`browser` при необходимости), не кради мышку у пользователя.\n\n"
                f"Задача:\n{goal}"
            )
            steps = min(14, max(6, int(max_steps or get_max_steps())))
            return str(ag.ask(wrapped_goal, max_steps=steps) or "").strip()

        cmd, stdin_txt = _build_cli_command(
            self.backend,
            self.exe_path,
            goal,
            smoke_test=self.smoke_test,
            model=self.model,
            effort=self.effort,
        )
        use_stream = self.backend == "claude_code" and not self.smoke_test
        run_id = uuid.uuid4().hex[:10]
        t0 = time.monotonic()
        last_step = ["Запускает процесс…"]

        def _emit_state(msg: str, *, status: str = "running", heartbeat: bool = False) -> None:
            if self.smoke_test:
                return
            last_step[0] = msg or last_step[0]
            emit(
                TOPIC_ENGINEER_PROGRESS,
                {
                    "run_id": run_id,
                    "title": self.task_title or "Инженер",
                    "backend": self.backend,
                    "workdir": str(self.workdir),
                    "message": last_step[0],
                    "status": status,
                    "elapsed_s": int(round(time.monotonic() - t0)),
                    "heartbeat": heartbeat,
                },
                source="engineer",
            )

        _emit_state("Запускает процесс…", status="running")
        rc, stdout_txt, stderr_txt, timed_out = _run_subprocess_cli(
            cmd,
            cwd=self.workdir,
            stdin_text=stdin_txt,
            timeout_sec=self.timeout_sec,
            cancel_event=self._cancel_event,
            stream_json=use_stream,
            on_progress=(lambda m: _emit_state(m, status="running")) if use_stream else None,
            on_heartbeat=(lambda: _emit_state(last_step[0], status="running", heartbeat=True)) if use_stream else None,
            net_mode=self.net_mode,
            custom_proxy=self.custom_proxy,
        )
        if self._cancel_event.is_set():
            _emit_state("Отменено пользователем.", status="cancelled")
            return ""
        if timed_out:
            tail = (stderr_txt or stdout_txt)[-400:]
            err_msg = f"Инженер ({self.backend}): {tail}".strip() if tail else f"Инженер ({self.backend}) превысил лимит."
            _emit_state(err_msg, status="error")
            raise RuntimeError(err_msg)
        if rc != 0 and not stdout_txt:
            err_msg = stderr_txt[:400] or f"{self.backend} завершился с кодом {rc}"
            _emit_state(err_msg, status="error")
            raise RuntimeError(err_msg)
        out = stdout_txt or stderr_txt or "Готово."
        _emit_state("Готово", status="done")
        return out[:3500]


def get_engineer_status() -> dict[str, Any]:
    """Return Background Engineer settings, detected CLIs, model presets, and network config."""
    detected = detect_engineer_backends()
    configured = get_engineer_backend()
    effective, exe_path = resolve_effective_backend(configured, detected=detected)
    try:
        workdir_str = str(resolve_engineer_workdir("", create=False))
    except Exception:
        workdir_str = get_engineer_workdir() or str(get_projects_dir() / "friday_lab")
    return {
        "configured": configured,
        "effective": effective,
        "exe_path": exe_path,
        "backends": detected,
        "workdir": workdir_str,
        "configured_workdir": get_engineer_workdir(),
        "timeout_sec": get_engineer_timeout_sec(),
        "confirm_required": is_engineer_confirm_required(),
        "model": get_engineer_model(),
        "effort": get_engineer_effort(),
        "net_mode": get_engineer_net_mode(),
        "custom_proxy": get_engineer_proxy(),
        "friday_proxy": (get_proxy_url() or "").strip(),
        "model_presets": build_engineer_model_presets(),
    }


def spawn_engineer_task(
    goal: str,
    *,
    title: str = "",
    workdir: str = "",
    deliver: str = "chat",
    backend: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Queue or launch a headless Background Engineer task through SubagentManager."""
    if not is_plugin_enabled("cron_subagents"):
        return disabled_plugin_error("cron_subagents")

    clean_goal = (goal or "").strip()
    if not clean_goal:
        return {"status": "error", "error": "Укажи подробную задачу для фонового инженера."}

    req_backend = (backend or get_engineer_backend()).strip().lower()
    detected = detect_engineer_backends()
    effective, exe_path = resolve_effective_backend(req_backend, detected=detected)
    if effective == "off":
        return {"status": "disabled", "error": "Режим фонового инженера выключен в настройках."}
    if effective == "unavailable":
        return {"status": "error", "error": f"Выбранный движок '{req_backend}' не найден на этом ПК."}

    try:
        target_dir = resolve_engineer_workdir(workdir, create=True)
    except ValueError as exc:
        return {"status": "error", "error": str(exc)}

    if is_engineer_confirm_required() and not confirmed:
        label = (detected.get(effective) or {}).get("label") or effective
        gate = request_confirmation(
            "engineer_run",
            f"Запустить фонового инженера ({label})?",
            f"Папка: {target_dir}\nЗадача: {clean_goal[:180]}",
            timeout_sec=35.0,
        )
        if not gate.get("approved"):
            return {
                "status": "needs_confirmation",
                "backend": effective,
                "workdir": str(target_dir),
                "message": "Нужно подтверждение пользователя в Островке или голосом перед запуском фонового инженера.",
                **gate,
            }

    clean_title = (title or "").strip() or f"Инженер: {clean_goal[:40]}"
    worker = EngineerWorker(
        backend=effective,
        exe_path=exe_path,
        workdir=target_dir,
        timeout_sec=get_engineer_timeout_sec(),
        auto_checkpoint=True,
        task_title=clean_title,
        model=get_engineer_model(),
        effort=get_engineer_effort(),
        net_mode=get_engineer_net_mode(),
        custom_proxy=get_engineer_proxy(),
    )
    res = spawn_subagent(
        goal=clean_goal,
        title=clean_title,
        deliver=deliver,
        worker_override=worker,
        meta={"backend": effective, "workdir": str(target_dir)},
    )
    if isinstance(res, dict):
        res.setdefault("backend", effective)
        res.setdefault("workdir", str(target_dir))
    return res


def test_engineer_backend(backend: str = "") -> dict[str, Any]:
    """Run a quick non-destructive headless smoke test of the selected Background Engineer backend."""
    detected = detect_engineer_backends()
    effective, exe_path = resolve_effective_backend(backend or get_engineer_backend(), detected=detected)
    if effective == "off":
        return {"ok": False, "error": "Режим инженера выключен."}
    if effective == "unavailable":
        return {"ok": False, "error": f"CLI-агент '{backend}' не найден в PATH."}
    if effective == "builtin":
        from friday.core.openai_compat import is_openai_compat_configured
        from friday.config import get_api_key, get_groq_api_key

        has_any = bool(get_api_key() or get_groq_api_key() or is_openai_compat_configured())
        res: dict[str, Any] = {
            "ok": has_any,
            "backend": "builtin",
            "reply": "Встроенный движок готов (ключи LLM настроены)." if has_any else "Не найден API-ключ LLM.",
        }
        if not has_any:
            res["error"] = "Не найден API-ключ LLM."
        return res

    net_mode = get_engineer_net_mode()
    custom_proxy = get_engineer_proxy()
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as td:
        worker = EngineerWorker(
            backend=effective,
            exe_path=exe_path,
            workdir=Path(td),
            timeout_sec=45,
            auto_checkpoint=False,
            smoke_test=True,
            model=get_engineer_model(),
            effort=get_engineer_effort(),
            net_mode=net_mode,
            custom_proxy=custom_proxy,
        )
        try:
            reply = worker.ask("Reply with exact two words only: ENGINEER_OK. Do not run tools or edit files.")
            return {
                "ok": bool(reply),
                "backend": effective,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "reply": reply[:240],
            }
        except Exception as exc:
            err_msg = str(exc)[:300]
            if net_mode == "direct" and re.search(
                r"(?:403|forbidden|country|region|unsupported|timeout|timed out|econn|лимит|не было ответа|network|ssl|tls)",
                err_msg,
                re.I,
            ):
                err_msg = (
                    f"{err_msg} Похоже, API недоступен напрямую — попробуй переключить "
                    "«Сеть инженера» на «Через Xray / прокси Пятницы» или «Свой прокси»."
                )
            return {
                "ok": False,
                "backend": effective,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "error": err_msg[:420],
            }
