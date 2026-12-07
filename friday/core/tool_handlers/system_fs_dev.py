"""Handlers for `system` facade file system, dev tools, ports, timers & PowerShell actions."""

from __future__ import annotations

from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


def _handle_pc_status(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.get_pc_status()


def _handle_fs_list(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.fs_list(path=path or command)


def _handle_fs_open(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.fs_open(path=path or command)


def _handle_fs_mkdir(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    target_p = path or command
    if not target_p.strip():
        return {"error": "Укажи path создаваемой папки."}
    return tf.fs_mkdir(path=target_p)


def _handle_fs_write(tf: Any, *, path: str = "", command: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    target_p = path or command
    if not target_p.strip():
        return {"error": "Укажи path файла."}
    return tf.fs_write(path=target_p, content=content)


def _handle_fs_read(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    target_p = path or command
    if not target_p.strip():
        return {"error": "Укажи path файла для чтения."}
    return tf.fs_read(path=target_p)


def _handle_fs_move(tf: Any, *, path: str = "", command: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.fs_move(src=path or command, dst=content)


def _handle_fs_copy(tf: Any, *, path: str = "", command: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.fs_copy(src=path or command, dst=content)


def _handle_fs_trash(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    target_p = path or command
    if not target_p.strip():
        return {"error": "Укажи path для удаления в Корзину."}
    return tf.fs_trash(path=target_p)


def _handle_fs_search(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.search_files(query=(command or path).strip())


def _handle_fs_find_open(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.search_and_open_file(query=(command or path).strip())


def _handle_fs_grep(tf: Any, *, command: str = "", content: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.search_file_contents(
        query=(command or content).strip(),
        path=path.strip(),
    )


def _handle_fs_recent(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.get_recent_files(folder=(path or command).strip())


def _handle_fs_reveal(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.reveal_in_explorer(path=(path or command).strip())


def _handle_vscode_open(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.open_vscode_project(project=(path or command).strip())


def _handle_git_status(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.git_status_quick(project=(path or command).strip())


def _handle_git_checkpoint(tf: Any, *, path: str = "", content: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.create_checkpoint(
        project=(path or "").strip(),
        label=(content or command).strip(),
    )


def _handle_git_checkpoints(tf: Any, *, path: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.list_checkpoints(project=(path or command).strip())


def _handle_git_rollback(tf: Any, *, path: str = "", command: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.rollback_checkpoint(
        project=(path or "").strip(),
        target_ref=(command or content).strip(),
    )


def _handle_port_check(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    raw_p = (command or path).strip()
    if not raw_p.isdigit():
        return {"error": "Укажи номер порта в command."}
    return tf.inspect_port(int(raw_p))


def _handle_port_kill(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    raw_p = (command or path).strip()
    if not raw_p.isdigit():
        return {"error": "Укажи номер порта в command."}
    return tf.kill_port_process(int(raw_p))


def _handle_timer(tf: Any, *, seconds: float = 1.0, command: str = "", content: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    secs = int(float(seconds)) if seconds else (int(command) if command.strip().isdigit() else 60)
    msg = (content or path or "Таймер истёк.").strip()
    return tf.set_reminder(seconds=secs, message=msg)


def _handle_timers_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.list_timers()


def _handle_timers_cancel(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.cancel_timers(timer_id=(command or path).strip())


def _handle_watch_process(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.watch_process_exit(process_name=(command or path).strip(), label=content)


def _handle_shutdown_timer(tf: Any, *, command: str = "", seconds: float = 1.0, **_kw: Any) -> dict[str, Any]:
    mins = int(command) if command.strip().isdigit() else max(1, int(round(float(seconds) / 60.0)) if seconds > 60 else int(seconds or 30))
    return tf.schedule_shutdown(minutes=mins)


def _handle_shutdown_cancel(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.cancel_shutdown()


def _handle_wait(tf: Any, *, seconds: float = 1.0, **_kw: Any) -> dict[str, Any]:
    return tf.wait_seconds(seconds=seconds)


def _handle_powershell(tf: Any, *, command: str = "", **_kw: Any) -> dict[str, Any]:
    if not command.strip():
        return {"error": "Укажи command для PowerShell."}
    ps_cls, ps_reason = tf.classify_powershell_command(command)
    if ps_cls == "blocked_secret":
        return {
            "status": "blocked_secret",
            "command": command,
            "error": ps_reason,
        }
    if ps_cls == "needs_confirmation":
        gate = tf.request_confirmation(
            "powershell",
            "Выполнить команду PowerShell?",
            detail=command.strip()[:180],
        )
        if not gate.get("approved"):
            return {
                "status": "needs_confirmation",
                "blocked_by": "confirm_gate",
                "command": command,
                "error": ps_reason,
            }
        return tf.run_powershell_safe(command=command, confirmed=True)
    return tf.run_powershell_safe(command=command, confirmed=False)


def register_handlers() -> None:
    """Register file-system, dev-tool, timer and PowerShell handlers on `system`."""
    register_facade_action("system", "pc_status", _handle_pc_status)
    register_facade_action("system", "fs_list", _handle_fs_list)
    register_facade_action("system", "fs_open", _handle_fs_open)
    register_facade_action("system", "fs_mkdir", _handle_fs_mkdir)
    register_facade_action("system", "fs_write", _handle_fs_write)
    register_facade_action("system", "fs_read", _handle_fs_read)
    register_facade_action("system", "fs_move", _handle_fs_move)
    register_facade_action("system", "fs_copy", _handle_fs_copy)
    register_facade_action("system", "fs_trash", _handle_fs_trash)
    register_facade_action("system", "fs_search", _handle_fs_search)
    register_facade_action("system", "fs_find_open", _handle_fs_find_open)
    register_facade_action("system", "fs_grep", _handle_fs_grep)
    register_facade_action("system", "fs_recent", _handle_fs_recent)
    register_facade_action("system", "fs_reveal", _handle_fs_reveal)
    register_facade_action("system", "vscode_open", _handle_vscode_open)
    register_facade_action("system", "git_status", _handle_git_status)
    register_facade_action("system", "git_checkpoint", _handle_git_checkpoint)
    register_facade_action("system", "git_checkpoints", _handle_git_checkpoints)
    register_facade_action("system", "git_rollback", _handle_git_rollback)
    register_facade_action("system", "port_check", _handle_port_check)
    register_facade_action("system", "port_kill", _handle_port_kill)
    register_facade_action("system", "timer", _handle_timer)
    register_facade_action("system", "timers_list", _handle_timers_list)
    register_facade_action("system", "timers_cancel", _handle_timers_cancel)
    register_facade_action("system", "watch_process", _handle_watch_process)
    register_facade_action("system", "shutdown_timer", _handle_shutdown_timer)
    register_facade_action("system", "shutdown_cancel", _handle_shutdown_cancel)
    register_facade_action("system", "wait", _handle_wait)
    register_facade_action("system", "powershell", _handle_powershell)
