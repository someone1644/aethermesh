"""Analyst, optimizer, debugger and security auditor: real Gemini path with
the honest placeholder as fallback."""
from __future__ import annotations

import pytest

from agents.analyst_agent import AnalystAgent
from agents.debugger_agent import DebuggerAgent
from agents.optimizer_agent import OptimizerAgent
from agents.security_agent import SecurityAuditorAgent
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError

AGENTS = [
    (AnalystAgent, "analyst"),
    (OptimizerAgent, "optimizer"),
    (DebuggerAgent, "debugger"),
    (SecurityAuditorAgent, "security_auditor"),
]


class FakeGemini:
    has_api_key = True

    def __init__(self, reply="## Findings\n- something real\nCONFIDENCE: 0.72", error=None):
        self.reply, self.error, self.prompts = reply, error, []

    def generate(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.reply


def _node(agent_type):
    return WorkflowNode(
        name=agent_type,
        agent_type=agent_type,
        metadata={
            "task": "Write a python function to parse dates",
            "domain": "software engineering",
            "shared_context": {
                "planner": "PLAN: write parse_date",
                "coder": "```python\ndef parse_date(s): return s\n```",
                "sandbox_runner": "FAILED: ValueError",
                "evaluator": "ignored",
            },
        },
    )


@pytest.mark.parametrize("cls,name", AGENTS)
def test_gemini_path_is_real(cls, name):
    gemini = FakeGemini()
    result = cls(gemini).run(_node(name))
    assert result.metadata["simulated"] is False
    assert result.confidence == 0.72
    assert "something real" in result.answer
    prompt = gemini.prompts[0]
    assert "parse dates" in prompt
    assert "def parse_date" in prompt and "FAILED: ValueError" in prompt
    assert "ignored" not in prompt
    assert set(result.metadata["context_used"]) == {"planner", "coder", "sandbox_runner"}


@pytest.mark.parametrize("cls,name", AGENTS)
def test_no_key_uses_simulated_placeholder(cls, name):
    result = cls(None).run(_node(name))
    assert result.metadata["simulated"] is True
    assert result.confidence == 0.0


@pytest.mark.parametrize("cls,name", AGENTS)
@pytest.mark.parametrize("error", [GeminiRateLimitError("429"), RuntimeError("boom")])
def test_gemini_failure_falls_back(cls, name, error):
    result = cls(FakeGemini(error=error)).run(_node(name))
    assert result.metadata["simulated"] is True
    assert result.metadata["fallback_reason"]


def test_empty_reply_falls_back():
    result = DebuggerAgent(FakeGemini(reply="  ")).run(_node("debugger"))
    assert result.metadata["simulated"] is True


def test_missing_confidence_defaults_to_half():
    result = AnalystAgent(FakeGemini(reply="## Options\n- A\n- B")).run(_node("analyst"))
    assert result.confidence == 0.5
