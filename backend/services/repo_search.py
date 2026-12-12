"""Find public reference repositories on GitHub for a task.

Uses GitHub's repository search API, which needs no key (a token only
raises the rate limit). Returns None when the search could not be done
(turned off, network error, rate limit), so callers can tell "searched and
found nothing" apart from "did not search".
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

from config import settings

logger = logging.getLogger(__name__)

_API = "https://api.github.com/search/repositories"

# Words that describe the request rather than the subject; searching for
# them only adds noise.
_STOPWORDS = frozenset("""
a an and are as at be by can for from how i in into is it its me my of on or our
please should so that the their this to us we what when where which why with you your
write create build make implement add fix find detect audit scan review analyze analyse
diagnose debug ship improve optimize optimise explain design function code script program
app application service some any all using use new legacy existing simple
""".split())


def search_keywords(task: str, limit: int = 4) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9+#.-]{1,}", task.lower())
    keywords: list[str] = []
    for word in words:
        word = word.strip(".-")
        if len(word) < 2 or word in _STOPWORDS or word in keywords:
            continue
        keywords.append(word)
        if len(keywords) == limit:
            break
    return keywords


def search_repositories(task: str, *, max_results: int = 5, broad: bool = False) -> list[dict] | None:
    """Return up to `max_results` repositories, or None if no search ran.

    `broad` searches with fewer keywords, for a second attempt after a
    narrow search found nothing.
    """
    if not settings.REPO_SEARCH_ENABLED:
        return None
    keywords = search_keywords(task, limit=2 if broad else 4)
    if not keywords:
        return None

    query = " ".join(keywords)
    # Best-match ranking over name/description/topics, no forks. Sorting
    # by stars instead surfaced popular keyword-stuffed repos.
    q = f"{query} in:name,description,topics fork:false"
    url = f"{_API}?{urllib.parse.urlencode({'q': q, 'per_page': max_results})}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "aethermesh-research-agent",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (settings.GITHUB_TOKEN or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=settings.REPO_SEARCH_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("GitHub repository search failed for %r: %s", query, exc)
        return None

    repos = []
    for item in (data.get("items") or [])[:max_results]:
        repos.append(
            {
                "name": item.get("full_name", ""),
                "url": item.get("html_url", ""),
                "stars": int(item.get("stargazers_count") or 0),
                "description": (item.get("description") or "")[:200],
            }
        )
    return repos
