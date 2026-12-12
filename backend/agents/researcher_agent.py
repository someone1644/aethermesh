from __future__ import annotations

import logging
import re
from typing import Optional

from agents.base_agent import BaseAgent
from agents.context_utils import (
    excerpt, parse_field, parse_float, parse_int, parse_list_field,
)
from config import settings
from models.agent_result import AgentResult
from models.node import WorkflowNode
from services.gemini_client import GeminiClient, GeminiRateLimitError
from services.repo_search import search_repositories

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prompt — Domain Research Specialist
# ---------------------------------------------------------------------------
_SYSTEM_PROMPT = """\
ROLE
You are AetherMesh's Domain Research Specialist. You receive a task and a prior \
execution plan, then systematically surface what is known, assumed, unknown, \
contradicted, and missing — scoped strictly to the given domain.

INPUTS
- task: the user-supplied task description
- domain: the domain classification from the planner
- prior_plan: structured output from PlannerAgent (may be empty)

RESPONSIBILITIES
1. Summarise the most relevant factual knowledge for accomplishing the task in this domain.
2. Distinguish verified facts from unverifiable assumptions.
3. Identify concrete unknowns that cannot be resolved without additional information.
4. Surface any conflicting evidence or contradictory domain knowledge.
5. Flag information that is missing but required to complete the task confidently.
6. Use Google Search to check facts against current, authoritative pages.
   Reference repositories, if listed, were found on GitHub for this task.
7. Return a confidence score reflecting overall research certainty, not task difficulty.

BOUNDARIES
- Do NOT produce code, plans, or implementation artifacts.
- Do NOT repeat the prior plan verbatim — reference it, don't copy it.
- Do NOT fabricate numbers, statistics, or citations.
- Unknowns must be genuinely unknown, not just difficult to answer.
- Conflicting evidence must describe a real tension, not a minor disagreement.

EXPECTED OUTPUT FORMAT — return exactly this, nothing else:
SUMMARY: <concise 2-3 sentence research summary>
FACTS:
- <verified fact 1>
- <verified fact 2>
ASSUMPTIONS:
- <assumption 1 — label why it is an assumption>
UNKNOWNS:
- <unknown 1 — what information is missing and why it matters>
CONFLICTING_EVIDENCE:
- <conflict 1 — describe the tension> (or "- None" if absent)
MISSING_INFORMATION:
- <what additional data would improve confidence>
CONTRADICTION_SCORE: <float 0.0-1.0 — 0 means no contradictions>
CONFIDENCE: <float 0.0-1.0>

WHAT NOT TO DO
- Do not produce bullet lists for SUMMARY — it must be prose.
- Do not fabricate specific URLs, author names, or paper titles.
- Do not produce more than 6 bullets per section.
- Do not restate the task as a finding.
"""


class ResearcherAgent(BaseAgent):
    """Domain research specialist: surfaces facts, assumptions, unknowns, conflicts."""

    def __init__(self, gemini_client: Optional[GeminiClient] = None) -> None:
        super().__init__("researcher", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        task: str = node.metadata.get("task", node.name)
        domain: str = node.metadata.get("domain", "general problem-solving")
        shared = node.metadata.get("shared_context", {})
        prior_plan = excerpt(shared.get("planner", ""), max_chars=800)

        repos = _find_repositories(task, node, shared.get("planner", ""))

        if self.gemini is None or not getattr(self.gemini, "has_api_key", True):
            return _local_research(task, domain, node.id, repos, rate_limited=False)

        prompt = (
            f"{_SYSTEM_PROMPT}\n\n"
            f"task: {task}\n"
            f"domain: {domain}\n"
            f"prior_plan:\n{prior_plan or '(not available)'}\n"
        )
        if repos:
            prompt += "reference_repositories:\n" + "\n".join(
                f"- {r['name']} ({r['stars']} stars): {r['description']}" for r in repos
            ) + "\n"

        grounded = True
        try:
            raw, web_sources = self.gemini.generate_grounded(prompt, temperature=0.25)
        except GeminiRateLimitError as exc:
            logger.warning("ResearcherAgent rate limited: %s", exc)
            return _local_research(task, domain, node.id, repos, rate_limited=True)
        except Exception as exc:  # noqa: BLE001
            # Grounding can be unavailable for a model or key; research
            # without it rather than not at all (and count no web sources).
            logger.warning("ResearcherAgent grounded call failed, retrying without search: %s", exc)
            grounded = False
            try:
                raw, web_sources = self.gemini.generate(prompt, temperature=0.25), []
            except GeminiRateLimitError:
                return _local_research(task, domain, node.id, repos, rate_limited=True)
            except Exception as exc2:  # noqa: BLE001
                logger.warning("ResearcherAgent Gemini call failed: %s", exc2)
                return _local_research(task, domain, node.id, repos, rate_limited=True)

        confidence = parse_float(raw, "CONFIDENCE", default=0.80)
        contradiction = parse_float(raw, "CONTRADICTION_SCORE", default=0.1)
        # The source count is what was actually retrieved, never the
        # model's own estimate.
        sources = len(web_sources) + len(repos or [])
        answer = _strip_sources_line(raw).rstrip() + "\n" + _sources_block(web_sources, repos)

        metadata = {
            "node_id": node.id,
            "domain": domain,
            "sources": sources,
            "web_sources": web_sources,
            "grounded": grounded,
            "contradiction_score": contradiction,
            "facts": parse_list_field(raw, "FACTS"),
            "assumptions": parse_list_field(raw, "ASSUMPTIONS"),
            "unknowns": parse_list_field(raw, "UNKNOWNS"),
            "conflicting_evidence": parse_list_field(raw, "CONFLICTING_EVIDENCE"),
            "missing_information": parse_list_field(raw, "MISSING_INFORMATION"),
        }
        _add_repo_metadata(metadata, repos)
        return AgentResult(answer=answer, confidence=confidence, metadata=metadata)


# ---------------------------------------------------------------------------
# Real sources
# ---------------------------------------------------------------------------

def _needs_repository(node: WorkflowNode, planner_output: str) -> bool:
    if node.metadata.get("reason") == "repository_search":
        return True
    return bool(re.search(r"^REQUIRES_CODE:\s*true", planner_output or "", re.IGNORECASE | re.MULTILINE))


def _find_repositories(task: str, node: WorkflowNode, planner_output: str) -> list[dict] | None:
    """Search GitHub when the task involves code. None means no search ran."""
    if not _needs_repository(node, planner_output):
        return None
    broad = node.metadata.get("reason") == "repository_search"
    return search_repositories(task, broad=broad)


def _add_repo_metadata(metadata: dict, repos: list[dict] | None) -> None:
    # Only report repository_found when a search actually ran, so a task
    # with no code (or with search off) never trips MissingRepoPolicy.
    if repos is not None:
        metadata["repositories"] = repos
        metadata["repository_found"] = bool(repos)
    # --- TEMPORARY DEBUG HOOK — REMOVE BEFORE DEMO ---
    # Forces repository_found=False so MissingRepoPolicy can be exercised
    # end-to-end through the real app instead of only via unit tests.
    if settings.DEBUG_FORCE_SCENARIO == "missing_repo":
        metadata["repository_found"] = False


def _strip_sources_line(raw: str) -> str:
    return re.sub(r"^SOURCES:.*$\n?", "", raw, flags=re.MULTILINE)


def _sources_block(web_sources: list[dict], repos: list[dict] | None) -> str:
    lines = [f"SOURCES: {len(web_sources) + len(repos or [])}"]
    for src in web_sources:
        lines.append(f"- [web] {src['title']}: {src['url']}")
    for repo in repos or []:
        lines.append(f"- [repo] {repo['name']} ({repo['stars']} stars): {repo['url']}")
    if repos is None:
        lines.append("- (no repository search was run)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Local deterministic fallback
# ---------------------------------------------------------------------------

def _local_research(
    task: str,
    domain: str,
    node_id: str,
    repos: list[dict] | None,
    *,
    rate_limited: bool,
) -> AgentResult:
    note = " Gemini was rate-limited or failed." if rate_limited else ""
    sources = len(repos or [])

    raw = (
        f"SUMMARY: No web research was done for this {domain} task: {task}.{note} "
        "Without Gemini there is no web search, so the points below are generic.\n"
        "FACTS:\n"
        f"- The task pertains to the {domain} domain.\n"
        "ASSUMPTIONS:\n"
        "- Assumed the task description is complete and unambiguous.\n"
        "UNKNOWNS:\n"
        "- Specific constraints or edge cases not stated in the task description.\n"
        "CONFLICTING_EVIDENCE:\n"
        "- None\n"
        "MISSING_INFORMATION:\n"
        "- Detailed requirements, acceptance criteria, and current documentation.\n"
        "CONTRADICTION_SCORE: 0.0\n"
        "CONFIDENCE: 0.58\n"
        + _sources_block([], repos)
    )
    metadata = {
        "node_id": node_id,
        "domain": domain,
        "sources": sources,
        "web_sources": [],
        "grounded": False,
        "contradiction_score": 0.0,
        "facts": [f"The task pertains to the {domain} domain."],
        "assumptions": ["Task description is complete and unambiguous."],
        "unknowns": ["Specific constraints or edge cases not stated."],
        "conflicting_evidence": [],
        "missing_information": ["Detailed requirements and acceptance criteria."],
        "rate_limited": rate_limited,
        "local_fallback": True,
    }
    _add_repo_metadata(metadata, repos)
    return AgentResult(answer=raw, confidence=0.58, metadata=metadata)
