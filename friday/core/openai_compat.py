"""OpenAI-compatible multi-provider LLM client (OpenRouter, DeepSeek, OpenAI, Ollama /api/chat, LM Studio)."""

from __future__ import annotations

import base64
import inspect
import json
import re
import threading
import time
from typing import Any, get_type_hints
from urllib.parse import urlparse

import httpx2

from friday.config import (
    get_ollama_num_ctx,
    get_openai_compat_api_key,
    get_openai_compat_base_url,
    get_openai_compat_model,
    is_local_url,
    is_openai_compat_configured,
)
from friday.core.agent_prompts import build_compact_tool_prompt
from friday.core.groq_client import build_openai_tools_schema, has_repetition_loop
from friday.core.text_utils import _TurnTruthTracker
from friday.core.tools_facade import get_active_facade_tools
from friday.network import get_httpx_client_kwargs

_CLIENT_LOCK = threading.Lock()
_CLIENTS: dict[tuple[bool, str], httpx2.Client] = {}
_NO_EXTRA_KEYS_CACHE: set[tuple[str, str]] = set()
_OLLAMA_INFO_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>\s*", re.I)
_THINK_UNCLOSED_RE = re.compile(r"<think>[\s\S]*$", re.I)
_QWEN3_MODEL_RE = re.compile(r"(?:^|[/:_-])qwen3(?:[:.\d_-]|$)", re.I)
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.I)


def _strip_thinking_tags(text: str) -> str:
    """Remove <think>...</think> reasoning blocks emitted by local reasoning models."""
    cleaned = _THINK_BLOCK_RE.sub("", text or "")
    cleaned = _THINK_UNCLOSED_RE.sub("", cleaned)
    return cleaned.strip()


def _is_ollama_url(base_url: str) -> bool:
    low = (base_url or "").strip().lower()
    return ":11434" in low or "ollama" in low


def _ollama_root_url(base_url: str) -> str:
    u = (base_url or "").strip().rstrip("/")
    for suffix in ("/v1/chat/completions", "/api/chat", "/api/tags", "/api/show", "/v1"):
        if u.lower().endswith(suffix):
            u = u[: -len(suffix)].rstrip("/")
    return u


def _normalize_compat_endpoint(base_url: str) -> str:
    u = (base_url or "").strip().rstrip("/")
    if u.lower().endswith("/chat/completions"):
        return u
    parsed = urlparse(u)
    if is_local_url(u) and not _is_ollama_url(u) and not (parsed.path or "").strip("/"):
        return f"{u}/v1/chat/completions"
    return f"{u}/chat/completions"


def _normalize_models_url(base_url: str) -> str:
    u = (base_url or "").strip().rstrip("/")
    if u.lower().endswith("/chat/completions"):
        return u[: -len("/chat/completions")] + "/models"
    if _is_ollama_url(u):
        return f"{_ollama_root_url(u)}/v1/models"
    parsed = urlparse(u)
    if is_local_url(u) and not (parsed.path or "").strip("/"):
        return f"{u}/v1/models"
    return f"{u}/models"


def _prepare_no_think_request(
    payload: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    base_url: str,
    model: str,
) -> tuple[dict[str, Any], list[str]]:
    """Disable thinking/CoT for local and Qwen3 models without mutating caller messages."""
    is_local = is_local_url(base_url)
    is_qwen3 = bool(_QWEN3_MODEL_RE.search(model or ""))
    msgs: list[Any] = [dict(m) if isinstance(m, dict) else m for m in messages]

    if is_qwen3:
        sys_idx = next((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "system"), None)
        if sys_idx is not None and isinstance(msgs[sys_idx].get("content"), str):
            if "/no_think" not in msgs[sys_idx]["content"]:
                msgs[sys_idx]["content"] = (msgs[sys_idx]["content"].rstrip() + "\n/no_think").lstrip()
        else:
            msgs.insert(0, {"role": "system", "content": "/no_think"})

    out = dict(payload)
    out["messages"] = msgs
    extra_keys: list[str] = []
    url_low = (base_url or "").lower()
    mdl_low = (model or "").lower()
    is_zai_glm = (
        "api.z.ai" in url_low
        or "bigmodel.cn" in url_low
        or bool(re.search(r"\bglm-(?:4\.[5-9]|5)", mdl_low))
    )
    if is_zai_glm and (base_url, model) not in _NO_EXTRA_KEYS_CACHE:
        out["thinking"] = {"type": "disabled"}
        extra_keys.append("thinking")
    if is_local and (base_url, model) not in _NO_EXTRA_KEYS_CACHE:
        out["reasoning_effort"] = "none"
        extra_keys.append("reasoning_effort")
        out["think"] = False
        extra_keys.append("think")
        if not _is_ollama_url(base_url):
            out["chat_template_kwargs"] = {"enable_thinking": False}
            extra_keys.append("chat_template_kwargs")
    return out, extra_keys


def _get_client(base_url: str, timeout: float = 45.0) -> httpx2.Client:
    """Return persistent httpx2 client; bypass proxy automatically for localhost/Ollama/LM Studio."""
    local = is_local_url(base_url)
    kwargs = {"trust_env": False} if local else get_httpx_client_kwargs()
    sig = repr(sorted((k, repr(v)) for k, v in kwargs.items()))
    cache_key = (local, sig)
    with _CLIENT_LOCK:
        cur = _CLIENTS.get(cache_key)
        if cur is None or cur.is_closed:
            cur = httpx2.Client(timeout=timeout, **kwargs)
            _CLIENTS[cache_key] = cur
        return cur


def reset_openai_compat_http_client() -> None:
    """Close and clear cached OpenAI-compatible HTTP clients & model metadata on reload."""
    with _CLIENT_LOCK:
        for cl in list(_CLIENTS.values()):
            try:
                if not cl.is_closed:
                    cl.close()
            except Exception:
                pass
        _CLIENTS.clear()
        _NO_EXTRA_KEYS_CACHE.clear()
        _OLLAMA_INFO_CACHE.clear()


def _build_headers(base_url: str, api_key: str) -> dict[str, str]:
    tok = (api_key or "").strip() or "local-key"
    headers = {
        "Authorization": f"Bearer {tok}",
        "Content-Type": "application/json",
    }
    if "openrouter.ai" in (base_url or "").lower():
        headers["HTTP-Referer"] = "http://127.0.0.1:18766"
        headers["X-Title"] = "Friday AI Assistant"
    return headers


def probe_ollama_model_info(base_url: str, model: str) -> dict[str, Any]:
    """Query Ollama /api/show (cached) for parameter_size, context_length, and capabilities."""
    mdl = (model or "").strip()
    if not mdl or not _is_ollama_url(base_url):
        return {}
    root = _ollama_root_url(base_url)
    cache_key = (root, mdl)
    if cache_key in _OLLAMA_INFO_CACHE:
        return dict(_OLLAMA_INFO_CACHE[cache_key])
    try:
        client = _get_client(base_url, timeout=4.0)
        resp = client.post(f"{root}/api/show", json={"name": mdl}, timeout=3.0)
        if resp.status_code != 200:
            return {}
        body = resp.json()
        if not isinstance(body, dict):
            return {}
        details = body.get("details") if isinstance(body.get("details"), dict) else {}
        model_info = body.get("model_info") if isinstance(body.get("model_info"), dict) else {}
        ctx_len = 0
        for k, v in model_info.items():
            if str(k).endswith("context_length"):
                try:
                    ctx_len = max(ctx_len, int(v))
                except (TypeError, ValueError):
                    pass
        caps_raw = body.get("capabilities")
        caps = [str(c).strip().lower() for c in caps_raw] if isinstance(caps_raw, list) else []
        info = {
            "parameter_size": str(details.get("parameter_size") or ""),
            "quantization_level": str(details.get("quantization_level") or ""),
            "context_length": ctx_len,
            "capabilities": caps,
            "supports_tools": ("tools" in caps) if caps else None,
            "supports_vision": ("vision" in caps) if caps else None,
        }
        _OLLAMA_INFO_CACHE[cache_key] = info
        return dict(info)
    except Exception:
        return {}


def _resolve_ollama_num_ctx(base_url: str, model: str, *, for_tools: bool) -> int:
    configured = get_ollama_num_ctx()
    if configured > 0:
        return configured
    root = _ollama_root_url(base_url)
    cached = _OLLAMA_INFO_CACHE.get((root, (model or "").strip())) or {}
    model_max = int(cached.get("context_length") or 32768)
    target = 16384 if for_tools else 8192
    return max(4096, min(model_max, target))


def _convert_messages_for_ollama_native(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI-format messages (image_url data URIs + JSON tool_call args) into Ollama /api/chat format."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        item = dict(msg)
        content = item.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            images: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    texts.append(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    img_obj = part.get("image_url") or {}
                    url = str(img_obj.get("url") or "") if isinstance(img_obj, dict) else ""
                    if ";base64," in url:
                        images.append(url.split(";base64,", 1)[1])
            item["content"] = "\n".join(t for t in texts if t).strip()
            if images:
                item["images"] = images
        elif content is None:
            item["content"] = ""

        tcs = item.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            norm_tcs: list[dict[str, Any]] = []
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                fn = dict(tc.get("function") or {})
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed = json.loads(raw_args) if raw_args.strip() else {}
                        fn["arguments"] = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        fn["arguments"] = {}
                norm_tcs.append({"type": "function", "function": fn})
            item["tool_calls"] = norm_tcs
        out.append(item)
    return out


def _normalize_tool_calls_list(raw_calls: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_calls, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        args_val = fn.get("arguments")
        if isinstance(args_val, dict):
            args_str = json.dumps(args_val, ensure_ascii=False)
        else:
            args_str = str(args_val or "{}")
        out.append(
            {
                "id": str(tc.get("id") or f"call_{idx}"),
                "type": "function",
                "function": {
                    "name": str(fn.get("name") or ""),
                    "arguments": args_str,
                },
            }
        )
    return out


def _extract_text_tool_calls(content: str) -> list[dict[str, Any]]:
    """Fallback parser for <tool_call>{...}</tool_call> blocks emitted as text by local models."""
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(_TOOL_CALL_TAG_RE.finditer(content or "")):
        try:
            obj = json.loads(m.group(1))
        except Exception:
            continue
        if not isinstance(obj, dict) or not obj.get("name"):
            continue
        args = obj.get("arguments") if "arguments" in obj else obj.get("parameters", {})
        if isinstance(args, dict):
            args_str = json.dumps(args, ensure_ascii=False)
        else:
            args_str = str(args or "{}")
        out.append(
            {
                "id": f"text_call_{idx}",
                "type": "function",
                "function": {
                    "name": str(obj["name"]).strip(),
                    "arguments": args_str,
                },
            }
        )
    return out


def _classify_http_error(status_code: int, err_text: str) -> str:
    low = (err_text or "").lower()
    if status_code in (401, 403):
        return "auth"
    if status_code == 404 or ("model" in low and "not found" in low):
        return "model_not_found"
    if status_code == 429:
        return "quota"
    if any(w in low for w in ("vision", "image", "multimodal", "does not support image")):
        return "vision_unsupported"
    return "http_error"


def openai_compat_chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    temperature: float = 0.25,
    max_tokens: int = 1200,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Call OpenAI-compatible /chat/completions or native Ollama /api/chat and return normalized reply."""
    url_base = (base_url or get_openai_compat_base_url()).strip().rstrip("/")
    mdl = (model or get_openai_compat_model()).strip()
    key = (api_key or get_openai_compat_api_key()).strip()
    if not url_base:
        return {"ok": False, "error_kind": "not_configured", "error": "Не указан Base URL провайдера."}
    if not key and not is_local_url(url_base):
        return {"ok": False, "error_kind": "not_configured", "error": "Не указан API-ключ провайдера."}
    if not mdl:
        return {"ok": False, "error_kind": "not_configured", "error": "Не указано имя модели."}

    local = is_local_url(url_base)
    eff_timeout = max(float(timeout), 90.0) if local and float(timeout) == 45.0 else float(timeout)
    use_ollama_native = _is_ollama_url(url_base)

    if use_ollama_native:
        endpoint = f"{_ollama_root_url(url_base)}/api/chat"
        ollama_msgs = _convert_messages_for_ollama_native(messages)
        target_ctx = _resolve_ollama_num_ctx(url_base, mdl, for_tools=bool(tools))
        payload: dict[str, Any] = {
            "model": mdl,
            "messages": ollama_msgs,
            "stream": False,
            "options": {
                "num_ctx": int(target_ctx),
                "temperature": float(temperature),
                "num_predict": int(max_tokens),
            },
        }
        if tools:
            payload["tools"] = tools
        req_payload, extra_keys = _prepare_no_think_request(
            payload,
            ollama_msgs,
            base_url=url_base,
            model=mdl,
        )
    else:
        endpoint = _normalize_compat_endpoint(url_base)
        payload = {
            "model": mdl,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        req_payload, extra_keys = _prepare_no_think_request(
            payload,
            messages,
            base_url=url_base,
            model=mdl,
        )

    headers = _build_headers(url_base, key)

    try:
        client = _get_client(url_base, timeout=eff_timeout)
        resp = client.post(
            endpoint,
            headers=headers,
            json=req_payload,
            timeout=eff_timeout,
        )
        if resp.status_code in (400, 422) and extra_keys:
            _NO_EXTRA_KEYS_CACHE.add((url_base, mdl))
            fallback_payload = dict(req_payload)
            for ek in extra_keys:
                fallback_payload.pop(ek, None)
            resp = client.post(
                endpoint,
                headers=headers,
                json=fallback_payload,
                timeout=eff_timeout,
            )
    except httpx2.TimeoutException as exc:
        return {"ok": False, "error_kind": "timeout", "error": f"{type(exc).__name__}: {exc}", "model": mdl}
    except httpx2.ConnectError as exc:
        return {"ok": False, "error_kind": "connect_error", "error": f"{type(exc).__name__}: {exc}", "model": mdl}
    except Exception as exc:
        return {"ok": False, "error_kind": "network_error", "error": f"{type(exc).__name__}: {exc}", "model": mdl}

    if resp.status_code != 200:
        err_preview = (resp.text or "").strip()[:240]
        return {
            "ok": False,
            "status_code": resp.status_code,
            "error_kind": _classify_http_error(resp.status_code, err_preview),
            "error": err_preview or f"HTTP {resp.status_code}",
            "model": mdl,
        }

    try:
        body = resp.json()
    except Exception as exc:
        return {"ok": False, "error_kind": "bad_json", "error": f"Некорректный JSON ответа: {exc}", "model": mdl}

    # Support both native Ollama /api/chat {"message": {...}} and OpenAI {"choices": [{"message": ...}]}
    if isinstance(body, dict) and isinstance(body.get("message"), dict) and "choices" not in body:
        msg = body["message"]
    else:
        choices = body.get("choices") or [] if isinstance(body, dict) else []
        msg = (choices[0] or {}).get("message") if choices else {}
        if not isinstance(msg, dict):
            msg = {}

    raw_content = msg.get("content")
    if isinstance(raw_content, list):
        raw_content = " ".join(str(part.get("text") or "") for part in raw_content if isinstance(part, dict)).strip()
    raw_text = str(raw_content or "")
    cleaned_content = _strip_thinking_tags(raw_text)
    tool_calls = _normalize_tool_calls_list(msg.get("tool_calls"))
    if not tool_calls and tools and "<tool_call>" in raw_text.lower():
        tool_calls = _extract_text_tool_calls(raw_text)
        cleaned_content = _TOOL_CALL_TAG_RE.sub("", cleaned_content).strip()

    return {
        "ok": True,
        "content": cleaned_content,
        "had_thinking_only": bool(raw_text.strip() and not cleaned_content and not tool_calls),
        "tool_calls": tool_calls,
        "model": str(body.get("model") or mdl) if isinstance(body, dict) else mdl,
    }


def openai_compat_test_connection(
    base_url: str = "",
    api_key: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Probe /models (and run lightweight chat probe when cloud model is specified) to verify key + model."""
    url_base = (base_url or get_openai_compat_base_url()).strip().rstrip("/")
    key = (api_key or get_openai_compat_api_key()).strip()
    explicit_model = (model or "").strip()
    mdl = (explicit_model or get_openai_compat_model()).strip()
    if not url_base:
        return {"ok": False, "key_valid": False, "model_verified": False, "error": "Укажи Base URL."}
    if not key and not is_local_url(url_base):
        return {"ok": False, "key_valid": False, "model_verified": False, "error": "Укажи API-ключ."}

    local = is_local_url(url_base)
    models_url = _normalize_models_url(url_base)
    t0 = time.perf_counter()
    try:
        client = _get_client(url_base, timeout=10.0)
        resp = client.get(models_url, headers=_build_headers(url_base, key), timeout=10.0)
        lat_ms = round((time.perf_counter() - t0) * 1000, 1)
        model_ids: list[str] = []
        models_ok = resp.status_code == 200
        if models_ok:
            data = resp.json()
            raw_items = data.get("data") if isinstance(data, dict) else []
            if not raw_items and isinstance(data, dict) and isinstance(data.get("models"), list):
                raw_items = data["models"]
            for it in (raw_items or [])[:40]:
                if isinstance(it, dict):
                    mid = str(it.get("id") or it.get("name") or "").strip()
                    if mid:
                        model_ids.append(mid)
                elif isinstance(it, str) and it.strip():
                    model_ids.append(it.strip())
        elif resp.status_code in {401, 403}:
            return {
                "ok": False,
                "status_code": resp.status_code,
                "latency_ms": lat_ms,
                "local": local,
                "key_valid": False,
                "model_verified": False,
                "error": f"Ключ отклонён провайдером (HTTP {resp.status_code}): {(resp.text or '')[:160]}",
            }
        elif not (resp.status_code in {404, 405} and not local and explicit_model and hasattr(client, "post")):
            return {
                "ok": False,
                "status_code": resp.status_code,
                "latency_ms": lat_ms,
                "local": local,
                "key_valid": False,
                "model_verified": False,
                "error": (resp.text or f"HTTP {resp.status_code}")[:200],
            }

        model_verified = False
        if not local and explicit_model and hasattr(client, "post"):
            chat_url = _normalize_compat_endpoint(url_base)
            probe_msgs = [{"role": "user", "content": "ping"}]
            probe_payload: dict[str, Any] = {
                "model": explicit_model,
                "messages": probe_msgs,
                "max_tokens": 1,
                "temperature": 0.0,
            }
            probe_payload, _ = _prepare_no_think_request(
                probe_payload,
                probe_msgs,
                base_url=url_base,
                model=explicit_model,
            )
            p_resp = client.post(
                chat_url,
                headers=_build_headers(url_base, key),
                json=probe_payload,
                timeout=12.0,
            )
            lat_ms = round((time.perf_counter() - t0) * 1000, 1)
            if p_resp.status_code != 200:
                if p_resp.status_code == 429:
                    return {
                        "ok": False,
                        "status_code": 429,
                        "latency_ms": lat_ms,
                        "local": local,
                        "model": explicit_model,
                        "key_valid": True,
                        "model_verified": False,
                        "rate_limited": True,
                        "error": (
                            f"Ключ и модель {explicit_model} работают, но у провайдера временный "
                            "лимит запросов (HTTP 429) — подожди 30–60 сек."
                        ),
                    }
                is_auth = p_resp.status_code in {401, 403}
                err_txt = (p_resp.text or f"HTTP {p_resp.status_code}")[:180]
                prefix = "Ключ отклонён" if is_auth else f"Модель {explicit_model} недоступна"
                return {
                    "ok": False,
                    "status_code": p_resp.status_code,
                    "latency_ms": lat_ms,
                    "local": local,
                    "model": explicit_model,
                    "key_valid": not is_auth and models_ok,
                    "model_verified": False,
                    "error": f"{prefix} (HTTP {p_resp.status_code}): {err_txt}",
                }
            model_verified = True

        out: dict[str, Any] = {
            "ok": True,
            "latency_ms": lat_ms,
            "local": local,
            "model": mdl,
            "models": model_ids[:30],
            "models_count": len(model_ids),
            "key_valid": True,
            "model_verified": model_verified or local,
        }
        if _is_ollama_url(url_base) and mdl:
            info = probe_ollama_model_info(url_base, mdl)
            if info:
                out["ollama_info"] = info
        return out
    except Exception as exc:
        return {"ok": False, "local": local, "key_valid": False, "model_verified": False, "error": f"{type(exc).__name__}: {exc}"}


def _build_user_content(user_text: str, images: list[tuple[bytes, str]] | None = None) -> Any:
    if not images:
        return user_text
    parts: list[dict[str, Any]] = [{"type": "text", "text": user_text or "Что на изображении?"}]
    for raw_b, mime in images[:4]:
        if raw_b and str(mime).startswith("image/"):
            b64 = base64.b64encode(bytes(raw_b)).decode("ascii")
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return parts


def _coerce_tool_args(fn: Any, raw_args: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Parse tool arguments JSON and strictly coerce bool/int/float types per function signature."""
    if isinstance(raw_args, dict):
        parsed = dict(raw_args)
    elif isinstance(raw_args, str):
        s = raw_args.strip()
        if not s:
            parsed = {}
        else:
            try:
                obj = json.loads(s)
            except Exception as exc:
                return None, f"Invalid JSON arguments: {exc}. Retry with valid JSON object."
            if not isinstance(obj, dict):
                return None, "Tool arguments must be a JSON object."
            parsed = obj
    else:
        parsed = {}

    try:
        sig = inspect.signature(fn)
    except Exception:
        return parsed, None

    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}

    accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    coerced: dict[str, Any] = {}
    for k, v in parsed.items():
        if k not in sig.parameters:
            if accepts_kwargs:
                coerced[k] = v
            continue
        ann = hints.get(k, sig.parameters[k].annotation)
        if ann in (bool, "bool"):
            if isinstance(v, bool):
                coerced[k] = v
            elif isinstance(v, str):
                low = v.strip().lower()
                if low in {"false", "0", "no", "off", ""}:
                    coerced[k] = False
                elif low in {"true", "1", "yes", "on"}:
                    coerced[k] = True
                else:
                    coerced[k] = False
            elif isinstance(v, (int, float)):
                coerced[k] = bool(v)
            else:
                coerced[k] = False
        elif ann in (int, "int") and not isinstance(v, bool):
            try:
                coerced[k] = int(float(v)) if isinstance(v, str) else int(v)
            except (TypeError, ValueError):
                coerced[k] = v
        elif ann in (float, "float") and not isinstance(v, bool):
            try:
                coerced[k] = float(v)
            except (TypeError, ValueError):
                coerced[k] = v
        else:
            coerced[k] = v

    return coerced, None


def _truncate_tool_result_json(tool_res: dict[str, Any], max_chars: int = 3600) -> str:
    """Serialize tool_res to JSON within max_chars while always producing valid JSON."""
    serialized = json.dumps(tool_res, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    trimmed = dict(tool_res)
    for k, v in list(trimmed.items()):
        if isinstance(v, str) and len(v) > 800:
            trimmed[k] = v[:800] + "..."
        elif isinstance(v, list) and len(v) > 20:
            trimmed[k] = v[:20]
    serialized = json.dumps(trimmed, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    for k, v in list(trimmed.items()):
        if isinstance(v, str) and len(v) > 240:
            trimmed[k] = v[:240] + "..."
        elif isinstance(v, list) and len(v) > 8:
            trimmed[k] = v[:8]
    serialized = json.dumps(trimmed, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    compact = {"truncated": True}
    if "status" in tool_res:
        compact["status"] = tool_res["status"]
    if "error" in tool_res:
        compact["error"] = str(tool_res["error"])[:600]
    for k in ("url", "title", "message", "summary", "text", "content"):
        if k in tool_res and k not in compact:
            compact[k] = str(tool_res[k])[:1200]
    out = json.dumps(compact, ensure_ascii=False)
    return out if len(out) <= max_chars else json.dumps(
        {"truncated": True, "preview": out[: max(200, max_chars - 80)]},
        ensure_ascii=False,
    )


def _record_compat_error(agent: Any, res: dict[str, Any], *, fallback_kind: str = "empty_reply") -> None:
    agent._last_provider_error = {
        "provider": "openai_compat",
        "base_url": get_openai_compat_base_url(),
        "model": str(res.get("model") or get_openai_compat_model()),
        "error_kind": str(res.get("error_kind") or fallback_kind),
        "status_code": res.get("status_code"),
        "error": str(res.get("error") or ""),
        "had_thinking_only": bool(res.get("had_thinking_only")),
    }


def _supports_compat_vision(base_url: str, model: str) -> bool:
    if not is_local_url(base_url):
        return True
    root = _ollama_root_url(base_url)
    cached = _OLLAMA_INFO_CACHE.get((root, (model or "").strip()))
    if cached and cached.get("supports_vision") is not None:
        return bool(cached["supports_vision"])
    low = (model or "").lower()
    if any(tag in low for tag in ("vl", "vision", "llava", "minicpm-v", "moondream", "gemma3")):
        return True
    return cached is None


def try_openai_compat_direct_answer(
    agent: Any,
    user_text: str,
    system_prompt: str,
    on_step: Any = None,
    images: list[tuple[bytes, str]] | None = None,
) -> str | None:
    """Single-turn text or Vision answer via configured OpenAI-compatible provider."""
    if not is_openai_compat_configured():
        return None

    base_url = get_openai_compat_base_url()
    sys_msg = system_prompt
    if is_local_url(base_url) and len(sys_msg) > 4500:
        sys_msg = build_compact_tool_prompt(agent, char_budget=4200)

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}]
    hist_texts: list[dict[str, str]] = []
    with agent._lock:
        for item in agent.history[-16:]:
            role = "assistant" if item.role == "model" else "user"
            texts = [
                str(p.text).strip()
                for p in (item.parts or [])
                if getattr(p, "text", None) and not str(p.text).startswith("[старо")
            ]
            joined = " ".join(texts).strip()
            if joined:
                hist_texts.append({"role": role, "content": joined[:1200]})
    messages.extend(hist_texts[-8:])
    messages.append({"role": "user", "content": _build_user_content(user_text, images=images)})

    t0 = time.perf_counter()
    res = openai_compat_chat_completion(messages, tools=None, temperature=0.4, max_tokens=1000)
    if not res.get("ok"):
        _record_compat_error(agent, res)
        if on_step:
            try:
                on_step(
                    "compat_error",
                    {"model": str(res.get("model") or get_openai_compat_model())},
                    {"error": str(res.get("error") or "")[:140]},
                    round((time.perf_counter() - t0) * 1000, 1),
                )
            except Exception:
                pass
        return None
    reply = str(res.get("content") or "").strip()
    if reply:
        agent._last_provider_error = None
        agent.last_used_model = f"compat:{res.get('model') or get_openai_compat_model()}"
        return reply
    _record_compat_error(agent, res, fallback_kind="empty_reply")
    return None


def run_openai_compat_tool_loop(
    agent: Any,
    user_text: str,
    system_prompt: str,
    on_step: Any,
    steps_limit: int,
    images: list[tuple[bytes, str]] | None = None,
) -> str | None:
    """Execute active facade tool calling loop on an OpenAI-compatible or native Ollama provider."""
    if not is_openai_compat_configured():
        return None

    base_url = get_openai_compat_base_url()
    mdl = get_openai_compat_model()
    if is_local_url(base_url):
        ctx_val = _resolve_ollama_num_ctx(base_url, mdl, for_tools=True) if _is_ollama_url(base_url) else 8192
        budget = 6800 if ctx_val >= 16384 else 4800
        eff_system_prompt = build_compact_tool_prompt(agent, char_budget=budget)
    else:
        eff_system_prompt = system_prompt

    messages: list[dict[str, Any]] = [{"role": "system", "content": eff_system_prompt}]
    recent_texts: list[dict[str, str]] = []
    with agent._lock:
        for item in agent.history[-18:]:
            role = "assistant" if item.role == "model" else "user"
            texts = [
                str(p.text).strip()
                for p in (item.parts or [])
                if getattr(p, "text", None) and not str(p.text).startswith("[старо")
            ]
            joined = " ".join(texts).strip()
            if joined:
                recent_texts.append({"role": role, "content": joined[:800]})
    messages.extend(recent_texts[-10:])
    messages.append({"role": "user", "content": _build_user_content(user_text, images=images)})

    tools_schema = build_openai_tools_schema(get_active_facade_tools())
    max_iters = max(1, min(int(steps_limit or 15), 25))
    truth = _TurnTruthTracker(user_text)
    agent._last_turn_steps = []

    for iter_idx in range(max_iters):
        if agent._cancel_event.is_set():
            return ""
        if iter_idx > 0 and len(messages) > 2:
            for m_idx in range(len(messages) - 2):
                m_item = messages[m_idx]
                if m_item.get("role") == "tool":
                    c_val = str(m_item.get("content") or "")
                    if len(c_val) > 400 and '"error"' not in c_val:
                        m_item["content"] = "[ok, свёрнуто]"

        t_llm = time.perf_counter()
        res = openai_compat_chat_completion(messages, tools=tools_schema, temperature=0.25, max_tokens=1400)
        if agent._cancel_event.is_set():
            return ""
        if not res.get("ok"):
            _record_compat_error(agent, res)
            if on_step:
                try:
                    on_step(
                        "compat_error",
                        {"model": str(res.get("model") or mdl)},
                        {"error": str(res.get("error") or "")[:140]},
                        round((time.perf_counter() - t_llm) * 1000, 1),
                    )
                except Exception:
                    pass
            return None

        used_model = str(res.get("model") or mdl)
        agent.last_used_model = f"compat:{used_model}"
        tool_calls = res.get("tool_calls") or []
        if not tool_calls:
            reply = str(res.get("content") or "").strip()
            if not reply:
                _record_compat_error(agent, res, fallback_kind="empty_reply")
                return None
            if has_repetition_loop(reply):
                return "Сбой генерации ответа (зацикливание модели). Повтори запрос, пожалуйста."
            verdict, msg = truth.evaluate_reply(reply)
            if verdict == "nudge":
                messages.append({"role": "user", "content": msg})
                continue
            agent._last_provider_error = None
            return msg

        messages.append(
            {
                "role": "assistant",
                "content": res.get("content") or None,
                "tool_calls": tool_calls,
            }
        )

        pending_images: list[bytes] = []
        for idx, tc in enumerate(tool_calls):
            fn_meta = tc.get("function") if isinstance(tc, dict) else None
            fn_name = str((fn_meta or {}).get("name") or "")
            raw_args = (fn_meta or {}).get("arguments") or "{}"

            if agent._cancel_event.is_set():
                return ""
            fn = agent._tool_map.get(fn_name)
            t0 = time.perf_counter()
            args: dict[str, Any] = {}
            if fn is None:
                tool_res: dict[str, Any] = {"error": f"Unknown tool: {fn_name}"}
            else:
                coerced_args, parse_err = _coerce_tool_args(fn, raw_args)
                if parse_err or coerced_args is None:
                    tool_res = {"error": parse_err or "Invalid tool arguments."}
                else:
                    args = coerced_args
                    try:
                        raw_res = fn(**args)
                        tool_res = raw_res if isinstance(raw_res, dict) else {"result": raw_res}
                    except Exception as exc:
                        tool_res = {"error": f"{type(exc).__name__}: {exc}"}
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

            img_bytes = tool_res.pop("_image_jpeg", None) if isinstance(tool_res, dict) else None
            if isinstance(img_bytes, (bytes, bytearray)) and img_bytes:
                pending_images.append(bytes(img_bytes))

            agent._last_turn_steps.append(
                {
                    "tool": fn_name,
                    "args": dict(args),
                    "result": dict(tool_res) if isinstance(tool_res, dict) else {},
                }
            )
            truth.record(fn_name, args, tool_res)
            agent._record_action_note(fn_name, args, tool_res)

            if on_step:
                try:
                    on_step(fn_name, args, tool_res, elapsed_ms)
                except Exception:
                    pass

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or f"call_{idx}"),
                    "content": _truncate_tool_result_json(tool_res, max_chars=3600),
                }
            )

        if pending_images:
            if _supports_compat_vision(base_url, used_model):
                messages.append(
                    {
                        "role": "user",
                        "content": _build_user_content(
                            "Вот скриншот с экрана/вкладки. Используй его для следующего шага.",
                            images=[(b, "image/jpeg") for b in pending_images[:2]],
                        ),
                    }
                )
            else:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Скриншот получен, но модель {used_model} не поддерживает изображения (Vision). "
                            "Используй текстовые действия (scan_page / read_text / scan)."
                        ),
                    }
                )

    return f"Достигнут лимит шагов за один запрос ({max_iters}). Подскажи, на чём продолжить!"
