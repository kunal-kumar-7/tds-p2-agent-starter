"""Read only the IITM Discourse TDS category with a separate user API key."""

import json
import logging
from pathlib import Path

import httpx
from bs4 import BeautifulSoup


ORIGIN = "https://discourse.onlinedegree.iitm.ac.in"
CATEGORY_ID = 34
KEY_FILE = Path("/etc/tds-discourse/user-api-key")
MAX_RESPONSE = 1024 * 1024
log = logging.getLogger(__name__)


def read_json(path, key, params=None):
    with httpx.stream(
        "GET", ORIGIN + path, params=params,
        headers={"Accept": "application/json", "User-Api-Key": key},
        timeout=6, trust_env=False, follow_redirects=False,
    ) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=16384):
            body.extend(chunk)
            if len(body) > MAX_RESPONSE:
                raise ValueError("Discourse response too large")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("Unexpected Discourse response")
    return value


def read_discourse_help(query, topic_id=None):
    """Return excerpts only for topics produced by a category-scoped search."""
    try:
        key = KEY_FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return "IITM Discourse access is unavailable. Use the public source."

    try:
        results = read_json("/search.json", key, {"q": f"category:tds-kb {query}"})
        topics = {
            topic["id"]: topic for topic in results.get("topics", [])
            if topic.get("category_id") == CATEGORY_ID and type(topic.get("id")) is int
        }
        if topic_id is None:
            return "\n".join(
                f"{number} | {topic['title'][:180]} | {ORIGIN}/t/{number}"
                for number, topic in list(topics.items())[:6]
            ) or "No matching IITM TDS topics. Use the public source."

        if topic_id not in topics:
            return "Choose a topic ID from the same IITM TDS search."
        thread = read_json(f"/t/{topic_id}.json", key)
        if thread.get("category_id") != CATEGORY_ID or thread.get("archetype") != "regular":
            return "The topic is outside the IITM TDS course category."
        excerpts = []
        for post in thread.get("post_stream", {}).get("posts", [])[:3]:
            content = BeautifulSoup(post.get("cooked", ""), "html.parser")
            excerpts.append(content.get_text(" ", strip=True)[:950])
        return "\n".join([
            f"IITM TDS community posts (verify against the official task): {ORIGIN}/t/{topic_id}",
            *excerpts,
        ])
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError) as exc:
        log.warning("IITM Discourse lookup failed (%s)", type(exc).__name__)
        return "IITM Discourse is temporarily unavailable. Use the public source."
