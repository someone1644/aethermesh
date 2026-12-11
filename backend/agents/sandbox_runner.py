from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from agents.base_agent import BaseAgent
from config import settings
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)

# Any fenced block; the language tag (possibly empty) is captured so that
# e.g. a ```bash fence is consumed as a block instead of mispairing fences.
_CODE_BLOCK = re.compile(r"```[ \t]*([\w+#.-]*)[^\n]*\n(.*?)```", re.DOTALL)
_PYTHON_TAGS = {"python", "py", "python3"}

# Environment variables passed to the child process. Everything else, in
# particular GEMINI_API_KEY and any other secrets, is withheld.
_SAFE_ENV_KEYS = ("PATH", "SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "LANG", "LC_ALL")


@dataclass
class ExecutionResult:
    exit_code: Optional[int]
    stdout: str
    stderr: str
    duration: float
    timed_out: bool

    @property
    def passed(self) -> bool:
        return not self.timed_out and self.exit_code == 0


def extract_python(text: str) -> str:
    """Python from fenced code blocks tagged python/py/python3.

    Untagged blocks are used only when there are no tagged ones, and only
    if they compile, so shell snippets or JSON are not run as Python.
    """
    tagged, untagged = [], []
    for lang, body in _CODE_BLOCK.findall(text or ""):
        lang = lang.lower()
        if lang in _PYTHON_TAGS:
            tagged.append(body.strip("\n"))
        elif not lang:
            untagged.append(body.strip("\n"))
    if tagged:
        return "\n\n".join(tagged)
    compilable = []
    for body in untagged:
        try:
            compile(body, "<block>", "exec")
        except SyntaxError:
            continue
        compilable.append(body)
    return "\n\n".join(compilable)


def _limit_resources() -> None:  # pragma: no cover - POSIX only
    """Best-effort CPU/memory caps for the child process on POSIX."""
    import resource

    cpu = max(1, int(settings.SANDBOX_TIMEOUT_SECONDS) + 1)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    memory = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))


def run_python(code: str, *, timeout: float) -> ExecutionResult:
    """Run *code* in a fresh Python process, isolated as far as a plain
    subprocess allows: isolated mode (-I: no user site-packages, no
    PYTHON* env vars, script dir not on sys.path), an empty temporary
    working directory, a stripped environment and a hard timeout."""
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
    env["PYTHONIOENCODING"] = "utf-8"

    with tempfile.TemporaryDirectory(prefix="aethermesh-sandbox-") as workdir:
        script = Path(workdir) / "main.py"
        script.write_text(code, encoding="utf-8")
        start = time.monotonic()
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "-I", str(script)],
                cwd=workdir,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                preexec_fn=_limit_resources if os.name == "posix" else None,
            )
        except subprocess.TimeoutExpired as exc:
            return ExecutionResult(
                exit_code=None,
                stdout=_as_text(exc.stdout),
                stderr=_as_text(exc.stderr),
                duration=time.monotonic() - start,
                timed_out=True,
            )
        return ExecutionResult(
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            duration=time.monotonic() - start,
            timed_out=False,
        )


def _as_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 20].rstrip() + "\n... (truncated)"


class SandboxRunnerAgent(BaseAgent):
    """Executes the Python in the coder's output and reports whether it ran.

    It only proves the code runs without raising; behaviour is checked only
    as far as the code's own asserts/tests go. Disabled unless
    SANDBOX_EXECUTION_ENABLED is set, because a subprocess is not a real
    security boundary for model-generated code.
    """

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("sandbox_runner", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        shared = node.metadata.get("shared_context", {})
        code = extract_python(shared.get("coder", ""))

        if not settings.SANDBOX_EXECUTION_ENABLED:
            return self._not_run(
                node,
                "Sandbox execution is disabled (set SANDBOX_EXECUTION_ENABLED=true to enable).",
                reason="disabled",
            )
        if not code.strip():
            return self._not_run(node, "No Python code block found in the coder's output.", reason="no_code")

        timeout = max(1.0, settings.SANDBOX_TIMEOUT_SECONDS)
        try:
            result = run_python(code, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            logger.warning("SandboxRunnerAgent could not start Python: %s", exc)
            return self._not_run(node, f"Could not start the sandbox: {exc}", reason="error")

        limit = max(200, settings.SANDBOX_MAX_OUTPUT_CHARS)
        has_asserts = bool(re.search(r"^\s*assert\b|unittest|pytest", code, re.MULTILINE))
        if result.timed_out:
            status, confidence = f"TIMED OUT after {timeout:.0f}s", 0.2
        elif result.passed:
            status = "PASSED (exit code 0)"
            # Running cleanly says more when the code checks itself.
            confidence = 0.9 if has_asserts else 0.7
        else:
            status, confidence = f"FAILED (exit code {result.exit_code})", 0.2

        scope = (
            "The code ran its own assertions/tests."
            if has_asserts
            else "The code contains no assertions, so this only shows it runs without raising."
        )
        raw = (
            "ARTIFACT_TYPE: sandbox_verification\n"
            f"EXECUTION_RESULT: {status}\n"
            f"DURATION: {result.duration:.2f}s\n"
            f"STDOUT:\n{_clip(result.stdout, limit) or '(empty)'}\n"
            f"STDERR:\n{_clip(result.stderr, limit) or '(empty)'}\n"
            f"EXPLANATION: Executed the coder's Python in a subprocess. {scope}\n"
            f"CONFIDENCE: {confidence:.2f}"
        )
        return AgentResult(
            answer=raw,
            confidence=confidence,
            metadata={
                "agent_type": "sandbox_runner",
                "node_id": node.id,
                "executed": True,
                "sandbox_verified": result.passed,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "has_assertions": has_asserts,
                "duration": round(result.duration, 3),
            },
        )

    @staticmethod
    def _not_run(node: WorkflowNode, message: str, *, reason: str) -> AgentResult:
        raw = (
            "ARTIFACT_TYPE: sandbox_verification\n"
            "EXECUTION_RESULT: NOT RUN\n"
            f"EXPLANATION: {message}\n"
            "CONFIDENCE: 0.00"
        )
        return AgentResult(
            answer=raw,
            confidence=0.0,
            metadata={
                "agent_type": "sandbox_runner",
                "node_id": node.id,
                "executed": False,
                "sandbox_verified": False,
                "not_run_reason": reason,
                # Nothing was verified, so this result carries no signal for
                # the run's confidence (same treatment as a placeholder).
                "simulated": True,
            },
        )
