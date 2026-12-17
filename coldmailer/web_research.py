from __future__ import annotations

import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import requests


@dataclass
class SearchSnippet:
    title: str
    url: str
    snippet: str


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"<script[^>]*>.*?</script>", " ", raw, flags=re.S | re.I)
    txt = re.sub(r"<style[^>]*>.*?</style>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return " ".join(html.unescape(txt).split())


def _search_ddg(query: str, limit: int = 5) -> list[SearchSnippet]:
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            timeout=8,
        )
        if resp.status_code != 200:
            return []
        links = re.findall(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', resp.text
        )
        snippets = re.findall(
            r'class="result__snippet"[^>]*>(.*?)</a>', resp.text, re.S
        )
        results: list[SearchSnippet] = []
        for idx, (href, raw_title) in enumerate(links[:limit]):
            if "uddg=" in href:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = qs.get("uddg", [href])[0]
            snip = _strip_tags(snippets[idx]) if idx < len(snippets) else ""
            title = _strip_tags(raw_title)
            if title and href.startswith("http"):
                results.append(SearchSnippet(title=title, url=href, snippet=snip[:240]))
        return results
    except Exception:
        return []


def _search_google_news(query: str, limit: int = 4) -> list[SearchSnippet]:
    try:
        q = urllib.parse.quote(query)
        resp = requests.get(
            f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en",
            timeout=8,
        )
        if resp.status_code != 200:
            return []
        root = ET.fromstring(resp.text)
        out: list[SearchSnippet] = []
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if title and link:
                out.append(SearchSnippet(title=title, url=link, snippet="News item"))
        return out
    except Exception:
        return []


def _extract_page_highlights(url: str, max_chars: int = 1300) -> str:
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            timeout=6,
        )
        if resp.status_code != 200 or "text/html" not in resp.headers.get("Content-Type", ""):
            return ""
        body_html = resp.text[:160000]
        headings = re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", body_html, re.S | re.I)
        paras = re.findall(r"<p[^>]*>(.*?)</p>", body_html, re.S | re.I)

        clean_headings = [
            c for c in (_strip_tags(h) for h in headings) if 15 <= len(c) <= 140
        ]
        clean_paras = [
            c
            for c in (_strip_tags(p) for p in paras)
            if 60 <= len(c) <= 420
            and not any(
                junk in c.lower()
                for junk in ("cookie", "privacy policy", "subscribe", "sign up", "all rights reserved", "javascript")
            )
        ]

        seen: set[str] = set()
        parts: list[str] = []
        for item in clean_headings[:5] + clean_paras[:5]:
            key = item.lower()
            if key not in seen:
                seen.add(key)
                parts.append(item)
        return " | ".join(parts)[:max_chars]
    except Exception:
        return ""


def prefetch_company_context(company: str) -> str:
    """Fetch free web snippets + top engineering page headings & paragraphs so agy needs 1 turn."""
    clean_name = " ".join(company.strip().split())
    snippets = _search_ddg(f"{clean_name} engineering", limit=5)
    if not snippets:
        base_name = re.sub(r"\s+(india|us|uk|labs|inc|corp|ltd)\b", "", clean_name, flags=re.I).strip()
        if base_name and base_name.lower() != clean_name.lower():
            snippets = _search_ddg(f"{base_name} engineering blog", limit=5)
    if not snippets:
        snippets = _search_google_news(f"{clean_name} engineering product", limit=4)
    if not snippets:
        return ""

    lines: list[str] = []
    company_token = re.sub(r"[^a-z0-9]", "", clean_name.lower().split()[0])
    fetched_count = 0
    for s in snippets:
        lines.append(f"- [{s.title}]({s.url}): {s.snippet}")
        if (
            fetched_count < 2
            and company_token
            and company_token in s.url.lower()
            and any(k in s.url.lower() for k in ("blog", "engineering", "tech", "stories", "news", "ai", "about", "careers"))
        ):
            highlights = _extract_page_highlights(s.url)
            if highlights:
                lines.append(f"  Extracted details: {highlights}")
                fetched_count += 1
    return "\n".join(lines)
