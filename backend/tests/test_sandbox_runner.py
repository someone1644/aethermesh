"""SandboxRunnerAgent: really executes the coder's Python in a subprocess."""
from __future__ import annotations

import os

import pytest

from agents.reviewer_agent import ReviewerAgent
from agents.sandbox_runner import SandboxRunnerAgent, extract_python
from config import settings
from models.node import WorkflowNode


@pytest.fixture
def sandbox_on(monkeypatch):
    monkeypatch.setattr(settings, "SANDBOX_EXECUTION_ENABLED", True)
    monkeypatch.setattr(settings, "SANDBOX_TIMEOUT_SECONDS", 5.0)


def _run(coder_output: str):
    node = WorkflowNode(
        name="Sandbox Runner",
        agent_type="sandbox_runner",
        metadata={"shared_context": {"coder": coder_output}},
    )
    return SandboxRunnerAgent().run(node)


def _fenced(code: str, lang: str = "python") -> str:
    return f"OUTPUT:\n```{lang}\n{code}\n```\nCONFIDENCE: 0.8"


def test_disabled_by_default_runs_nothing():
    assert settings.SANDBOX_EXECUTION_ENABLED is False
    result = _run(_fenced("print('hi')"))
    assert result.metadata["executed"] is False
    assert result.metadata["not_run_reason"] == "disabled"
    assert result.metadata["simulated"] is True  # no confidence signal


def test_passing_code_with_asserts(sandbox_on):
    result = _run(_fenced("def add(a, b):\n    return a + b\n\nassert add(2, 3) == 5\nprint('ok')"))
    assert result.metadata["executed"] is True
    assert result.metadata["sandbox_verified"] is True
    assert result.metadata["has_assertions"] is True
    assert result.confidence == 0.9
    assert "PASSED" in result.answer
    assert "ok" in result.answer


def test_passing_code_without_asserts_scores_lower(sandbox_on):
    result = _run(_fenced("x = 1 + 1"))
    assert result.metadata["sandbox_verified"] is True
    assert result.confidence == 0.7


def test_failing_code_reports_traceback(sandbox_on):
    result = _run(_fenced("raise ValueError('broken')"))
    assert result.metadata["sandbox_verified"] is False
    assert result.metadata["exit_code"] == 1
    assert result.confidence == 0.2
    assert "ValueError: broken" in result.answer


def test_timeout_is_enforced(sandbox_on, monkeypatch):
    monkeypatch.setattr(settings, "SANDBOX_TIMEOUT_SECONDS", 1.0)
    result = _run(_fenced("while True:\n    pass"))
    assert result.metadata["timed_out"] is True
    assert result.metadata["sandbox_verified"] is False
    assert "TIMED OUT" in result.answer


def test_secrets_are_not_passed_to_the_child(sandbox_on, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
    result = _run(_fenced("import os\nprint(os.environ.get('GEMINI_API_KEY', 'absent'))"))
    assert "absent" in result.answer
    assert "should-not-leak" not in result.answer


def test_runs_in_a_temporary_directory(sandbox_on):
    result = _run(_fenced("import os\nprint(os.getcwd())"))
    assert os.getcwd() not in result.answer
    assert "aethermesh-sandbox-" in result.answer


def test_no_code_is_not_run(sandbox_on):
    result = _run("OUTPUT:\nA prose report with no code.\n")
    assert result.metadata["executed"] is False
    assert result.metadata["not_run_reason"] == "no_code"


def test_extract_python_prefers_tagged_blocks_and_skips_non_python():
    text = "```bash\npip install x\n```\n```python\nprint(1)\n```\n```\nprint(2)\n```"
    assert extract_python(text) == "print(1)"
    # Untagged blocks only when nothing is tagged, and only if they compile.
    assert extract_python("```\nprint(2)\n```\n```\nnot python {\n```") == "print(2)"


def test_reviewer_sees_sandbox_output():
    class FakeGemini:
        has_api_key = True
        prompts: list[str] = []

        def generate(self, prompt, **_kw):
            self.prompts.append(prompt)
            return "VERDICT: REQUEST_CHANGES\nISSUES:\n- Raises ValueError\nSUGGESTIONS:\n- Fix\nCONFIDENCE: 0.8\n"

    gemini = FakeGemini()
    node = WorkflowNode(
        name="Reviewer",
        agent_type="reviewer",
        metadata={
            "task": "t",
            "artifact": "code",
            "shared_context": {"sandbox_runner": "EXECUTION_RESULT: FAILED (exit code 1)"},
        },
    )
    ReviewerAgent(gemini).run(node)
    assert "EXECUTION_RESULT: FAILED" in gemini.prompts[0]
