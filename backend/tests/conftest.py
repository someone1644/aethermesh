"""Shared test setup.

Runs before any test module imports the app, so the settings below are in
place when config.settings is first built:
  - no Gemini key: tests never call the real API, even if backend/.env has
    a key, and always exercise the deterministic local agents;
  - no per-agent pacing delay;
  - no forced debug scenario;
  - no GitHub repository search (no network);
  - a throwaway SQLite file instead of the developer's backend/aethermesh.db.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP_DIR = tempfile.mkdtemp(prefix="aethermesh-tests-")

os.environ["GEMINI_API_KEY"] = ""
os.environ["GEMINI_AGENT_DELAY_SECONDS"] = "0"
os.environ["DEBUG_FORCE_SCENARIO"] = ""
# Tests must never reach the network.
os.environ["REPO_SEARCH_ENABLED"] = "false"
os.environ["DATABASE_PATH"] = str(Path(_TMP_DIR) / "test.db")
