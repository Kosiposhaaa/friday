"""On-demand status & weather briefing builder for Пятница (spoken or Telegram)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx2

from friday.config import get_weather_city
from friday.core.memory import load_profile_md
from friday.network import get_httpx_client_kwargs
from friday.tools.ayugram_bridge import ayugram_read_unread, ayugram_status
from friday.tools.dev_and_timers import list_timers
from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_now_playing
from friday.tools.system_tools import get_pc_status

_GEO_CACHE: dict[str, tuple[float, float, str]] = {}
_MET_USER_AGENT = "FridayAssistant/0.9 (https://github.com/friday-assistant)"
_MET_SYMBOL_RU: tuple[tuple[str, str], ...] = (
    ("heavyrainandthunder", "сильный дождь с грозой"),
    ("lightrainandthunder", "небольшой дождь с грозой"),
    ("rainandthunder", "дождь с грозой"),
    ("heavysnowandthunder", "сильный снег с грозой"),
    ("lightsnowandthunder", "небольшой снег с грозой"),
    ("snowandthunder", "снег с грозой"),
    ("thunder", "гроза"),
    ("heavyrain", "сильный дождь"),
    ("lightrain", "небольшой дождь"),
    ("rainshowers", "ливень"),
    ("rain", "дождь"),
    ("heavysleet", "сильный мокрый снег"),
    ("lightsleet", "небольшой мокрый снег"),
    ("sleet", "мокрый снег"),
    ("heavysnow", "сильный снег"),
    ("lightsnow", "небольшой снег"),
    ("snowshowers", "снегопад"),
    ("snow", "снег"),
    ("partlycloudy", "переменная облачность"),
    ("cloudy", "пасмурно"),
    ("fair", "малооблачно"),
    ("clearsky", "ясно"),
    ("fog", "туман"),
)


def resolve_default_weather_city() -> str:
    """Resolve user's configured weather city from env/config or profile.md."""
    cfg_city = (get_weather_city() or "").strip()
    if cfg_city:
        return cfg_city
    try:
        md = load_profile_md() or ""
    except Exception:
        md = ""
    if md:
        m = re.search(r"^\s*[-*]?\s*Город(?:\s*/[^:]*)?:\s*([^\r\n]+)", md, re.MULTILINE | re.IGNORECASE)
        if m:
            cand = re.sub(r"\s*\([^)]*\)\s*$", "", m.group(1)).strip(" .,\t\r\n")
            if cand:
                return cand
    return ""


def _met_symbol_to_ru(symbol_code: str) -> str:
    low = (symbol_code or "").strip().lower()
    if not low:
        return ""
    for prefix, ru_label in _MET_SYMBOL_RU:
        if low.startswith(prefix):
            return ru_label
    return ""


def _format_temp_c(val: float | int) -> str:
    rounded = int(round(float(val)))
    return f"+{rounded}" if rounded > 0 else str(rounded)


def _city_lookup_variants(city: str) -> list[str]:
    clean = " ".join((city or "").strip().split())
    if not clean:
        return []
    out = [clean]
    if len(clean) >= 4 and " " not in clean:
        low = clean.lower()
        if low.endswith("е"):
            out.extend([clean[:-1] + "а", clean[:-1]])
        elif low.endswith("и"):
            out.extend([clean[:-1] + "ь", clean[:-1]])
        elif low.endswith(("у", "ю")):
            out.append(clean[:-1])
    seen: set[str] = set()
    uniq: list[str] = []
    for item in out:
        k = item.lower()
        if item and k not in seen:
            seen.add(k)
            uniq.append(item)
    return uniq


def _geocode_city(client: httpx2.Client, city: str) -> tuple[float, float, str] | None:
    clean = " ".join((city or "").strip().split())
    if not clean:
        return None
    cache_key = clean.lower()
    cached = _GEO_CACHE.get(cache_key)
    if cached is not None:
        return cached
    for cand in _city_lookup_variants(clean):
        try:
            resp = client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": cand, "count": 1, "language": "ru", "format": "json"},
                timeout=3.5,
            )
            if resp.status_code != 200:
                continue
            results = (resp.json() or {}).get("results") or []
            if results and isinstance(results[0], dict):
                lat = float(results[0]["latitude"])
                lon = float(results[0]["longitude"])
                resolved_name = str(results[0].get("name") or cand).strip() or clean
                res = (lat, lon, resolved_name)
                _GEO_CACHE[cache_key] = res
                return res
        except Exception:
            continue
    return None


def _fetch_weather_metno_ru(city: str) -> str:
    """Fetch compact current weather via Open-Meteo geocoding + MET Norway locationforecast."""
    kwargs = get_httpx_client_kwargs()
    try:
        with httpx2.Client(**kwargs, timeout=4.0, follow_redirects=True) as client:
            geo = _geocode_city(client, city)
            if geo is None:
                return ""
            lat, lon, display_city = geo
            resp = client.get(
                "https://api.met.no/weatherapi/locationforecast/2.0/compact",
                params={"lat": round(lat, 4), "lon": round(lon, 4)},
                headers={"User-Agent": _MET_USER_AGENT},
                timeout=4.0,
            )
        if resp.status_code != 200:
            return ""
        ts = ((resp.json() or {}).get("properties") or {}).get("timeseries") or []
        if not ts or not isinstance(ts[0], dict):
            return ""
        data = ts[0].get("data") or {}
        details = (data.get("instant") or {}).get("details") or {}
        temp_val = details.get("air_temperature")
        if temp_val is None:
            return ""
        temp_str = _format_temp_c(float(temp_val))
        wind_val = details.get("wind_speed")
        symbol = ""
        for bucket in ("next_1_hours", "next_6_hours", "next_12_hours"):
            sym = ((data.get(bucket) or {}).get("summary") or {}).get("symbol_code")
            if sym:
                symbol = str(sym)
                break
        desc_ru = _met_symbol_to_ru(symbol)
        desc_part = f", {desc_ru}" if desc_ru else ""
        wind_part = f", ветер {int(round(float(wind_val)))} м/с" if wind_val is not None else ""
        return f"В городе {display_city} сейчас {temp_str}°C{desc_part}{wind_part}"
    except Exception:
        return ""


def fetch_weather_ru(city: str) -> str:
    """Fetch compact current weather in Russian (Open-Meteo geo + MET Norway primary, wttr.in fallback)."""
    clean = (city or "").strip()
    if not clean:
        return ""
    met_txt = _fetch_weather_metno_ru(clean)
    if met_txt:
        return met_txt

    url = f"https://wttr.in/{quote(clean)}?format=j1&lang=ru"
    try:
        kwargs = get_httpx_client_kwargs()
        with httpx2.Client(**kwargs, timeout=3.0, follow_redirects=True) as client:
            resp = client.get(url, headers={"User-Agent": "Friday-Assistant/1.0"})
        if resp.status_code != 200:
            return ""
        data = resp.json()
        cur = (data.get("current_condition") or [None])[0]
        if not isinstance(cur, dict):
            return ""
        temp_c = str(cur.get("temp_C") or "").strip()
        feels_c = str(cur.get("FeelsLikeC") or "").strip()
        desc_ru = ""
        lang_ru = cur.get("lang_ru")
        if isinstance(lang_ru, list) and lang_ru and isinstance(lang_ru[0], dict):
            desc_ru = str(lang_ru[0].get("value") or "").strip().lower()
        if not desc_ru:
            wd = cur.get("weatherDesc")
            if isinstance(wd, list) and wd and isinstance(wd[0], dict):
                desc_ru = str(wd[0].get("value") or "").strip().lower()
        temp_str = f"+{temp_c}" if temp_c.isdigit() and int(temp_c) > 0 else temp_c
        feels_part = f" (ощущается как {feels_c}°C)" if feels_c and feels_c != temp_c else ""
        desc_part = f", {desc_ru}" if desc_ru else ""
        return f"В городе {clean} сейчас {temp_str}°C{feels_part}{desc_part}"
    except Exception:
        return ""


def build_briefing_summary(city_override: str = "") -> dict[str, Any]:
    """Assemble on-demand weather, unread Telegram, timers, PC load & Spotify summary."""
    city = (city_override or "").strip() or resolve_default_weather_city()
    parts: list[str] = []

    weather_txt = fetch_weather_ru(city) if city else ""
    if weather_txt:
        parts.append(weather_txt + ".")

    unread_total = 0
    unread_names: list[str] = []
    try:
        st = ayugram_status()
        if int(st.get("connected_count") or 0) > 0:
            ur = ayugram_read_unread(limit=4)
            if ur.get("status") == "ok":
                chats = ur.get("unread_chats") or []
                unread_total = len(chats)
                for ch in chats[:3]:
                    nm = str(ch.get("chat") or "Чат").strip()
                    cnt = int(ch.get("unread_count") or 1)
                    unread_names.append(f"{nm} ({cnt})")
        if unread_total > 0:
            parts.append(f"В Telegram непрочитанные от: {', '.join(unread_names)}.")
        elif int(st.get("connected_count") or 0) > 0:
            parts.append("В Telegram новых непрочитанных нет.")
    except Exception:
        pass

    timers_cnt = 0
    try:
        tm = list_timers()
        timers_cnt = int(tm.get("count") or 0)
        if timers_cnt > 0:
            items = tm.get("timers") or []
            first = items[0] if items else {}
            parts.append(
                f"Активных таймеров: {timers_cnt}"
                + (f" (ближайший в {first.get('fires_at')})" if first.get("fires_at") else "")
                + "."
            )
    except Exception:
        pass

    pc: dict[str, Any] = {}
    try:
        pc = get_pc_status()
        cpu = pc.get("cpu_percent")
        ram_pct = pc.get("ram_percent")
        if cpu is not None and ram_pct is not None:
            parts.append(f"ПК: проц {round(float(cpu))}%, память {round(float(ram_pct))}%.")
    except Exception:
        pass

    try:
        if is_spicetify_connected():
            sp = spicetify_now_playing()
            if sp.get("is_playing") and sp.get("title"):
                art = f"{sp['artist']} — " if sp.get("artist") else ""
                parts.append(f"Сейчас играет: {art}{sp['title']}.")
    except Exception:
        pass

    summary = " ".join(parts).strip() or "Всё спокойно, данных для сводки пока нет."
    return {
        "status": "ok",
        "summary": summary,
        "city": city,
        "weather": weather_txt,
        "unread_chats": unread_names,
        "timers_count": timers_cnt,
        "pc": pc,
    }
