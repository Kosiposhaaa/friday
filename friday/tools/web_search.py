"""Silent background internet search (zero browser tabs/focus stealing)."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote_plus

import httpx2

from friday.network import get_httpx_client_kwargs

_TAG_RE = re.compile(r"<[^>]+>")
_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.S)
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def _strip_html(raw: str) -> str:
    txt = _TAG_RE.sub(" ", html.unescape(raw or ""))
    return re.sub(r"\s+", " ", txt).strip()


def parse_rss_items(xml_text: str, *, source_tag: str = "", limit: int = 6) -> list[dict[str, str]]:
    """Extract clean title/snippet/url dicts from RSS 2.0 XML responses."""
    out: list[dict[str, str]] = []
    for raw in _ITEM_RE.findall(xml_text or ""):
        tm = re.search(r"<title>(.*?)</title>", raw, re.S)
        dm = re.search(r"<description>(.*?)</description>", raw, re.S)
        lm = re.search(r"<link>(.*?)</link>", raw, re.S)
        pm = re.search(r"<pubDate>(.*?)</pubDate>", raw, re.S)
        title = _strip_html(tm.group(1) if tm else "")
        snippet = _strip_html(dm.group(1) if dm else "")
        url = _strip_html(lm.group(1) if lm else "")
        pub = _strip_html(pm.group(1) if pm else "")
        if not title:
            continue
        if snippet == title:
            snippet = ""
        out.append(
            {
                "title": title[:180],
                "snippet": snippet[:260],
                "url": url[:260],
                "published": pub[:40],
                "source": source_tag,
            }
        )
        if len(out) >= limit:
            break
    return out


def silent_web_search(query: str, max_results: int = 6) -> dict[str, Any]:
    """Search Google News RSS + Russian Wikipedia API (+ Bing RSS fallback) silently without Brave."""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"status": "error", "error": "Укажи поисковый запрос."}

    cap = max(1, min(10, int(max_results)))
    results: list[dict[str, str]] = []
    seen_titles: set[str] = set()

    def _add(items: list[dict[str, str]]) -> None:
        for it in items:
            key = it["title"].lower()
            if key and key not in seen_titles:
                seen_titles.add(key)
                results.append(it)

    try:
        with httpx2.Client(
            **get_httpx_client_kwargs(),
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"},
        ) as client:
            # 1. Google News RSS (fast, fresh 2025-2026 articles & releases in Russian)
            try:
                gnews_url = (
                    f"https://news.google.com/rss/search?q={quote_plus(clean_q)}"
                    "&hl=ru&gl=RU&ceid=RU:ru"
                )
                resp = client.get(gnews_url)
                if resp.status_code == 200:
                    _add(parse_rss_items(resp.text, source_tag="google_news", limit=cap))
            except Exception:
                pass

            # 2. Russian Wikipedia API (clean encyclopedic overview)
            if len(results) < cap:
                try:
                    wiki_url = (
                        "https://ru.wikipedia.org/w/api.php?action=query&list=search"
                        f"&srsearch={quote_plus(clean_q)}&format=json&srlimit=3"
                    )
                    w_resp = client.get(
                        wiki_url,
                        headers={"User-Agent": "FridayAssistant/1.0 (https://localhost/friday)"},
                    )
                    if w_resp.status_code == 200 and w_resp.text.lstrip().startswith("{"):
                        hits = ((w_resp.json().get("query") or {}).get("search")) or []
                        wiki_items = [
                            {
                                "title": str(h.get("title") or "").strip()[:180],
                                "snippet": _strip_html(str(h.get("snippet") or ""))[:260],
                                "url": f"https://ru.wikipedia.org/wiki/{quote_plus(str(h.get('title') or ''))}",
                                "published": "",
                                "source": "wikipedia_ru",
                            }
                            for h in hits
                            if str(h.get("title") or "").strip()
                        ]
                        _add(wiki_items)
                except Exception:
                    pass

            # 3. Bing RSS fallback if few results found
            if len(results) < 3:
                try:
                    bing_url = f"https://www.bing.com/search?format=rss&q={quote_plus(clean_q)}"
                    b_resp = client.get(bing_url)
                    if b_resp.status_code == 200:
                        _add(parse_rss_items(b_resp.text, source_tag="bing", limit=cap))
                except Exception:
                    pass
    except Exception as exc:
        return {"status": "error", "query": clean_q, "error": str(exc)}

    trimmed = results[:cap]
    return {
        "status": "ok" if trimmed else "empty",
        "query": clean_q,
        "count": len(trimmed),
        "results": trimmed,
    }
