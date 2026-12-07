"""Centralized security policy for Friday: secret path protection, PowerShell classification, and localhost guards."""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlparse

from friday.config import PROJECT_ROOT

_BENIGN_ENV_NAMES = frozenset({".env.example", ".env.sample", ".env.template"})

_SENSITIVE_FILENAMES = frozenset({
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".env.prod",
    ".env.dev",
    "credentials.json",
    "token.json",
    "mail_accounts.json",
    "vault.bin",
    "vault.json",
    "vault.dat",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "ntuser.dat",
})

_SENSITIVE_EXTENSIONS = frozenset({
    ".session",
    ".session-journal",
    ".session-wal",
    ".session-shm",
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".kdbx",
})

_PS_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![a-z0-9_])\.env(?!\.(?:example|sample|template)\b)(?:\.[a-z0-9_-]+)?\b", re.IGNORECASE),
    re.compile(r"\bcredentials\.json\b", re.IGNORECASE),
    re.compile(r"\btoken\.json\b", re.IGNORECASE),
    re.compile(r"\.session(?:-(?:journal|wal|shm))?\b", re.IGNORECASE),
    re.compile(r"\bvault\.(?:bin|json|dat)\b", re.IGNORECASE),
    re.compile(r"(?:[\\/]|^)\.ssh(?:[\\/]|$)", re.IGNORECASE),
    re.compile(r"\bid_(?:rsa|ed25519|ecdsa|dsa)\b", re.IGNORECASE),
    re.compile(r"\b(?:get-childitem|gci|dir|ls)\s+env:", re.IGNORECASE),
    re.compile(
        r"\$env:(?:gemini|groq|deepgram|telegram|fish_audio|"
        r"friday_openai_compat_api_key|friday_tg_call_relay_token)\w*",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:cryptunprotectdata|mimikatz|lsass)\b", re.IGNORECASE),
)

_PS_CONFIRM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("remove-item", re.compile(r"\bremove-item\b", re.IGNORECASE)),
    ("rm", re.compile(r"\brm\b", re.IGNORECASE)),
    ("del", re.compile(r"\bdel\b", re.IGNORECASE)),
    ("erase", re.compile(r"\berase\b", re.IGNORECASE)),
    ("rmdir", re.compile(r"\brmdir\b", re.IGNORECASE)),
    ("rd", re.compile(r"\brd\b", re.IGNORECASE)),
    ("format-", re.compile(r"\bformat-", re.IGNORECASE)),
    ("clear-disk", re.compile(r"\bclear-disk\b", re.IGNORECASE)),
    ("shutdown", re.compile(r"\bshutdown\b", re.IGNORECASE)),
    ("stop-computer", re.compile(r"\bstop-computer\b", re.IGNORECASE)),
    ("restart-computer", re.compile(r"\brestart-computer\b", re.IGNORECASE)),
    ("reg delete", re.compile(r"\breg(?:\.exe)?\s+delete\b", re.IGNORECASE)),
    ("taskkill /f", re.compile(r"\btaskkill\s+/f\b", re.IGNORECASE)),
    ("diskpart", re.compile(r"\bdiskpart\b", re.IGNORECASE)),
    ("bcdedit", re.compile(r"\bbcdedit\b", re.IGNORECASE)),
    ("sc delete", re.compile(r"\bsc(?:\.exe)?\s+delete\b", re.IGNORECASE)),
    ("net user", re.compile(r"\bnet(?:\.exe)?\s+user\b", re.IGNORECASE)),
    ("clear-recyclebin", re.compile(r"\bclear-recyclebin\b", re.IGNORECASE)),
    ("invoke-webrequest", re.compile(r"\b(?:invoke-webrequest|invoke-restmethod|iwr|irm|curl|wget)\b", re.IGNORECASE)),
    ("downloadstring", re.compile(r"\b(?:downloadstring|downloadfile)\b", re.IGNORECASE)),
    ("invoke-expression", re.compile(r"\b(?:invoke-expression|iex)\b", re.IGNORECASE)),
    ("encodedcommand", re.compile(r"(?:^|\s)-e(?:nc|ncodedcommand|c)?\s+[A-Za-z0-9+/=]{12,}", re.IGNORECASE)),
    ("frombase64string", re.compile(r"\bfrombase64string\b", re.IGNORECASE)),
    ("start-process", re.compile(r"\bstart-process\b", re.IGNORECASE)),
    ("set-executionpolicy", re.compile(r"\bset-executionpolicy\b", re.IGNORECASE)),
    ("reg add", re.compile(r"\breg(?:\.exe)?\s+add\b", re.IGNORECASE)),
    ("net localgroup", re.compile(r"\bnet(?:\.exe)?\s+localgroup\b", re.IGNORECASE)),
    ("schtasks", re.compile(r"\bschtasks(?:\.exe)?\b", re.IGNORECASE)),
    ("new-service", re.compile(r"\bnew-service\b", re.IGNORECASE)),
    ("set-itemproperty", re.compile(r"\bset-itemproperty\b", re.IGNORECASE)),
    ("defender-pref", re.compile(r"\b(?:add|set)-mppreference\b", re.IGNORECASE)),
    ("file-write", re.compile(r"\b(?:set-content|add-content|out-file|move-item|rename-item|copy-item)\b", re.IGNORECASE)),
    ("redirect", re.compile(r"(?:^|[^-2&])>(?:>)?\s*[^&\s]")),
)

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WS_EXT_ORIGIN_RE = re.compile(r"^(?:chrome-extension|moz-extension|extension|edge-extension)://[a-z0-9._-]+$", re.IGNORECASE)
_WS_SPICETIFY_ORIGIN_RE = re.compile(
    r"^(?:https?://xpui\.app\.spotify\.com|(?:chrome-extension|edge-extension)://[a-z0-9._-]+)$",
    re.IGNORECASE,
)


def _safe_resolve(path: str | Path) -> Path:
    raw = str(path).strip().strip("\"'")
    try:
        expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
        return expanded.resolve(strict=False)
    except Exception:
        return Path(os.path.normpath(raw))


def is_sensitive_path(path: str | Path) -> tuple[bool, str]:
    """Return (True, reason) if path points to secrets, tokens, private keys, or Friday vault/session files."""
    resolved = _safe_resolve(path)
    name_low = resolved.name.lower()

    if not name_low:
        return False, ""
    if name_low in _BENIGN_ENV_NAMES:
        return False, ""

    if name_low in _SENSITIVE_FILENAMES:
        return True, f"Доступ к секретному файлу «{resolved.name}» заблокирован политикой безопасности."

    if name_low.startswith(".env."):
        return True, f"Доступ к файлу окружения «{resolved.name}» заблокирован политикой безопасности."

    suffix_low = resolved.suffix.lower()
    if suffix_low in _SENSITIVE_EXTENSIONS or ".session-" in name_low:
        return True, f"Доступ к файлу ключей/сессии «{resolved.name}» заблокирован политикой безопасности."

    ssh_dir = _safe_resolve(Path.home() / ".ssh")
    try:
        if resolved == ssh_dir or resolved.is_relative_to(ssh_dir):
            return True, "Доступ к каталогу SSH-ключей (~/.ssh) заблокирован политикой безопасности."
    except Exception:
        pass

    proj_root = _safe_resolve(PROJECT_ROOT)
    try:
        if resolved.is_relative_to(proj_root):
            if name_low.startswith("vault") or ("ayugram" in name_low and ".session" in name_low):
                return True, f"Доступ к защищённому файлу проекта «{resolved.name}» заблокирован политикой безопасности."
    except Exception:
        pass

    return False, ""


def classify_powershell_command(command: str) -> tuple[str, str]:
    """Classify a PowerShell command as 'blocked_secret', 'needs_confirmation', or 'safe'."""
    cmd = " ".join((command or "").split()).strip()
    if not cmd:
        return "safe", ""

    for pat in _PS_SECRET_PATTERNS:
        if pat.search(cmd):
            return (
                "blocked_secret",
                "Команда пытается обратиться к секретам/ключам (.env, сессиям, токенам, SSH или хранилищу) и полностью заблокирована.",
            )

    for label, pat in _PS_CONFIRM_PATTERNS:
        if pat.search(cmd):
            return (
                "needs_confirmation",
                f"Обнаружена потенциально опасная или сетевая команда ('{label}'). Нужен явный апрув пользователя.",
            )

    return "safe", ""


def is_allowed_local_host(host_header: str, expected_port: int | None = None) -> bool:
    """Validate HTTP/WS Host header is strictly loopback (127.0.0.1 / localhost / [::1]) and matches expected port."""
    clean = (host_header or "").strip().lower()
    if not clean:
        return True

    port: int | None = None
    host = clean
    if clean.startswith("["):
        end_br = clean.find("]")
        if end_br <= 1:
            return False
        host = clean[1:end_br]
        rest = clean[end_br + 1 :]
        if rest.startswith(":"):
            if not rest[1:].isdigit():
                return False
            port = int(rest[1:])
        elif rest:
            return False
    elif ":" in clean:
        parts = clean.rsplit(":", 1)
        if not parts[1].isdigit():
            return False
        host = parts[0]
        port = int(parts[1])

    if host not in _LOCAL_HOSTS:
        return False
    if expected_port is not None and port is not None and port != int(expected_port):
        return False
    return True


def is_allowed_panel_origin(origin_header: str, expected_port: int) -> bool:
    """Validate Origin header for WebControlPanel HTTP requests."""
    clean = (origin_header or "").strip()
    if not clean:
        return True
    try:
        parsed = urlparse(clean)
    except Exception:
        return False
    if (parsed.scheme or "").lower() != "http":
        return False
    host = (parsed.hostname or "").lower()
    if host not in _LOCAL_HOSTS:
        return False
    port = parsed.port if parsed.port is not None else 80
    return port == int(expected_port)


def is_allowed_sec_fetch_site(sec_fetch_site: str) -> bool:
    """Allow only same-origin or direct navigation (none) when Sec-Fetch-Site is present."""
    clean = (sec_fetch_site or "").strip().lower()
    if not clean:
        return True
    return clean in {"same-origin", "none"}


def is_allowed_ws_origin(origin_header: str, allowed_kind: str = "browser_extension") -> bool:
    """Validate WebSocket Origin header for Browser Bridge (extension only) or Spicetify."""
    clean = (origin_header or "").strip()
    if not clean:
        return True
    if allowed_kind == "spicetify":
        return bool(_WS_SPICETIFY_ORIGIN_RE.fullmatch(clean))
    return bool(_WS_EXT_ORIGIN_RE.fullmatch(clean))
