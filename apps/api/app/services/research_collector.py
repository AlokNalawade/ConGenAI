"""Grounded public fact collector for ResearchAgent.

Retrieves concise Wikipedia summaries so ResearchAgent and ScriptAgent cite real,
verifiable facts instead of relying purely on LLM memory. Fails soft (returns [])
when offline or when TESTING is enabled.
"""

import logging
import os
import re
import urllib.parse
from typing import Dict, List
import httpx

logger = logging.getLogger(__name__)

_STOP_SPLIT_RE = re.compile(r"\b(?:vs\.?|versus|and|or|in|on|the|for|of|to|with|a|an)\b", re.IGNORECASE)
_GENERIC_QUERY_WORDS = {
    "video", "videos", "short", "shorts", "reel", "reels", "tiktok", "youtube",
    "motivational", "inspirational", "explainer", "explain", "animated", "animation",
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


async def collect_grounded_facts(topic: str, description: str = "", max_sources: int = 4) -> List[Dict[str, str]]:
    """Fetch real Wikipedia summaries for entities in the topic.

    Returns a list of dicts: [{"title": ..., "url": ..., "extract": ...}].
    Returns [] cleanly if TESTING=1 or if network access is unavailable.
    """
    if os.getenv("TESTING"):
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
