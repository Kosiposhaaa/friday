"""Local Windows DPAPI encrypted vault for blind browser secret injection."""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from friday.config import PROJECT_ROOT
from friday.core.storage_utils import atomic_write_json
from friday.tools.win32_utils import load_win32_dll

VAULT_PATH: Path = PROJECT_ROOT / "data" / "vault.json"

_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_VAULT_LOCK = threading.Lock()


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


_crypt32 = load_win32_dll("crypt32")
_kernel32 = load_win32_dll("kernel32")

_crypt32.CryptProtectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    ctypes.wintypes.LPCWSTR,
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.wintypes.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptProtectData.restype = ctypes.wintypes.BOOL

_crypt32.CryptUnprotectData.argtypes = [
    ctypes.POINTER(_DATA_BLOB),
    ctypes.POINTER(ctypes.wintypes.LPWSTR),
    ctypes.POINTER(_DATA_BLOB),
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.wintypes.DWORD,
    ctypes.POINTER(_DATA_BLOB),
]
_crypt32.CryptUnprotectData.restype = ctypes.wintypes.BOOL

_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p


def _slugify_vault_key(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_.-]+", "_", (raw or "").strip().lower()).strip("_.-")
    return clean[:48] or "secret"


def dpapi_encrypt(plaintext: str) -> str:
    """Encrypt UTF-8 plaintext with Windows DPAPI (current user scope) and return base64."""
    raw = (plaintext or "").encode("utf-8")
    if not raw:
        return ""
    buf = (ctypes.c_byte * len(raw)).from_buffer_copy(raw)
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "FridayVaultSecret",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError(f"CryptProtectData failed (winerror={ctypes.GetLastError()})")
    try:
        cipher_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)
    return base64.b64encode(cipher_bytes).decode("ascii")


def dpapi_decrypt(cipher_b64: str) -> str:
    """Decrypt base64 DPAPI payload protected under the current Windows user."""
    raw_b64 = (cipher_b64 or "").strip()
    if not raw_b64:
        return ""
    cipher_bytes = base64.b64decode(raw_b64)
    if not cipher_bytes:
        return ""
    buf = (ctypes.c_byte * len(cipher_bytes)).from_buffer_copy(cipher_bytes)
    in_blob = _DATA_BLOB(len(cipher_bytes), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError(f"CryptUnprotectData failed (winerror={ctypes.GetLastError()})")
    try:
        plain_bytes = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)
    return plain_bytes.decode("utf-8")


def _load_vault_raw(vault_path: Path | None = None) -> dict[str, dict[str, Any]]:
    path = vault_path or VAULT_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries") if isinstance(data, dict) else None
        return entries if isinstance(entries, dict) else {}
    except Exception:
        return {}


def _save_vault_raw(entries: dict[str, dict[str, Any]], vault_path: Path | None = None) -> None:
    path = vault_path or VAULT_PATH
    payload = {"version": 1, "entries": entries}
    atomic_write_json(path, payload)


def vault_list_entries(vault_path: Path | None = None) -> list[dict[str, Any]]:
    """Return ONLY safe vault metadata (slug, label, site, kind, masked) — never plaintext."""
    with _VAULT_LOCK:
        entries = _load_vault_raw(vault_path)
    out: list[dict[str, Any]] = []
    for slug, item in sorted(entries.items()):
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "slug": str(slug),
                "label": str(item.get("label") or slug),
                "site": str(item.get("site") or ""),
                "kind": str(item.get("kind") or "password"),
                "masked": "••••••",
                "updated_at": str(item.get("updated_at") or ""),
            }
        )
    return out


def vault_set_entry(
    slug: str,
    secret: str,
    label: str = "",
    site: str = "",
    kind: str = "password",
    vault_path: Path | None = None,
) -> dict[str, Any]:
    """Encrypt secret via Windows DPAPI and save entry to local vault.json."""
    clean_slug = _slugify_vault_key(slug or label or site)
    clean_secret = str(secret or "")
    if not clean_secret:
        return {"ok": False, "error": "Секрет (пароль/значение) не может быть пустым."}

    cipher_b64 = dpapi_encrypt(clean_secret)
    clean_kind = (kind or "password").strip().lower()
    if clean_kind not in {"password", "login", "api_key", "pin", "note"}:
        clean_kind = "password"

    with _VAULT_LOCK:
        entries = _load_vault_raw(vault_path)
        entries[clean_slug] = {
            "label": (label or clean_slug).strip()[:80],
            "site": (site or "").strip()[:120],
            "kind": clean_kind,
            "cipher_b64": cipher_b64,
            "updated_at": time.strftime("%Y-%m-%d %H:%M"),
        }
        _save_vault_raw(entries, vault_path)

    return {
        "ok": True,
        "slug": clean_slug,
        "label": (label or clean_slug).strip()[:80],
        "site": (site or "").strip()[:120],
        "kind": clean_kind,
        "masked": "••••••",
    }


def vault_delete_entry(slug: str, vault_path: Path | None = None) -> dict[str, Any]:
    """Delete a vault entry by slug."""
    target = _slugify_vault_key(slug)
    with _VAULT_LOCK:
        entries = _load_vault_raw(vault_path)
        if target not in entries:
            return {"ok": False, "error": f"Запись '{slug}' не найдена в сейфе."}
        entries.pop(target, None)
        _save_vault_raw(entries, vault_path)
    return {"ok": True, "slug": target}


def vault_resolve_for_injection(
    token_or_slug: str,
    vault_path: Path | None = None,
) -> tuple[str | None, str]:
    """Resolve 'vault:<slug>' or '<slug>' to decrypted plaintext strictly for DOM injection."""
    raw = (token_or_slug or "").strip()
    if not raw:
        return None, ""
    if raw.lower().startswith("vault:"):
        raw = raw.split(":", 1)[1].strip()
    target = _slugify_vault_key(raw)
    with _VAULT_LOCK:
        entries = _load_vault_raw(vault_path)
        entry = entries.get(target)
        if entry is None:
            low = raw.lower()
            for sl, it in entries.items():
                if low == sl.lower() or low == str((it or {}).get("label") or "").strip().lower():
                    target = sl
                    entry = it
                    break
    if not isinstance(entry, dict) or not entry.get("cipher_b64"):
        return None, target
    try:
        return dpapi_decrypt(str(entry["cipher_b64"])), target
    except Exception:
        return None, target


def redact_vault_tokens(obj: Any, secrets: list[str]) -> Any:
    """Recursively strip decrypted secret strings from returned tool dictionaries/lists."""
    clean_secrets = [s for s in secrets if s]
    if isinstance(obj, str):
        out = obj
        for sec in clean_secrets:
            if sec in out:
                out = out.replace(sec, "[VAULT:masked]")
        return out
    if isinstance(obj, dict):
        out_d: dict[Any, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in {"secret", "password", "cipher_b64"} and isinstance(v, str) and v:
                out_d[k] = "[VAULT:masked]"
            else:
                out_d[k] = redact_vault_tokens(v, clean_secrets)
        return out_d
    if isinstance(obj, list):
        return [redact_vault_tokens(x, clean_secrets) for x in obj]
    return obj
