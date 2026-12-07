"""Voice-controlled Git & ZIP project checkpoints with git-stash safety net and confirm_gate."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
import uuid
import zipfile

import win32gui

from friday.config import get_projects_dir
from friday.core.confirm_gate import request_confirmation
from friday.core.event_bus import (
    TOPIC_CHECKPOINT_CREATED,
    TOPIC_CHECKPOINT_ROLLED_BACK,
    emit,
)
from friday.core.security import is_sensitive_path
from friday.core.storage_utils import atomic_write_json
from friday.tools.dev_and_timers import _list_project_names, resolve_project_dir
from friday.tools.explorer_fs import get_explorer_context, resolve_user_path

CHECKPOINT_PREFIX = "[friday-checkpoint]"
ZIP_CHECKPOINTS_DIRNAME = ".friday_checkpoints"
ZIP_MANIFEST_NAME = "manifest.json"

_ZIP_SKIP_DIRS = frozenset({
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".friday_checkpoints",
    "dist",
    "build",
    ".next",
    "target",
    "cache",
    "logs",
})
_MAX_ZIP_FILE_BYTES = 25 * 1024 * 1024
_MAX_ZIP_TOTAL_BYTES = 100 * 1024 * 1024
_MAX_ZIP_FILES = 5000

_IDE_TITLE_HINTS = (
    "visual studio code",
    "vscode",
    "cursor",
    "antigravity",
    "pycharm",
    "windsurf",
)


def _run_git(target: Path, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        ["git", "-C", str(target), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        creationflags=flags,
    )


def _is_git_repo(target: Path) -> bool:
    if (target / ".git").exists():
        return True
    try:
        proc = _run_git(target, "rev-parse", "--is-inside-work-tree", timeout=3.0)
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"
    except Exception:
        return False


def _resolve_checkpoint_dir(project: str = "") -> Path | None:
    raw = (project or "").strip().strip("\"'")
    if raw:
        proj = resolve_project_dir(raw)
        if proj is not None:
            return proj
        cand = resolve_user_path(raw)
        if cand.is_dir():
            return cand.resolve()
        return None

    # 1. Active Windows Explorer folder if it's a git repo or inside projects dir
    try:
        exp = get_explorer_context()
        af = str(exp.get("active_folder") or "").strip()
        if af:
            af_path = Path(af)
            if af_path.is_dir():
                af_res = af_path.resolve()
                proj_root = get_projects_dir().resolve()
                in_projects = False
                try:
                    in_projects = af_res.is_relative_to(proj_root) and af_res != proj_root
                except Exception:
                    in_projects = False
                if (af_res / ".git").exists() or in_projects:
                    return af_res
    except Exception:
        pass

    # 2. Foreground IDE window title mentioning a known project folder
    try:
        fg_title = (win32gui.GetWindowText(win32gui.GetForegroundWindow()) or "").strip().lower()
        if fg_title and any(hint in fg_title for hint in _IDE_TITLE_HINTS):
            proj_root = get_projects_dir()
            if proj_root.is_dir():
                dirs = sorted(
                    (d for d in proj_root.iterdir() if d.is_dir() and not d.name.startswith(".")),
                    key=lambda d: len(d.name),
                    reverse=True,
                )
                for d in dirs:
                    if re.search(rf"(?<![a-z0-9_-]){re.escape(d.name.lower())}(?![a-z0-9_-])", fg_title):
                        return d.resolve()
    except Exception:
        pass

    return resolve_project_dir("")


def _check_dir_security(target: Path) -> dict[str, Any] | None:
    blocked, reason = is_sensitive_path(target)
    if blocked:
        return {"status": "blocked_secret", "error": reason}
    return None


def _sanitize_label(label: str) -> str:
    clean = " ".join((label or "").split()).strip()
    clean = re.sub(r"[\r\n\t]+", " ", clean).strip()
    return clean[:120]


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ_-]+", "-", (text or "").strip()).strip("-_")
    return clean[:32] or "snapshot"


def _parse_porcelain_z(raw: str) -> list[tuple[str, str]]:
    """Parse `git status --porcelain -z -uall` output into [(xy, rel_path), ...]."""
    if not raw:
        return []
    tokens = raw.split("\0")
    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok or len(tok) < 4:
            continue
        xy = tok[:2]
        rel_path = tok[3:]
        entries.append((xy, rel_path))
        if ("R" in xy or "C" in xy) and idx < len(tokens):
            idx += 1
    return entries


def _git_branch(target: Path) -> str:
    proc = _run_git(target, "symbolic-ref", "--short", "HEAD", timeout=3.0)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    proc2 = _run_git(target, "rev-parse", "--abbrev-ref", "HEAD", timeout=3.0)
    return proc2.stdout.strip() if proc2.returncode == 0 else ""


def _git_head_info(target: Path) -> tuple[str, str]:
    proc = _run_git(target, "rev-parse", "--verify", "HEAD", timeout=3.0)
    if proc.returncode != 0:
        return "", ""
    full = proc.stdout.strip()
    short_proc = _run_git(target, "rev-parse", "--short", "HEAD", timeout=3.0)
    short = short_proc.stdout.strip() if short_proc.returncode == 0 else full[:7]
    return full, short


def _git_identity_args(target: Path) -> list[str]:
    args: list[str] = []
    name_p = _run_git(target, "config", "user.name", timeout=3.0)
    if name_p.returncode != 0 or not name_p.stdout.strip():
        args.extend(["-c", "user.name=Friday Checkpoint"])
    email_p = _run_git(target, "config", "user.email", timeout=3.0)
    if email_p.returncode != 0 or not email_p.stdout.strip():
        args.extend(["-c", "user.email=friday@local"])
    return args


def _git_log_entries(target: Path, limit: int = 40) -> list[dict[str, str]]:
    proc = _run_git(target, "log", f"-n{max(1, int(limit))}", "--format=%H%x1f%h%x1f%ci%x1f%s", timeout=5.0)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    out: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split("\x1f", 3)
        if len(parts) != 4:
            continue
        full, short, date_s, subj = parts
        out.append({
            "hash": full.strip(),
            "short": short.strip(),
            "date": date_s.strip(),
            "subject": subj.strip(),
        })
    return out


# ── Git Checkpoint Implementation ──────────────────────────────────────────────────────────


def _git_create_checkpoint(target: Path, label: str = "", include_untracked: bool = True) -> dict[str, Any]:
    st_proc = _run_git(target, "status", "--porcelain", "-z", "-uall", timeout=10.0)
    if st_proc.returncode != 0:
        return {
            "status": "error",
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "error": (st_proc.stderr or st_proc.stdout or "Ошибка git status.").strip(),
        }

    branch = _git_branch(target)
    _, head_short = _git_head_info(target)
    entries = _parse_porcelain_z(st_proc.stdout)
    if not entries:
        return {
            "status": "clean",
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "branch": branch,
            "commit": head_short,
            "message": "Нет несохранённых изменений — рабочее дерево чистое.",
        }

    safe_paths: list[str] = []
    skipped_sensitive: list[str] = []
    for xy, rel_path in entries:
        if xy == "??" and not include_untracked:
            continue
        blocked, _ = is_sensitive_path(target / rel_path)
        if blocked:
            skipped_sensitive.append(rel_path)
            continue
        safe_paths.append(rel_path)

    if not safe_paths:
        return {
            "status": "clean",
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "branch": branch,
            "commit": head_short,
            "skipped_sensitive": skipped_sensitive,
            "message": "Изменений для коммита нет (чувствительные файлы пропущены политикой безопасности).",
        }

    chunk_size = 100
    for idx in range(0, len(safe_paths), chunk_size):
        chunk = safe_paths[idx : idx + chunk_size]
        add_proc = _run_git(target, "add", "--", *chunk, timeout=15.0)
        if add_proc.returncode != 0:
            return {
                "status": "error",
                "mode": "git",
                "project": target.name,
                "path": str(target),
                "error": (add_proc.stderr or add_proc.stdout or "Не удалось выполнить git add.").strip(),
            }

    staged_proc = _run_git(target, "diff", "--cached", "--name-only", timeout=5.0)
    staged_files = [ln.strip() for ln in (staged_proc.stdout or "").splitlines() if ln.strip()]
    if not staged_files:
        return {
            "status": "clean",
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "branch": branch,
            "commit": head_short,
            "skipped_sensitive": skipped_sensitive,
            "message": "Индекс пуст — нечего коммитить.",
        }

    clean_label = _sanitize_label(label)
    commit_msg = (
        f"{CHECKPOINT_PREFIX} {clean_label}"
        if clean_label
        else f"{CHECKPOINT_PREFIX} Snapshot {time.strftime('%Y-%m-%d %H:%M:%S')}"
    )
    id_args = _git_identity_args(target)
    commit_proc = _run_git(target, *id_args, "commit", "-m", commit_msg, timeout=20.0)
    if commit_proc.returncode != 0:
        return {
            "status": "error",
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "error": (commit_proc.stderr or commit_proc.stdout or "Ошибка git commit.").strip(),
        }

    full_sha, short_sha = _git_head_info(target)
    branch_now = _git_branch(target)
    emit(
        TOPIC_CHECKPOINT_CREATED,
        {
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "branch": branch_now,
            "commit": short_sha,
            "label": clean_label,
            "files_count": len(staged_files),
        },
        source="checkpoint",
    )
    return {
        "status": "ok",
        "mode": "git",
        "project": target.name,
        "path": str(target),
        "branch": branch_now,
        "commit": short_sha,
        "commit_full": full_sha,
        "label": clean_label,
        "commit_message": commit_msg,
        "files_count": len(staged_files),
        "skipped_sensitive": skipped_sensitive,
    }


def _git_list_checkpoints(target: Path, limit: int = 10) -> dict[str, Any]:
    lim = max(1, min(30, int(limit or 10)))
    branch = _git_branch(target)
    st_proc = _run_git(target, "status", "--porcelain", "-z", "-uall", timeout=5.0)
    dirty = bool(st_proc.stdout)
    commits = _git_log_entries(target, limit=max(40, lim))
    checkpoints: list[dict[str, str]] = []
    for item in commits:
        subj = item["subject"]
        if subj.startswith(CHECKPOINT_PREFIX):
            checkpoints.append({
                "commit": item["short"],
                "commit_full": item["hash"],
                "date": item["date"],
                "label": subj[len(CHECKPOINT_PREFIX) :].strip() or "Snapshot",
                "subject": subj,
            })

    stash_proc = _run_git(target, "stash", "list", "-n", "10", "--format=%gd%x1f%ci%x1f%gs", timeout=5.0)
    stashes: list[dict[str, str]] = []
    if stash_proc.returncode == 0 and stash_proc.stdout.strip():
        for line in stash_proc.stdout.splitlines():
            parts = line.split("\x1f", 2)
            if len(parts) == 3:
                stashes.append({
                    "ref": parts[0].strip(),
                    "date": parts[1].strip(),
                    "message": parts[2].strip(),
                })

    return {
        "status": "ok",
        "mode": "git",
        "project": target.name,
        "path": str(target),
        "branch": branch,
        "dirty": dirty,
        "checkpoints": checkpoints[:lim],
        "recent_commits": commits[:lim],
        "stashes": stashes,
    }


def _resolve_git_rollback_target(
    target: Path,
    target_ref: str,
    steps: int,
    is_dirty: bool,
) -> tuple[dict[str, str] | None, dict[str, Any] | None]:
    head_full, _ = _git_head_info(target)
    if not head_full:
        return None, {
            "status": "nothing_to_rollback",
            "mode": "git",
            "project": target.name,
            "error": "В репозитории ещё нет коммитов для отката.",
        }

    commits = _git_log_entries(target, limit=50)
    clean_ref = (target_ref or "").strip()
    if clean_ref:
        rev_p = _run_git(target, "rev-parse", "--verify", f"{clean_ref}^{{commit}}", timeout=5.0)
        if rev_p.returncode == 0:
            full = rev_p.stdout.strip()
            meta_p = _run_git(target, "log", "-n", "1", "--format=%H%x1f%h%x1f%s", full, timeout=5.0)
            parts = (meta_p.stdout or "").strip().split("\x1f", 2)
            if len(parts) == 3:
                return {"hash": parts[0], "short": parts[1], "subject": parts[2]}, None
        needle = clean_ref.lower()
        for c in commits:
            if c["subject"].startswith(CHECKPOINT_PREFIX) and needle in c["subject"].lower():
                return c, None
        for c in commits:
            if needle in c["subject"].lower() or c["short"].lower().startswith(needle):
                return c, None
        return None, {
            "status": "not_found",
            "mode": "git",
            "project": target.name,
            "query": clean_ref,
            "error": f"Чекпоинт или коммит «{clean_ref}» не найден.",
        }

    if int(steps or 0) > 0:
        n_steps = max(1, min(50, int(steps)))
        rev_p = _run_git(target, "rev-parse", "--verify", f"HEAD~{n_steps}^{{commit}}", timeout=5.0)
        if rev_p.returncode != 0:
            return None, {
                "status": "not_found",
                "mode": "git",
                "project": target.name,
                "error": f"Нет коммита на {n_steps} шаг(ов) назад.",
            }
        full = rev_p.stdout.strip()
        meta_p = _run_git(target, "log", "-n", "1", "--format=%H%x1f%h%x1f%s", full, timeout=5.0)
        parts = (meta_p.stdout or "").strip().split("\x1f", 2)
        if len(parts) == 3:
            return {"hash": parts[0], "short": parts[1], "subject": parts[2]}, None

    cp_commits = [c for c in commits if c["subject"].startswith(CHECKPOINT_PREFIX)]
    if cp_commits:
        latest_cp = cp_commits[0]
        if latest_cp["hash"] != head_full or is_dirty:
            return latest_cp, None
        if len(cp_commits) >= 2:
            return cp_commits[1], None
        if len(commits) >= 2:
            return commits[1], None
        return None, {
            "status": "nothing_to_rollback",
            "mode": "git",
            "project": target.name,
            "error": "Рабочее дерево чистое и более ранних чекпоинтов для отката нет.",
        }

    if is_dirty:
        return commits[0], None
    if len(commits) >= 2:
        return commits[1], None
    return None, {
        "status": "nothing_to_rollback",
        "mode": "git",
        "project": target.name,
        "error": "Рабочее дерево чистое и более ранних коммитов для отката нет.",
    }


def _git_rollback_checkpoint(target: Path, target_ref: str = "", steps: int = 0) -> dict[str, Any]:
    st_proc = _run_git(target, "status", "--porcelain", "-z", "-uall", timeout=8.0)
    is_dirty = bool(st_proc.stdout)
    target_info, err_res = _resolve_git_rollback_target(target, target_ref, steps, is_dirty)
    if err_res is not None or target_info is None:
        return err_res or {"status": "error", "error": "Не удалось определить цель отката."}

    target_full = target_info["hash"]
    target_short = target_info["short"]
    target_subject = target_info["subject"]

    title = f"Откатить {target.name} к {target_short}?"
    detail = f"{target_subject[:90]}" + (" • Текущие правки сохранятся в git stash" if is_dirty else "")
    gate = request_confirmation("checkpoint_rollback", title, detail=detail)
    if not gate.get("approved"):
        return {
            "status": "needs_confirmation",
            "blocked_by": "confirm_gate",
            "mode": "git",
            "project": target.name,
            "target_commit": target_short,
            "target_subject": target_subject,
            "will_stash": is_dirty,
            "error": "Откат требует подтверждения пользователя.",
        }

    head_full, previous_head = _git_head_info(target)
    st_now = _run_git(target, "status", "--porcelain", "-z", "-uall", timeout=8.0)
    dirty_now = bool(st_now.stdout)
    stash_created = False
    stash_ref = ""

    if dirty_now:
        stash_msg = f"friday-safety-before-rollback-{target_short}-{time.strftime('%Y%m%d_%H%M%S')}"
        stash_proc = _run_git(target, "stash", "push", "--include-untracked", "-m", stash_msg, timeout=20.0)
        if stash_proc.returncode != 0:
            return {
                "status": "error",
                "mode": "git",
                "project": target.name,
                "path": str(target),
                "error": (
                    "Не удалось сохранить текущие правки в git stash — откат отменён: "
                    + (stash_proc.stderr or stash_proc.stdout or "").strip()
                ),
            }
        stash_created = True
        list_p = _run_git(target, "stash", "list", "-n", "1", "--format=%gd: %gs", timeout=5.0)
        stash_ref = (list_p.stdout or "").strip() or stash_msg

    still_dirty = bool(_run_git(target, "status", "--porcelain", "-z", "-uall", timeout=5.0).stdout)
    if target_full != head_full or still_dirty:
        reset_proc = _run_git(target, "reset", "--hard", target_full, timeout=20.0)
        if reset_proc.returncode != 0:
            return {
                "status": "error",
                "mode": "git",
                "project": target.name,
                "path": str(target),
                "stashed": stash_created,
                "stash_ref": stash_ref,
                "error": (reset_proc.stderr or reset_proc.stdout or "Ошибка git reset --hard.").strip(),
            }

    branch_now = _git_branch(target)
    emit(
        TOPIC_CHECKPOINT_ROLLED_BACK,
        {
            "mode": "git",
            "project": target.name,
            "path": str(target),
            "from_commit": previous_head,
            "to_commit": target_short,
            "stashed": stash_created,
            "stash_ref": stash_ref,
        },
        source="checkpoint",
    )
    return {
        "status": "ok",
        "mode": "git",
        "project": target.name,
        "path": str(target),
        "branch": branch_now,
        "previous_commit": previous_head,
        "commit": target_short,
        "commit_full": target_full,
        "commit_subject": target_subject,
        "stashed": stash_created,
        "stash_ref": stash_ref,
    }


# ── Non-Git ZIP Snapshot Fallback ──────────────────────────────────────────────────────────


def _zip_dir_and_manifest(target: Path) -> tuple[Path, Path]:
    cp_dir = target / ZIP_CHECKPOINTS_DIRNAME
    return cp_dir, cp_dir / ZIP_MANIFEST_NAME


def _load_zip_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"checkpoints": [], "safety_backups": []}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "checkpoints": list(data.get("checkpoints") or []),
                "safety_backups": list(data.get("safety_backups") or []),
            }
    except Exception:
        pass
    return {"checkpoints": [], "safety_backups": []}


def _save_zip_manifest(manifest_path: Path, data: dict[str, Any]) -> None:
    atomic_write_json(manifest_path, data)


def _write_project_zip(target: Path, zip_path: Path) -> tuple[int, list[str]]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    file_count = 0
    total_bytes = 0
    skipped_sensitive: list[str] = []

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d.lower() not in _ZIP_SKIP_DIRS and not d.lower().endswith(".webview2")
            )
            for fname in sorted(filenames):
                if file_count >= _MAX_ZIP_FILES or total_bytes >= _MAX_ZIP_TOTAL_BYTES:
                    break
                fpath = Path(dirpath) / fname
                rel = fpath.relative_to(target).as_posix()
                blocked, _ = is_sensitive_path(fpath)
                if blocked:
                    skipped_sensitive.append(rel)
                    continue
                try:
                    sz = fpath.stat().st_size
                except OSError:
                    continue
                if sz > _MAX_ZIP_FILE_BYTES or (total_bytes + sz) > _MAX_ZIP_TOTAL_BYTES:
                    continue
                try:
                    zf.write(fpath, arcname=rel)
                    file_count += 1
                    total_bytes += sz
                except OSError:
                    continue
            if file_count >= _MAX_ZIP_FILES or total_bytes >= _MAX_ZIP_TOTAL_BYTES:
                break

    return file_count, skipped_sensitive


def _zip_create_checkpoint(target: Path, label: str = "") -> dict[str, Any]:
    cp_dir, manifest_path = _zip_dir_and_manifest(target)
    clean_label = _sanitize_label(label) or f"Snapshot {time.strftime('%Y-%m-%d %H:%M:%S')}"
    cp_id = uuid.uuid4().hex[:6]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    zip_name = f"cp_{stamp}_{cp_id}_{_slugify(clean_label)}.zip"
    zip_path = cp_dir / zip_name

    try:
        files_count, skipped_sensitive = _write_project_zip(target, zip_path)
    except Exception as exc:
        return {
            "status": "error",
            "mode": "zip",
            "project": target.name,
            "path": str(target),
            "error": f"Не удалось создать zip-снапшот: {exc}",
        }

    manifest = _load_zip_manifest(manifest_path)
    entry = {
        "id": cp_id,
        "label": clean_label,
        "zip_file": zip_name,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files_count": files_count,
    }
    manifest["checkpoints"].insert(0, entry)
    manifest["checkpoints"] = manifest["checkpoints"][:50]
    _save_zip_manifest(manifest_path, manifest)

    emit(
        TOPIC_CHECKPOINT_CREATED,
        {
            "mode": "zip",
            "project": target.name,
            "path": str(target),
            "checkpoint_id": cp_id,
            "label": clean_label,
            "zip_file": zip_name,
            "files_count": files_count,
        },
        source="checkpoint",
    )
    return {
        "status": "ok",
        "mode": "zip",
        "project": target.name,
        "path": str(target),
        "checkpoint_id": cp_id,
        "label": clean_label,
        "zip_file": zip_name,
        "files_count": files_count,
        "skipped_sensitive": skipped_sensitive,
    }


def _zip_list_checkpoints(target: Path, limit: int = 10) -> dict[str, Any]:
    lim = max(1, min(30, int(limit or 10)))
    cp_dir, manifest_path = _zip_dir_and_manifest(target)
    manifest = _load_zip_manifest(manifest_path)
    cps = [c for c in manifest["checkpoints"] if (cp_dir / str(c.get("zip_file") or "")).is_file()]
    backups = [b for b in manifest["safety_backups"] if (cp_dir / str(b.get("zip_file") or "")).is_file()]
    return {
        "status": "ok",
        "mode": "zip",
        "project": target.name,
        "path": str(target),
        "checkpoints": cps[:lim],
        "safety_backups": backups[:10],
    }


def _zip_rollback_checkpoint(target: Path, target_ref: str = "", steps: int = 0) -> dict[str, Any]:
    cp_dir, manifest_path = _zip_dir_and_manifest(target)
    manifest = _load_zip_manifest(manifest_path)
    cps = [c for c in manifest["checkpoints"] if (cp_dir / str(c.get("zip_file") or "")).is_file()]
    if not cps:
        return {
            "status": "nothing_to_rollback",
            "mode": "zip",
            "project": target.name,
            "error": "В папке нет сохранённых zip-чекпоинтов.",
        }

    chosen: dict[str, Any] | None = None
    clean_ref = (target_ref or "").strip()
    if clean_ref:
        needle = clean_ref.lower()
        for c in cps:
            if (
                str(c.get("id") or "").lower() == needle
                or str(c.get("zip_file") or "").lower() == needle
                or needle in str(c.get("label") or "").lower()
            ):
                chosen = c
                break
        if chosen is None:
            return {
                "status": "not_found",
                "mode": "zip",
                "project": target.name,
                "query": clean_ref,
                "error": f"Снапшот «{clean_ref}» не найден.",
            }
    elif int(steps or 0) > 0:
        idx = min(len(cps) - 1, max(0, int(steps) - 1))
        chosen = cps[idx]
    else:
        chosen = cps[0]

    cp_id = str(chosen.get("id") or "")
    cp_label = str(chosen.get("label") or "Snapshot")
    zip_path = cp_dir / str(chosen.get("zip_file") or "")

    gate = request_confirmation(
        "checkpoint_rollback",
        f"Откатить {target.name} к снапшоту {cp_id}?",
        detail=f"{cp_label[:90]} • Текущие файлы сохранятся в страховочный zip",
    )
    if not gate.get("approved"):
        return {
            "status": "needs_confirmation",
            "blocked_by": "confirm_gate",
            "mode": "zip",
            "project": target.name,
            "checkpoint_id": cp_id,
            "label": cp_label,
            "error": "Откат требует подтверждения пользователя.",
        }

    safety_name = f"safety_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.zip"
    safety_path = cp_dir / safety_name
    try:
        _write_project_zip(target, safety_path)
    except Exception as exc:
        return {
            "status": "error",
            "mode": "zip",
            "project": target.name,
            "error": f"Не удалось создать страховочный zip — откат отменён: {exc}",
        }

    target_root_resolved = target.resolve()
    restored_count = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member = info.filename.replace("\\", "/")
            if member.startswith("/") or ".." in Path(member).parts:
                continue
            dest = (target / member).resolve()
            try:
                if not dest.is_relative_to(target_root_resolved):
                    continue
            except Exception:
                continue
            blocked, _ = is_sensitive_path(dest)
            if blocked:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_f, open(dest, "wb") as dst_f:
                dst_f.write(src_f.read())
            restored_count += 1

    manifest["safety_backups"].insert(
        0,
        {
            "zip_file": safety_name,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "before_rollback_to": cp_id,
        },
    )
    manifest["safety_backups"] = manifest["safety_backups"][:20]
    _save_zip_manifest(manifest_path, manifest)

    emit(
        TOPIC_CHECKPOINT_ROLLED_BACK,
        {
            "mode": "zip",
            "project": target.name,
            "path": str(target),
            "checkpoint_id": cp_id,
            "label": cp_label,
            "safety_backup": safety_name,
        },
        source="checkpoint",
    )
    return {
        "status": "ok",
        "mode": "zip",
        "project": target.name,
        "path": str(target),
        "checkpoint_id": cp_id,
        "label": cp_label,
        "restored_files": restored_count,
        "safety_backup": safety_name,
    }


# ── Public API ─────────────────────────────────────────────────────────────────────────────


def create_checkpoint(
    project: str = "",
    label: str = "",
    include_untracked: bool = True,
) -> dict[str, Any]:
    """Create a Git commit checkpoint (or ZIP snapshot if not a Git repo), skipping secret files."""
    target = _resolve_checkpoint_dir(project)
    if target is None:
        return {
            "status": "not_found",
            "available_projects": _list_project_names()[:20],
            "error": f"Проект '{project}' не найден.",
        }
    sec = _check_dir_security(target)
    if sec is not None:
        return sec
    if _is_git_repo(target):
        return _git_create_checkpoint(target, label=label, include_untracked=include_untracked)
    return _zip_create_checkpoint(target, label=label)


def list_checkpoints(project: str = "", limit: int = 10) -> dict[str, Any]:
    """List saved Friday checkpoints (and recent commits/stashes for Git repos)."""
    target = _resolve_checkpoint_dir(project)
    if target is None:
        return {
            "status": "not_found",
            "available_projects": _list_project_names()[:20],
            "error": f"Проект '{project}' не найден.",
        }
    sec = _check_dir_security(target)
    if sec is not None:
        return sec
    if _is_git_repo(target):
        return _git_list_checkpoints(target, limit=limit)
    return _zip_list_checkpoints(target, limit=limit)


def rollback_checkpoint(
    project: str = "",
    target_ref: str = "",
    steps: int = 0,
) -> dict[str, Any]:
    """Roll back project to a checkpoint after mandatory confirm_gate approval and git stash / ZIP backup."""
    target = _resolve_checkpoint_dir(project)
    if target is None:
        return {
            "status": "not_found",
            "available_projects": _list_project_names()[:20],
            "error": f"Проект '{project}' не найден.",
        }
    sec = _check_dir_security(target)
    if sec is not None:
        return sec
    if _is_git_repo(target):
        return _git_rollback_checkpoint(target, target_ref=target_ref, steps=steps)
    return _zip_rollback_checkpoint(target, target_ref=target_ref, steps=steps)
