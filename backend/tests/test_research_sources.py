"""The researcher counts sources it actually retrieved (Google Search
grounding and GitHub repositories), never the model's own estimate."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

import agents.researcher_agent as researcher_mod
import services.repo_search as repo_search
from agents.researcher_agent import ResearcherAgent
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError, extract_grounding_sources

REPOS = [{"name": "acme/sqlguard", "url": "https://github.com/acme/sqlguard", "stars": 120, "description": "SQLi checks"}]
WEB = [
    {"title": "owasp.org", "url": "https://example.test/a"},
    {"title": "nodejs.org", "url": "https://example.test/b"},
]
REPLY = "SUMMARY: s\nFACTS:\n- f\nSOURCES: 40\nCONTRADICTION_SCORE: 0.1\nCONFIDENCE: 0.8"


class FakeGemini:
    has_api_key = True

    def __init__(self, grounded_error=None, plain_error=None):
        self.grounded_error, self.plain_error, self.prompts = grounded_error, plain_error, []

    def generate_grounded(self, prompt, **_):
        self.prompts.append(prompt)
        if self.grounded_error:
            raise self.grounded_error
        return REPLY, list(WEB)

    def generate(self, prompt, **_):
        if self.plain_error:
            raise self.plain_error
        return REPLY


def _node(requires_code=True, reason=None):
    meta = {
        "task": "Detect SQL injection in our Express API",
        "shared_context": {"planner": f"PLAN: x\nREQUIRES_CODE: {'true' if requires_code else 'false'}"},
    }
    if reason:
        meta["reason"] = reason
    return WorkflowNode(name="Researcher", agent_type="researcher", metadata=meta)


@pytest.fixture
def repos(monkeypatch):
    calls = []

    def fake(task, *, broad=False, max_results=5):
        calls.append(broad)
        return fake.result

    fake.result = list(REPOS)
    monkeypatch.setattr(researcher_mod, "search_repositories", fake)
    fake.calls = calls
    return fake


def test_counts_retrieved_sources_not_model_estimate(repos):
    gemini = FakeGemini()
    result = ResearcherAgent(gemini).run(_node())
    assert result.metadata["sources"] == 3  # 2 web pages + 1 repo, not 40
    assert result.metadata["repository_found"] is True
    assert result.metadata["grounded"] is True
    assert "SOURCES: 40" not in result.answer
    assert "SOURCES: 3" in result.answer and "https://example.test/a" in result.answer
    assert "acme/sqlguard" in gemini.prompts[0]


def test_no_repos_found_sets_repository_found_false(repos):
    repos.result = []
    result = ResearcherAgent(FakeGemini()).run(_node())
    assert result.metadata["repository_found"] is False
    assert result.metadata["sources"] == 2


def test_no_code_task_skips_repo_search(repos):
    result = ResearcherAgent(FakeGemini()).run(_node(requires_code=False))
    assert repos.calls == []
    assert "repository_found" not in result.metadata


def test_search_unavailable_does_not_claim_missing_repo(repos):
    repos.result = None
    result = ResearcherAgent(FakeGemini()).run(_node())
    assert "repository_found" not in result.metadata


def test_policy_added_repository_search_searches_broadly(repos):
    ResearcherAgent(FakeGemini()).run(_node(requires_code=False, reason="repository_search"))
    assert repos.calls == [True]


def test_grounding_failure_falls_back_to_plain_with_no_web_sources(repos):
    result = ResearcherAgent(FakeGemini(grounded_error=RuntimeError("tool unsupported"))).run(_node())
    assert result.metadata["grounded"] is False
    assert result.metadata["sources"] == 1


def test_rate_limit_uses_local_research(repos):
    result = ResearcherAgent(FakeGemini(grounded_error=GeminiRateLimitError("429"))).run(_node())
    assert result.metadata["local_fallback"] is True
    assert result.metadata["sources"] == 1


def test_offline_counts_only_repos(repos):
    result = ResearcherAgent(None).run(_node())
    assert result.metadata["sources"] == 1
    assert result.metadata["web_sources"] == []


def test_extract_grounding_sources_dedupes():
    web = lambda u, t: SimpleNamespace(web=SimpleNamespace(uri=u, title=t, domain=None))  # noqa: E731
    response = SimpleNamespace(
        candidates=[SimpleNamespace(grounding_metadata=SimpleNamespace(grounding_chunks=[
            web("https://x/1", "One"), web("https://x/1", "One"), web("https://x/2", None),
            SimpleNamespace(web=None),
        ]))]
    )
    assert extract_grounding_sources(response) == [
        {"title": "One", "url": "https://x/1"}, {"title": "https://x/2", "url": "https://x/2"}]
    assert extract_grounding_sources(SimpleNamespace(candidates=None)) == []


def test_search_keywords_drop_request_words():
    assert repo_search.search_keywords("Detect SQL injection vulnerabilities in legacy Express API endpoints") == [
        "sql", "injection", "vulnerabilities", "express"]


def test_github_search_parses_and_handles_errors(monkeypatch):
    monkeypatch.setattr(repo_search.settings, "REPO_SEARCH_ENABLED", True)
    body = {"items": [{"full_name": "a/b", "html_url": "https://github.com/a/b", "stargazers_count": 7, "description": None}]}
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(repo_search.urllib.request, "urlopen", fake_urlopen)
    assert repo_search.search_repositories("parse yaml config in rust") == [
        {"name": "a/b", "url": "https://github.com/a/b", "stars": 7, "description": ""}]
    assert "q=parse+yaml+config+rust+in%3Aname%2Cdescription%2Ctopics+fork%3Afalse" in seen["url"]

    def boom(request, timeout):
        raise repo_search.urllib.error.URLError("offline")

    monkeypatch.setattr(repo_search.urllib.request, "urlopen", boom)
    assert repo_search.search_repositories("parse yaml config in rust") is None


def test_search_disabled_returns_none():
    assert repo_search.search_repositories("parse yaml in rust") is None
