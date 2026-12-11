"""CoderAgent and ReviewerAgent: Gemini path and local fallbacks.

Uses a fake Gemini client, so no real API calls are made.
"""
from __future__ import annotations

from agents.coder_agent import CoderAgent
from agents.reviewer_agent import ReviewerAgent
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError


class FakeGemini:
    def __init__(self, reply: str | Exception, has_api_key: bool = True):
        self.reply = reply
        self.has_api_key = has_api_key
        self.prompts: list[str] = []

    def generate(self, prompt: str, **_kwargs) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


CODER_REPLY = """ARTIFACT_TYPE: solution
OUTPUT:
```python
def reverse(head):
    prev = None
    while head:
        head.next, prev, head = prev, head, head.next
    return prev
```
EXPLANATION: Iterative in-place reversal.
CONFIDENCE: 0.85
"""


def _node(agent_type: str, **metadata) -> WorkflowNode:
    base = {"task": "Reverse a linked list in Python", "domain": "software", "artifact_type": "solution"}
    base.update(metadata)
    return WorkflowNode(name=agent_type, agent_type=agent_type, metadata=base)


# --- Coder -----------------------------------------------------------------


def test_coder_uses_gemini_and_passes_context():
    gemini = FakeGemini(CODER_REPLY)
    node = _node("coder", context="=== PLANNER ===\nuse two pointers")
    result = CoderAgent(gemini).run(node)

    assert "def reverse" in result.answer
    assert result.confidence == 0.85
    assert result.metadata["local_fallback"] is False
    assert result.metadata["has_code"] is True
    assert "use two pointers" in gemini.prompts[0]
    assert "Reverse a linked list" in gemini.prompts[0]


def test_coder_adds_missing_artifact_type_header():
    reply = CODER_REPLY.replace("ARTIFACT_TYPE: solution\n", "")
    result = CoderAgent(FakeGemini(reply)).run(_node("coder"))
    assert result.answer.startswith("ARTIFACT_TYPE: solution")


def test_coder_falls_back_without_key():
    gemini = FakeGemini(CODER_REPLY, has_api_key=False)
    result = CoderAgent(gemini).run(_node("coder"))
    assert gemini.prompts == []
    assert result.metadata["local_fallback"] is True
    assert result.confidence == 0.45


def test_coder_falls_back_when_rate_limited():
    result = CoderAgent(FakeGemini(GeminiRateLimitError("429"))).run(_node("coder"))
    assert result.metadata["local_fallback"] is True
    assert result.metadata["rate_limited"] is True


def test_coder_falls_back_on_unparseable_reply():
    result = CoderAgent(FakeGemini("Sure! Here's some code.")).run(_node("coder"))
    assert result.metadata["local_fallback"] is True


# --- Reviewer --------------------------------------------------------------


def test_reviewer_uses_gemini_and_reviews_the_artifact():
    reply = (
        "VERDICT: APPROVE\n"
        "ISSUES:\n- None\n"
        "SUGGESTIONS:\n- Add a docstring\n"
        "CONFIDENCE: 0.9\n"
    )
    gemini = FakeGemini(reply)
    result = ReviewerAgent(gemini).run(_node("reviewer", artifact="def reverse(head): ..."))

    assert result.metadata["verdict"] == "APPROVE"
    assert result.metadata["issues"] == []
    assert result.metadata["suggestions"] == ["Add a docstring"]
    assert result.confidence == 0.9
    assert "def reverse(head)" in gemini.prompts[0]


def test_reviewer_verdict_caps_confidence():
    reply = "VERDICT: REJECT\nISSUES:\n- Does not reverse anything\nSUGGESTIONS:\n- Rewrite\nCONFIDENCE: 0.95\n"
    result = ReviewerAgent(FakeGemini(reply)).run(_node("reviewer", artifact="x"))
    assert result.metadata["verdict"] == "REJECT"
    assert result.metadata["issues"] == ["Does not reverse anything"]
    assert result.confidence == 0.3

    reply = "VERDICT: **Request changes**\nISSUES:\n- Off by one\nSUGGESTIONS:\n- Fix loop\nCONFIDENCE: 0.9\n"
    result = ReviewerAgent(FakeGemini(reply)).run(_node("reviewer", artifact="x"))
    assert result.metadata["verdict"] == "REQUEST_CHANGES"
    assert result.confidence == 0.6


def test_reviewer_falls_back_on_missing_verdict_or_error():
    result = ReviewerAgent(FakeGemini("Looks fine to me.")).run(_node("reviewer", artifact="x"))
    assert result.metadata["local_fallback"] is True

    result = ReviewerAgent(FakeGemini(RuntimeError("network"))).run(_node("reviewer", artifact="x"))
    assert result.metadata["local_fallback"] is True
    assert result.metadata["rate_limited"] is True


def test_local_reviewer_confidence_stays_modest():
    artifact = "ARTIFACT_TYPE: solution\nOUTPUT:\n## Task\n" + "x" * 200
    result = ReviewerAgent(None).run(_node("reviewer", artifact=artifact))
    assert result.metadata["verdict"] == "APPROVE"
    assert result.confidence <= 0.55
