"""Grounded public fact collector for ResearchAgent.

Retrieves concise Wikipedia summaries so ResearchAgent and ScriptAgent cite real,
verifiable facts instead of relying purely on LLM memory. Fails soft (returns [])
when offline or when TESTING is enabled.
"""

import logging
import os
import random
import re
import urllib.parse
from typing import Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)

_STOP_SPLIT_RE = re.compile(r"\b(?:vs\.?|versus|and|or|in|on|the|for|of|to|with|a|an)\b", re.IGNORECASE)
_GENERIC_QUERY_WORDS = {
    "video", "videos", "short", "shorts", "reel", "reels", "tiktok", "youtube",
    "motivational", "inspirational", "quote", "quotes", "caption", "captions",
    "background", "music", "explainer", "explain", "animated", "animation",
    "realistic", "documentary", "story", "create", "make", "about", "using",
}


def extract_search_queries(topic: str, description: str = "") -> List[str]:
    """Build targeted Wikipedia search queries from a topic and brief."""
    queries: List[str] = []
    clean_topic = (topic or "").strip()
    if clean_topic:
        # Split "Oxford vs The Aztecs" into ["Oxford", "Aztecs", "Oxford vs The Aztecs"]
        parts = [p.strip(" ,.!?:;\"'") for p in _STOP_SPLIT_RE.split(clean_topic) if p.strip(" ,.!?:;\"'")]
        cleaned_parts = []
        for p in parts:
            words = [w for w in p.split() if w.lower() not in _GENERIC_QUERY_WORDS]
            phrase = " ".join(words).strip()
            if phrase:
                cleaned_parts.append(phrase)
        if len(cleaned_parts) >= 2:
            joined = " ".join(cleaned_parts[:4])
            if joined.lower() not in {q.lower() for q in queries}:
                queries.append(joined)
        for part in cleaned_parts:
            if len(part) >= 3 and part.lower() not in {q.lower() for q in queries}:
                queries.append(part)
        if clean_topic.lower() not in {q.lower() for q in queries} and all(
            w.lower() not in _GENERIC_QUERY_WORDS for w in clean_topic.split()
        ):
            queries.append(clean_topic)

    # Also pull capitalized entity names from description (e.g. "Tenochtitlan")
    if description:
        for match in re.findall(r"\b[A-Z][a-zA-Z]{3,}\b", description):
            if match.lower() not in {q.lower() for q in queries} and match.lower() not in (
                _GENERIC_QUERY_WORDS | {"when", "then", "there", "these", "those", "this", "what", "which", "teaching", "empire", "caption", "visual", "prompt", "same"}
            ):
                queries.append(match)
                if len(queries) >= 5:
                    break
    return queries[:5]


async def collect_grounded_facts(
    topic: str,
    description: str = "",
    max_sources: int = 4,
    allow_external: Optional[bool] = None,
) -> List[Dict[str, str]]:
    """Fetch real Wikipedia summaries for entities in the topic when opted in.

    Returns a list of dicts: [{"title": ..., "url": ..., "extract": ...}].
    Returns [] cleanly when external research is disabled (default), TESTING=1,
    or network access is unavailable.
    """
    from app.core.config import settings

    if allow_external is None:
        enabled = bool(getattr(settings, "ALLOW_EXTERNAL_RESEARCH", False))
    else:
        enabled = bool(allow_external)

    if not enabled or (os.getenv("TESTING") and allow_external is not True):
        return []

    queries = extract_search_queries(topic, description)
    if not queries:
        return []

    headers = {"User-Agent": "ConGenAI/1.0 (https://github.com/AlokNalawade/ConGenAI)"}
    results: List[Dict[str, str]] = []
    seen_titles: set[str] = set()

    try:
        async with httpx.AsyncClient(timeout=5.0, headers=headers, follow_redirects=True) as client:
            for query in queries:
                if len(results) >= max_sources:
                    break
                try:
                    search_resp = await client.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={
                            "action": "query",
                            "list": "search",
                            "srsearch": query,
                            "srlimit": 1,
                            "format": "json",
                        },
                    )
                    if search_resp.status_code != 200:
                        continue
                    hits = search_resp.json().get("query", {}).get("search", [])
                    for hit in hits[:1]:
                        title = hit.get("title", "").strip()
                        if not title or title in seen_titles:
                            continue
                        seen_titles.add(title)
                        slug = urllib.parse.quote(title.replace(" ", "_"), safe="")
                        sum_resp = await client.get(
                            f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
                        )
                        if sum_resp.status_code != 200:
                            continue
                        data = sum_resp.json()
                        extract = (data.get("extract") or "").strip()
                        page_url = (
                            data.get("content_urls", {}).get("desktop", {}).get("page")
                            or f"https://en.wikipedia.org/wiki/{slug}"
                        )
                        if extract:
                            results.append({
                                "title": title,
                                "url": page_url,
                                "extract": extract[:900],
                            })
                        if len(results) >= max_sources:
                            break
                except Exception as exc:
                    logger.debug("Research lookup skipped for query '%s': %s", query, exc)
    except Exception as exc:
        logger.debug("ResearchCollector offline fallback: %s", exc)

    return results


_CLICHE_QUOTE_SUBSTRINGS = (
    "you don't need",
    "you just need",
    "no one is coming to save you",
    "you were not made to",
    "the world demands",
    "work in silence",
    "if not you, then who",
)

_THEME_SYNONYMS: Dict[str, tuple[str, ...]] = {
    "hanuman": ("devotion", "faith", "leap", "limits", "strength", "duty", "courage", "ocean", "fearless"),
    "warrior": ("battle", "fight", "courage", "brave", "fear", "strength", "war", "sword", "stand", "victor"),
    "warriors": ("battle", "fight", "courage", "brave", "fear", "strength", "war", "sword", "stand", "victor"),
    "rain": ("storm", "weather", "thunder", "endure", "calm", "wait", "patience"),
    "wait": ("patience", "prepare", "ready", "still", "moment", "time", "endure"),
    "waiting": ("patience", "prepare", "ready", "still", "moment", "time", "endure"),
    "sea": ("ocean", "leap", "limits", "faith", "storm", "journey"),
    "ocean": ("sea", "leap", "limits", "faith", "storm", "journey"),
    "discipline": ("habit", "self", "control", "master", "focus", "persistence", "effort", "work"),
    "motivational": ("courage", "strength", "mind", "action", "purpose", "life", "character", "will", "fail", "rise"),
    "history": ("history", "past", "empire", "power", "victory", "war", "time", "wisdom"),
    "historian": ("history", "past", "truth", "empire", "civilization", "wisdom"),
    "politician": ("leader", "power", "freedom", "courage", "justice", "nation", "people"),
    "leader": ("leader", "courage", "vision", "power", "victory", "duty", "hope"),
    "sage": ("wisdom", "mind", "still", "peace", "truth", "spirit", "path"),
    "thinker": ("wisdom", "truth", "mind", "reason", "freedom", "knowledge"),
    "entrepreneur": ("business", "work", "risk", "build", "fail", "focus", "vision", "success"),
    "movie": ("fight", "fall", "rise", "power", "fear", "hope", "heart"),
}


_ICONIC_AUTHORS = (
    "marcus aurelius", "seneca", "epictetus", "winston churchill", "abraham lincoln",
    "theodore roosevelt", "nelson mandela", "napoleon", "martin luther king", "chanakya",
    "swami vivekananda", "vivekananda", "buddha", "lao tzu", "confucius", "rumi",
    "bruce lee", "sun tzu", "miyamoto musashi", "steve jobs", "naval ravikant",
    "warren buffett", "henry ford", "albert einstein", "einstein", "feynman", "socrates",
    "aristotle", "plato", "viktor frankl", "muhammad ali", "benjamin franklin",
    "maya angelou", "mark twain", "hemingway", "abdul kalam", "john f. kennedy",
)


def _is_safe_public_url(raw_url: str) -> bool:
    import ipaddress
    import socket

    try:
        parsed = urllib.parse.urlparse((raw_url or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        host = parsed.hostname.strip().lower().strip("[]")
        if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0", "metadata.google.internal"}:
            return False
        try:
            ip_obj = ipaddress.ip_address(host)
            return not (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast)
        except ValueError:
            # Resolve hostname to ensure it doesn't map to internal/loopback IPs
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            for info in infos:
                addr = info[4][0].split("%")[0]
                ip_obj = ipaddress.ip_address(addr)
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                    return False
            return True
    except Exception:
        return False


def _extract_meta_tags(html_text: str) -> tuple[str, str, str]:
    import html as _html

    title = ""
    desc = ""
    image_url = ""
    for pat in (
        r'<meta[^>]+(?:property|name)=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:title["\']',
        r"<title[^>]*>(.*?)</title>",
    ):
        m = re.search(pat, html_text, re.IGNORECASE | re.DOTALL)
        if m and m.group(1).strip():
            title = _html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            break
    for pat in (
        r'<meta[^>]+(?:property|name)=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:description["\']',
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        m = re.search(pat, html_text, re.IGNORECASE | re.DOTALL)
        if m and m.group(1).strip():
            desc = _html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            break
    for pat in (
        r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
    ):
        m = re.search(pat, html_text, re.IGNORECASE | re.DOTALL)
        if m and m.group(1).strip():
            image_url = _html.unescape(m.group(1).strip())
            break
    return title[:240], desc[:500], image_url[:800]


async def _analyze_reference_image_with_qwen(image_url: str, http_client: httpx.AsyncClient) -> str:
    """Download a safe public thumbnail/poster and analyze wardrobe, glamour, lighting, and framing with local Qwen Vision."""
    import base64
    import io
    from PIL import Image
    from app.core.config import settings

    if not image_url or not _is_safe_public_url(image_url):
        return ""
    try:
        img_resp = await http_client.get(image_url, timeout=8.0)
        if img_resp.status_code != 200 or not img_resp.content or len(img_resp.content) > 5 * 1024 * 1024:
            return ""
        with Image.open(io.BytesIO(img_resp.content)) as im:
            im.verify()
        b64_img = base64.b64encode(img_resp.content).decode("ascii")
        ollama_host = (getattr(settings, "OLLAMA_HOST", "") or "http://127.0.0.1:11434").rstrip("/")
        model_name = getattr(settings, "VISION_QA_MODEL", "qwen3.8:27b") or "qwen3.8:27b"
        prompt = (
            "Analyze this reference reel frame/thumbnail in 2-3 concise sentences for video production: "
            "describe the wardrobe/dresses, styling, glamour/allure, lighting, color palette, camera framing, and mood."
        )
        async with httpx.AsyncClient(timeout=45.0) as ollama_client:
            r = await ollama_client.post(
                f"{ollama_host}/api/chat",
                json={
                    "model": model_name,
                    "stream": False,
                    "messages": [{"role": "user", "content": prompt, "images": [b64_img]}],
                },
            )
            if r.status_code == 200:
                msg = ((r.json() or {}).get("message") or {}).get("content") or ""
                return re.sub(r"\s+", " ", msg).strip()[:500]
    except Exception as exc:
        logger.debug("Qwen Vision reference thumbnail analysis skipped (%s): %s", image_url, exc)
    return ""


async def collect_reference_link_context(links: List[str], max_links: int = 8) -> List[Dict[str, str]]:
    """Fetch public title/description/oEmbed context from reference video or channel URLs."""
    from app.core.config import settings

    if os.getenv("TESTING", "").lower() in ("true", "1", "yes"):
        return []
    if not getattr(settings, "ALLOW_EXTERNAL_RESEARCH", False):
        return []

    urls: List[str] = []
    for raw in links or []:
        for token in str(raw or "").split("|"):
            tok = token.strip()
            if tok.lower().startswith(("http://", "https://")) and tok not in urls:
                urls.append(tok)
    urls = urls[:max_links]
    if not urls:
        return []

    results: List[Dict[str, str]] = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    async with httpx.AsyncClient(timeout=6.0, follow_redirects=False, headers=headers) as client:
        for url in urls:
            if not _is_safe_public_url(url):
                continue
            title = ""
            desc = ""
            image_url = ""
            lowered = url.lower()
            try:
                if "youtube.com/" in lowered or "youtu.be/" in lowered:
                    oe = await client.get(
                        "https://www.youtube.com/oembed",
                        params={"url": url, "format": "json"},
                    )
                    if oe.status_code == 200:
                        data = oe.json() or {}
                        title = str(data.get("title") or "").strip()
                        image_url = str(data.get("thumbnail_url") or "").strip()
                        author = str(data.get("author_name") or "").strip()
                        if author:
                            desc = f"Creator: {author}"
                elif "tiktok.com/" in lowered:
                    oe = await client.get(
                        "https://www.tiktok.com/oembed",
                        params={"url": url},
                    )
                    if oe.status_code == 200:
                        data = oe.json() or {}
                        title = str(data.get("title") or "").strip()
                        image_url = str(data.get("thumbnail_url") or "").strip()
                        author = str(data.get("author_name") or "").strip()
                        if author:
                            desc = f"Creator: {author}"
            except Exception:
                pass

            if not (title and desc and image_url):
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200 and "text/html" in (resp.headers.get("content-type") or "").lower():
                        html_title, html_desc, html_img = _extract_meta_tags(resp.text[:120000])
                        title = title or html_title
                        desc = desc or html_desc
                        image_url = image_url or html_img
                except Exception as exc:
                    logger.debug("Reference link fetch failed (%s): %s", url, exc)

            visual_style = await _analyze_reference_image_with_qwen(image_url, client) if image_url else ""
            if title or desc or visual_style:
                results.append({"url": url, "title": title, "description": desc, "visual_style": visual_style})
    return results


def _norm_quote_text(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower()))


async def collect_quotes(
    topic: str,
    description: str = "",
    avoid_quotes: Optional[List[str]] = None,
    max_quotes: int = 12,
    allow_live_network: bool = False,
    allow_external: Optional[bool] = None,
    target_duration: Optional[int] = None,
) -> List[Dict[str, str]]:
    """Fetch curated short quotes from public no-key APIs when opted in.

    Returns [{"quote": ..., "author": ..., "source": ..., "url": ...}].
    Returns [] cleanly when external quote retrieval is disabled (default),
    TESTING is enabled without allow_live_network/allow_external, or offline.
    """
    from app.core.config import settings
    from app.services.story_pacing import build_reel_story_blueprint

    blueprint = build_reel_story_blueprint(target_duration, reel_format="quote_reel", enable_voice=False)

    if allow_external is None:
        enabled = bool(getattr(settings, "ALLOW_EXTERNAL_QUOTES", False))
    else:
        enabled = bool(allow_external)

    if not enabled or (os.getenv("TESTING") and not allow_live_network and allow_external is not True):
        return []

    avoid_norms = [_norm_quote_text(q) for q in (avoid_quotes or []) if _norm_quote_text(q)]
    raw_terms = set(re.findall(r"[a-z]{3,}", f"{topic} {description}".lower())) - _GENERIC_QUERY_WORDS
    expanded_terms = set(raw_terms)
    for term in list(raw_terms):
        expanded_terms.update(_THEME_SYNONYMS.get(term, ()))
    if not expanded_terms:
        expanded_terms.update(("courage", "strength", "mind", "time", "fear", "life", "action"))

    headers = {"User-Agent": "ConGenAI/1.0 (https://github.com/AlokNalawade/ConGenAI; local-agent)"}
    raw_pool: List[Dict[str, str]] = []

    try:
        async with httpx.AsyncClient(timeout=4.5, headers=headers, follow_redirects=True) as client:
            # 1. DummyJSON hosts 1,450+ attributed real quotes; pull two randomized slices each run.
            skip_a = random.randint(0, 1380)
            skip_b = (skip_a + random.randint(180, 700)) % 1380
            for skip in (skip_a, skip_b):
                try:
                    resp = await client.get("https://dummyjson.com/quotes", params={"limit": 60, "skip": skip})
                    if resp.status_code == 200:
                        for item in resp.json().get("quotes", []):
                            q_text = str(item.get("quote") or "").strip()
                            author = str(item.get("author") or "Unknown").strip()
                            if q_text:
                                raw_pool.append({
                                    "quote": q_text,
                                    "author": author,
                                    "source": "dummyjson",
                                    "url": "https://dummyjson.com/quotes",
                                })
                except Exception as exc:
                    logger.debug("DummyJSON quote fetch failed (skip=%s): %s", skip, exc)

            # 2. ZenQuotes hosts curated thinker, leader, philosopher, and entrepreneur quotes (free, no key).
            if not os.getenv("TESTING"):
                try:
                    z_resp = await client.get("https://zenquotes.io/api/quotes")
                    if z_resp.status_code == 200:
                        z_payload = z_resp.json()
                        if isinstance(z_payload, list):
                            for item in z_payload:
                                q_text = str(item.get("q") or "").strip()
                                author = str(item.get("a") or "Unknown").strip()
                                if q_text and author.lower() not in {"unknown", "zenquotes.io"}:
                                    raw_pool.append({
                                        "quote": q_text,
                                        "author": author,
                                        "source": "zenquotes",
                                        "url": "https://zenquotes.io",
                                    })
                except Exception as exc:
                    logger.debug("ZenQuotes fetch failed: %s", exc)

            # 3. Stoic Quotes API for classical philosophical quotes (fails soft when unavailable).
            try:
                resp = await client.get("https://stoic-quotes.com/api/quotes", params={"num": 10})
                if resp.status_code == 200:
                    payload = resp.json()
                    if isinstance(payload, list):
                        for item in payload:
                            q_text = str(item.get("text") or item.get("quote") or "").strip()
                            author = str(item.get("author") or "Stoic").strip()
                            if q_text:
                                raw_pool.append({
                                    "quote": q_text,
                                    "author": author,
                                    "source": "stoic-quotes",
                                    "url": "https://stoic-quotes.com",
                                })
            except Exception as exc:
                logger.debug("Stoic quotes fetch failed: %s", exc)
    except Exception as exc:
        logger.debug("Quote collection offline fallback: %s", exc)

    scored: List[tuple[float, Dict[str, str]]] = []
    seen_norms: set[str] = set()
    max_words_cap = 32 if (target_duration and target_duration >= 15) else 22
    for entry in raw_pool:
        q_text = " ".join(entry["quote"].split())
        words = q_text.split()
        if not (5 <= len(words) <= max_words_cap):
            continue
        low = q_text.lower()
        if any(cliche in low for cliche in _CLICHE_QUOTE_SUBSTRINGS):
            continue
        norm = _norm_quote_text(q_text)
        if not norm or norm in seen_norms:
            continue
        if any(norm in prev or prev in norm for prev in avoid_norms if len(prev) >= 12):
            continue
        seen_norms.add(norm)
        q_words = set(re.findall(r"[a-z]{3,}", low))
        overlap = len(q_words & expanded_terms)
        # Fit quote length to the requested reel size cleanly; jitter keeps repeated runs fresh.
        if blueprint.quote_word_min <= len(words) <= blueprint.quote_word_max:
            size_bonus = 1.6
        elif 7 <= len(words) <= 16:
            size_bonus = 1.0
        else:
            size_bonus = 0.2
        author_low = str(entry.get("author") or "").lower()
        iconic_bonus = 4.0 if any(ic in author_low for ic in _ICONIC_AUTHORS) else 0.0
        score = (overlap * 2.5) + size_bonus + iconic_bonus + random.uniform(0.0, 1.8)
        scored.append((score, {
            "quote": q_text,
            "author": entry["author"],
            "source": entry["source"],
            "url": entry["url"],
        }))

    from app.services.quote_bank import diversify_quotes_by_author

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return diversify_quotes_by_author([item for _, item in scored], max_quotes)
