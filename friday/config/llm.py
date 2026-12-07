"""LLM provider, API keys, proxy, OpenAI-compatible presets and agent execution settings."""

from __future__ import annotations

import ipaddress
import os
import re
from typing import Any

from friday.config.base import (
    DEFAULT_MAX_STEPS,
    DEFAULT_MODEL,
    DEFAULT_NET_MODE,
    DEFAULT_PROXY_URL,
    NET_MODES,
    _active_env_path,
    _clamp_int,
    _load_cfg,
    _upsert_env,
)
from friday.smart_dns import normalize_smart_dns


def get_api_key() -> str:
    """Return the configured Gemini API key (empty string if unset)."""
    _load_cfg()
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key == "your_api_key_here":
        return ""
    return key


def save_api_key(api_key: str) -> None:
    """Persist GEMINI_API_KEY to .env and update the current environment."""
    clean_key = api_key.strip()
    env_path = _active_env_path()
    if not env_path.exists():
        env_path.write_text(
            f"GEMINI_API_KEY={clean_key}\n"
            f"GEMINI_MODEL={DEFAULT_MODEL}\n"
            f"FRIDAY_NET_MODE={DEFAULT_NET_MODE}\n"
            f"FRIDAY_PROXY={DEFAULT_PROXY_URL}\n"
            f"FRIDAY_MAX_STEPS={DEFAULT_MAX_STEPS}\n"
            "FRIDAY_WAKE_WORD=on\n"
            "FRIDAY_MIC_DEVICE=\n",
            encoding="utf-8",
        )
        os.environ["GEMINI_API_KEY"] = clean_key
        return

    _upsert_env("GEMINI_API_KEY", clean_key)
    keys = get_api_keys()
    if clean_key and clean_key not in keys:
        keys.insert(0, clean_key)
    elif clean_key and keys and keys[0] != clean_key:
        keys = [clean_key] + [k for k in keys if k != clean_key]
    _upsert_env("GEMINI_API_KEYS", ",".join(keys))


def get_api_keys() -> list[str]:
    """Return deduplicated list of all Gemini API keys from GEMINI_API_KEY + GEMINI_API_KEYS."""
    _load_cfg()
    out: list[str] = []
    primary = os.getenv("GEMINI_API_KEY", "").strip()
    if primary and primary != "your_api_key_here":
        out.append(primary)
    raw_pool = os.getenv("GEMINI_API_KEYS", "").strip()
    for part in raw_pool.split(","):
        k = part.strip()
        if k and k != "your_api_key_here" and k not in out:
            out.append(k)
    return out


def add_api_key(api_key: str) -> list[str]:
    """Append a new Gemini API key to GEMINI_API_KEYS (and set GEMINI_API_KEY if empty)."""
    clean_key = (api_key or "").strip()
    if not clean_key:
        return get_api_keys()
    keys = get_api_keys()
    if clean_key not in keys:
        keys.append(clean_key)
    if keys:
        if not get_api_key():
            save_api_key(keys[0])
        _upsert_env("GEMINI_API_KEYS", ",".join(keys))
    return keys


def remove_api_key(index_or_suffix: str) -> list[str]:
    """Remove an API key by 0-based index or last-4-char suffix, keeping remaining keys valid."""
    target = str(index_or_suffix or "").strip()
    keys = get_api_keys()
    if not keys or not target:
        return keys

    new_keys = list(keys)
    if target.isdigit() and 0 <= int(target) < len(keys):
        new_keys.pop(int(target))
    else:
        new_keys = [k for k in keys if not k.endswith(target) and k != target]

    _upsert_env("GEMINI_API_KEYS", ",".join(new_keys))
    _upsert_env("GEMINI_API_KEY", new_keys[0] if new_keys else "")
    return new_keys


def get_masked_api_keys() -> list[dict[str, Any]]:
    """Return safe masked previews of all configured Gemini keys (never exposes full keys)."""
    keys = get_api_keys()
    out: list[dict[str, Any]] = []
    for idx, k in enumerate(keys):
        masked = f"{k[:6]}...{k[-4:]}" if len(k) > 12 else f"{k[:3]}...{k[-2:]}"
        out.append({"index": idx, "masked": masked})
    return out


def get_raw_voice_api_key() -> str:
    """Return dedicated GEMINI_VOICE_API_KEY from .env (empty string if unset)."""
    _load_cfg()
    key = os.getenv("GEMINI_VOICE_API_KEY", "").strip()
    if key == "your_api_key_here":
        return ""
    return key


def get_voice_api_key() -> str:
    """Return dedicated GEMINI_VOICE_API_KEY, falling back to main GEMINI_API_KEY."""
    return get_raw_voice_api_key() or get_api_key()


def save_voice_api_key(api_key: str) -> None:
    """Persist GEMINI_VOICE_API_KEY to .env without touching GEMINI_API_KEY."""
    clean_key = api_key.strip()
    _upsert_env("GEMINI_VOICE_API_KEY", clean_key)


def get_model_name() -> str:
    """Return the configured Gemini model name."""
    _load_cfg()
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip()
    if not model:
        return DEFAULT_MODEL
    return model


def save_model_name(model_name: str) -> str:
    """Persist GEMINI_MODEL to .env and update the current environment."""
    clean_model = model_name.strip() or DEFAULT_MODEL
    _upsert_env("GEMINI_MODEL", clean_model)
    return clean_model


def normalize_proxy_url(raw: str) -> str:
    """Normalize proxy strings like '127.0.0.1 1080' or '127.0.0.1:1080' to a URL."""
    clean = (raw or "").strip()
    if not clean or clean.lower() in {"off", "none", "false", "direct", "0"}:
        return ""

    if clean.lower().startswith("socks5h://"):
        return "socks5://" + clean[len("socks5h://") :]

    if "://" in clean:
        return clean

    space_match = re.fullmatch(r"([^\s:]+)\s+(\d+)", clean)
    if space_match:
        host, port = space_match.groups()
        return f"socks5://{host}:{port}"

    return f"socks5://{clean}"


def get_proxy_url() -> str:
    """Return the configured explicit proxy URL (empty string if unset or off)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_PROXY")
    if raw is None:
        return DEFAULT_PROXY_URL
    return normalize_proxy_url(raw)


def save_proxy_url(raw_proxy: str) -> str:
    """Normalize and persist FRIDAY_PROXY to .env, returning the normalized URL (or '')."""
    normalized = normalize_proxy_url(raw_proxy)
    _upsert_env("FRIDAY_PROXY", normalized if normalized else "off")
    return normalized


def get_net_mode() -> str:
    """Return active network routing mode: auto | proxy | direct."""
    _load_cfg()
    raw_mode = os.getenv("FRIDAY_NET_MODE", "").strip().lower()
    if raw_mode in NET_MODES:
        return raw_mode
    raw_px = os.getenv("FRIDAY_PROXY")
    if raw_px is not None:
        if normalize_proxy_url(raw_px):
            return "proxy"
        if raw_px.strip().lower() == "direct":
            return "direct"
    return DEFAULT_NET_MODE


def save_net_mode(mode: str) -> str:
    """Persist FRIDAY_NET_MODE ('auto' | 'proxy' | 'direct') to .env."""
    clean = (mode or "").strip().lower()
    if clean not in NET_MODES:
        clean = DEFAULT_NET_MODE
    _upsert_env("FRIDAY_NET_MODE", clean)
    return clean


def is_proxy_bypass_lan() -> bool:
    """Return True if local/LAN addresses (Ollama, LM Studio, local MCP) must bypass proxy."""
    _load_cfg()
    raw = os.getenv("FRIDAY_PROXY_BYPASS_LAN", "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def save_proxy_bypass_lan(enabled: bool) -> bool:
    """Persist FRIDAY_PROXY_BYPASS_LAN to .env."""
    val = bool(enabled)
    _upsert_env("FRIDAY_PROXY_BYPASS_LAN", "1" if val else "0")
    return val


def get_smart_dns() -> str:
    """Return configured SmartDNS endpoint (DoH URL or IPv4) for AI APIs."""
    _load_cfg()
    raw = os.getenv("FRIDAY_SMART_DNS", "")
    return normalize_smart_dns(raw)


def save_smart_dns(raw_dns: str) -> str:
    """Normalize and persist FRIDAY_SMART_DNS to .env."""
    normalized = normalize_smart_dns(raw_dns)
    _upsert_env("FRIDAY_SMART_DNS", normalized if normalized else "off")
    return normalized


def get_max_steps() -> int:
    """Return configured agent max steps per request (clamped to 5..100)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_MAX_STEPS", str(DEFAULT_MAX_STEPS)).strip()
    try:
        val = int(raw)
    except ValueError:
        val = DEFAULT_MAX_STEPS
    return max(5, min(100, val))


def save_max_steps(steps: int) -> int:
    """Clamp and persist FRIDAY_MAX_STEPS to .env."""
    clamped = max(5, min(100, int(steps)))
    _upsert_env("FRIDAY_MAX_STEPS", str(clamped))
    return clamped


def get_groq_api_key() -> str:
    """Return configured fallback GROQ_API_KEY (empty string if unset)."""
    _load_cfg()
    return os.getenv("GROQ_API_KEY", "").strip()


def save_groq_api_key(api_key: str) -> str:
    """Persist GROQ_API_KEY to .env."""
    clean = (api_key or "").strip()
    _upsert_env("GROQ_API_KEY", clean)
    return clean


def get_deepgram_api_key() -> str:
    """Return configured DEEPGRAM_API_KEY for Deepgram Nova-2 STT (empty string if unset)."""
    _load_cfg()
    return os.getenv("DEEPGRAM_API_KEY", "").strip()


def save_deepgram_api_key(api_key: str) -> str:
    """Persist DEEPGRAM_API_KEY to .env."""
    clean = (api_key or "").strip()
    _upsert_env("DEEPGRAM_API_KEY", clean)
    return clean


def get_llm_provider() -> str:
    """Return active LLM routing mode: 'hybrid', 'groq', 'gemini', or 'openai_compat'."""
    _load_cfg()
    val = os.getenv("FRIDAY_LLM_PROVIDER", "").strip().lower()
    if val in {"hybrid", "groq", "gemini", "openai_compat"}:
        return val
    return "hybrid" if get_groq_api_key() else "gemini"


def save_llm_provider(provider: str) -> str:
    """Persist FRIDAY_LLM_PROVIDER ('hybrid' | 'groq' | 'gemini' | 'openai_compat') to .env."""
    clean = (provider or "").strip().lower()
    if clean not in {"hybrid", "groq", "gemini", "openai_compat"}:
        clean = "gemini"
    _upsert_env("FRIDAY_LLM_PROVIDER", clean)
    return clean


HYBRID_PRIMARY_PROVIDERS = ("gemini", "openai_compat", "groq")
HYBRID_SECONDARY_PROVIDERS = ("none", "groq", "openai_compat", "gemini")
HYBRID_SECONDARY_ROLES = ("fast_and_fallback", "fallback_only")


def get_hybrid_primary() -> str:
    """Return primary LLM provider in hybrid mode ('gemini' | 'openai_compat' | 'groq')."""
    _load_cfg()
    val = os.getenv("FRIDAY_HYBRID_PRIMARY", "").strip().lower()
    if val in HYBRID_PRIMARY_PROVIDERS:
        return val
    return "gemini"


def save_hybrid_primary(provider: str) -> str:
    """Persist FRIDAY_HYBRID_PRIMARY to .env."""
    clean = (provider or "").strip().lower()
    if clean not in HYBRID_PRIMARY_PROVIDERS:
        clean = "gemini"
    _upsert_env("FRIDAY_HYBRID_PRIMARY", clean)
    return clean


def get_hybrid_secondary() -> str:
    """Return secondary/fallback LLM provider in hybrid mode ('none' | 'groq' | 'openai_compat' | 'gemini')."""
    _load_cfg()
    val = os.getenv("FRIDAY_HYBRID_SECONDARY", "").strip().lower()
    if val in HYBRID_SECONDARY_PROVIDERS:
        return val
    if get_groq_api_key():
        return "groq"
    if is_cloud_openai_compat_configured():
        return "openai_compat"
    return "groq"


def save_hybrid_secondary(provider: str) -> str:
    """Persist FRIDAY_HYBRID_SECONDARY to .env."""
    clean = (provider or "").strip().lower()
    if clean not in HYBRID_SECONDARY_PROVIDERS:
        clean = "none"
    _upsert_env("FRIDAY_HYBRID_SECONDARY", clean)
    return clean


def get_hybrid_secondary_role() -> str:
    """Return secondary provider role in hybrid mode ('fast_and_fallback' | 'fallback_only')."""
    _load_cfg()
    val = os.getenv("FRIDAY_HYBRID_ROLE", "").strip().lower()
    if val in HYBRID_SECONDARY_ROLES:
        return val
    return "fast_and_fallback" if get_hybrid_secondary() == "groq" else "fallback_only"


def save_hybrid_secondary_role(role: str) -> str:
    """Persist FRIDAY_HYBRID_ROLE ('fast_and_fallback' | 'fallback_only') to .env."""
    clean = (role or "").strip().lower()
    if clean not in HYBRID_SECONDARY_ROLES:
        clean = "fallback_only"
    _upsert_env("FRIDAY_HYBRID_ROLE", clean)
    return clean


OPENAI_COMPAT_PRESETS: dict[str, dict[str, Any]] = {
    "zai": {
        "label": "Z.ai (GLM-4.5-Flash · РФ бесплатно без карты)",
        "base_url": "https://api.z.ai/api/paas/v4",
        "model": "glm-4.5-flash",
        "local": False,
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemini-2.5-flash",
        "local": False,
    },
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "local": False,
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "local": False,
    },
    "ollama": {
        "label": "Ollama (локально)",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:14b",
        "local": True,
    },
    "lmstudio": {
        "label": "LM Studio (локально)",
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "local-model",
        "local": True,
    },
    "custom": {
        "label": "Свой OpenAI-совместимый URL",
        "base_url": "",
        "model": "",
        "local": False,
    },
}


def is_local_url(url: str) -> bool:
    """Return True if URL points to loopback/localhost or private LAN (must bypass remote proxy)."""
    raw = (url or "").strip().lower()
    if not raw:
        return False
    from urllib.parse import urlparse

    candidate = raw if "://" in raw else f"http://{raw}"
    host = (urlparse(candidate).hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"} or host.endswith((".local", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified)
    except ValueError:
        return False


def get_openai_compat_preset() -> str:
    """Return active OpenAI-compatible provider preset ID."""
    _load_cfg()
    val = os.getenv("FRIDAY_OPENAI_COMPAT_PRESET", "zai").strip().lower()
    return val if val in OPENAI_COMPAT_PRESETS else "zai"


def save_openai_compat_preset(preset: str) -> str:
    """Persist FRIDAY_OPENAI_COMPAT_PRESET to .env."""
    clean = (preset or "").strip().lower()
    if clean not in OPENAI_COMPAT_PRESETS:
        clean = "custom"
    _upsert_env("FRIDAY_OPENAI_COMPAT_PRESET", clean)
    return clean


def get_openai_compat_base_url() -> str:
    """Return OpenAI-compatible /v1 base URL (falls back to preset default if unset)."""
    _load_cfg()
    val = os.getenv("FRIDAY_OPENAI_COMPAT_BASE_URL", "").strip().rstrip("/")
    if val:
        return val
    preset = get_openai_compat_preset()
    return str(OPENAI_COMPAT_PRESETS.get(preset, {}).get("base_url") or "")


def save_openai_compat_base_url(base_url: str) -> str:
    """Persist FRIDAY_OPENAI_COMPAT_BASE_URL to .env."""
    clean = (base_url or "").strip().rstrip("/")
    _upsert_env("FRIDAY_OPENAI_COMPAT_BASE_URL", clean)
    return clean


def get_openai_compat_api_key() -> str:
    """Return FRIDAY_OPENAI_COMPAT_API_KEY from .env."""
    _load_cfg()
    return os.getenv("FRIDAY_OPENAI_COMPAT_API_KEY", "").strip()


def save_openai_compat_api_key(api_key: str) -> str:
    """Persist FRIDAY_OPENAI_COMPAT_API_KEY to .env."""
    clean = (api_key or "").strip()
    _upsert_env("FRIDAY_OPENAI_COMPAT_API_KEY", clean)
    return clean


def get_openai_compat_model() -> str:
    """Return OpenAI-compatible chat model ID (falls back to preset default)."""
    _load_cfg()
    val = os.getenv("FRIDAY_OPENAI_COMPAT_MODEL", "").strip()
    if val:
        return val
    preset = get_openai_compat_preset()
    return str(OPENAI_COMPAT_PRESETS.get(preset, {}).get("model") or "glm-4.5-flash")


def save_openai_compat_model(model: str) -> str:
    """Persist FRIDAY_OPENAI_COMPAT_MODEL to .env."""
    clean = (model or "").strip()
    _upsert_env("FRIDAY_OPENAI_COMPAT_MODEL", clean)
    return clean


def get_ollama_num_ctx() -> int:
    """Return configured Ollama num_ctx (0 = auto; otherwise clamped 4096..65536)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_OLLAMA_NUM_CTX", "0").strip()
    if not raw or raw == "0":
        return 0
    return _clamp_int(raw, 4096, 65536, 0)


def save_ollama_num_ctx(num_ctx: int) -> int:
    """Persist FRIDAY_OLLAMA_NUM_CTX to .env (0 = auto, or clamped 4096..65536)."""
    try:
        val = int(num_ctx)
    except (TypeError, ValueError):
        val = 0
    clean = 0 if val <= 0 else max(4096, min(65536, val))
    _upsert_env("FRIDAY_OLLAMA_NUM_CTX", str(clean))
    return clean


def is_openai_compat_configured() -> bool:
    """Return True if an OpenAI-compatible provider has a base URL and key (or is local)."""
    base_url = get_openai_compat_base_url()
    if not base_url:
        return False
    return bool(get_openai_compat_api_key()) or is_local_url(base_url)


def is_cloud_openai_compat_configured() -> bool:
    """Return True if a cloud (non-localhost/LAN) OpenAI-compatible provider has base URL and API key."""
    base_url = get_openai_compat_base_url()
    if not base_url or is_local_url(base_url):
        return False
    return bool(get_openai_compat_api_key())


GROQ_FALLBACK_MODELS = [
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
]


def get_groq_model() -> str:
    """Return configured Groq chat/tool-calling model name."""
    _load_cfg()
    model = os.getenv("FRIDAY_GROQ_MODEL", GROQ_FALLBACK_MODELS[0]).strip()
    return model or GROQ_FALLBACK_MODELS[0]


def save_groq_model(model: str) -> str:
    """Persist FRIDAY_GROQ_MODEL to .env."""
    clean = (model or GROQ_FALLBACK_MODELS[0]).strip() or GROQ_FALLBACK_MODELS[0]
    _upsert_env("FRIDAY_GROQ_MODEL", clean)
    return clean


DEFAULT_MAX_SUBAGENTS: int = 1


def get_max_subagents() -> int:
    """Return max parallel background subagents allowed (1..6, default 1 for Free Tier safety)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_MAX_SUBAGENTS", "").strip()
    if not raw:
        return DEFAULT_MAX_SUBAGENTS
    return _clamp_int(raw, 1, 6, DEFAULT_MAX_SUBAGENTS)


def save_max_subagents(limit: int) -> int:
    """Validate (1..6) and persist FRIDAY_MAX_SUBAGENTS to .env."""
    clamped = _clamp_int(limit, 1, 6, DEFAULT_MAX_SUBAGENTS)
    _upsert_env("FRIDAY_MAX_SUBAGENTS", str(clamped))
    return clamped


def is_auto_skill_learning_enabled() -> bool:
    """Return True if automatic SKILL.md extraction after complex multi-step turns is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_AUTO_SKILL_LEARNING", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_auto_skill_learning_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_AUTO_SKILL_LEARNING=true|false to .env."""
    _upsert_env("FRIDAY_AUTO_SKILL_LEARNING", "true" if enabled else "false")
    return bool(enabled)


ENGINEER_BACKENDS: tuple[str, ...] = ("auto", "claude_code", "codex", "gemini_cli", "builtin", "off")


def get_engineer_backend() -> str:
    """Return configured background engineer engine ('auto', 'claude_code', 'codex', 'gemini_cli', 'builtin', 'off')."""
    _load_cfg()
    val = os.getenv("FRIDAY_ENGINEER_BACKEND", "auto").strip().lower()
    return val if val in ENGINEER_BACKENDS else "auto"


def save_engineer_backend(backend: str) -> str:
    """Validate and persist FRIDAY_ENGINEER_BACKEND to .env."""
    clean = (backend or "auto").strip().lower()
    if clean not in ENGINEER_BACKENDS:
        clean = "auto"
    _upsert_env("FRIDAY_ENGINEER_BACKEND", clean)
    return clean


def get_engineer_workdir() -> str:
    """Return custom sandbox working directory for Background Engineer (empty -> <projects_dir>/friday_lab)."""
    _load_cfg()
    return os.getenv("FRIDAY_ENGINEER_WORKDIR", "").strip()


def save_engineer_workdir(workdir: str) -> str:
    """Persist FRIDAY_ENGINEER_WORKDIR to .env."""
    clean = (workdir or "").strip().strip("\"'")
    _upsert_env("FRIDAY_ENGINEER_WORKDIR", clean)
    return clean


def get_engineer_timeout_sec() -> int:
    """Return max execution timeout (30..1800 sec, default 300) for background engineer tasks."""
    _load_cfg()
    raw = os.getenv("FRIDAY_ENGINEER_TIMEOUT_SEC", "300").strip()
    return _clamp_int(raw, 30, 1800, 300)


def save_engineer_timeout_sec(seconds: int) -> int:
    """Clamp (30..1800) and persist FRIDAY_ENGINEER_TIMEOUT_SEC to .env."""
    clamped = _clamp_int(seconds, 30, 1800, 300)
    _upsert_env("FRIDAY_ENGINEER_TIMEOUT_SEC", str(clamped))
    return clamped


def is_engineer_confirm_required() -> bool:
    """Return True if Friday should ask user confirmation before starting Background Engineer."""
    _load_cfg()
    val = os.getenv("FRIDAY_ENGINEER_CONFIRM", "true").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_engineer_confirm_required(enabled: bool) -> bool:
    """Persist FRIDAY_ENGINEER_CONFIRM=true|false to .env."""
    _upsert_env("FRIDAY_ENGINEER_CONFIRM", "true" if enabled else "false")
    return bool(enabled)


ENGINEER_EFFORTS: tuple[str, ...] = ("default", "low", "medium", "high")
ENGINEER_NET_MODES: tuple[str, ...] = ("direct", "friday_proxy", "custom")


def get_engineer_model() -> str:
    """Return optional model override for Background Engineer (empty -> CLI default)."""
    _load_cfg()
    return os.getenv("FRIDAY_ENGINEER_MODEL", "").strip()


def save_engineer_model(model: str) -> str:
    """Persist FRIDAY_ENGINEER_MODEL to .env."""
    clean = (model or "").strip()
    _upsert_env("FRIDAY_ENGINEER_MODEL", clean)
    return clean


def get_engineer_effort() -> str:
    """Return reasoning effort override ('default', 'low', 'medium', 'high')."""
    _load_cfg()
    val = os.getenv("FRIDAY_ENGINEER_EFFORT", "default").strip().lower()
    return val if val in ENGINEER_EFFORTS else "default"


def save_engineer_effort(effort: str) -> str:
    """Validate and persist FRIDAY_ENGINEER_EFFORT to .env."""
    clean = (effort or "default").strip().lower()
    if clean not in ENGINEER_EFFORTS:
        clean = "default"
    _upsert_env("FRIDAY_ENGINEER_EFFORT", clean)
    return clean


def get_engineer_net_mode() -> str:
    """Return Background Engineer network mode ('direct', 'friday_proxy', 'custom')."""
    _load_cfg()
    val = os.getenv("FRIDAY_ENGINEER_NET_MODE", "direct").strip().lower()
    return val if val in ENGINEER_NET_MODES else "direct"


def save_engineer_net_mode(mode: str) -> str:
    """Validate and persist FRIDAY_ENGINEER_NET_MODE to .env."""
    clean = (mode or "direct").strip().lower()
    if clean not in ENGINEER_NET_MODES:
        clean = "direct"
    _upsert_env("FRIDAY_ENGINEER_NET_MODE", clean)
    return clean


def get_engineer_proxy() -> str:
    """Return custom proxy URL for Background Engineer when net_mode='custom'."""
    _load_cfg()
    return os.getenv("FRIDAY_ENGINEER_PROXY", "").strip()


def save_engineer_proxy(proxy_url: str) -> str:
    """Persist FRIDAY_ENGINEER_PROXY to .env."""
    clean = (proxy_url or "").strip()
    _upsert_env("FRIDAY_ENGINEER_PROXY", clean)
    return clean
