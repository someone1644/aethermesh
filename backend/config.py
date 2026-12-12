from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "AetherMesh Runtime"
    VERSION: str = "1.0.0"
    DEBUG: bool = True
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    GEMINI_API_KEY: str = Field(default="")
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_AGENT_DELAY_SECONDS: float = 2.0
    GEMINI_RATE_LIMIT_COOLDOWN_SECONDS: float = 60.0
    # Per-request timeout for Gemini calls, so a hung request cannot stall
    # a run (and its worker thread) forever.
    GEMINI_TIMEOUT_SECONDS: float = 60.0

    # Sandbox runner: executes the coder's Python in a subprocess. This is
    # NOT a security boundary (the code can still use the network and the
    # file system as this user), so it is off unless explicitly enabled.
    SANDBOX_EXECUTION_ENABLED: bool = False
    SANDBOX_TIMEOUT_SECONDS: float = 10.0
    SANDBOX_MAX_OUTPUT_CHARS: int = 4000

    # Human-in-the-loop: live runs (/execute/start) pause for a human
    # before applying a policy mutation with at least this priority
    # (MissingRepo = 3, ExecutionTimeout = 4). 0 disables approval.
    APPROVAL_MIN_PRIORITY: int = 3
    # How long a paused run waits; on timeout the mutation is rejected and
    # the run continues without it.
    APPROVAL_TIMEOUT_SECONDS: float = 300.0

    # Reference-repository search on GitHub (public search API, no key
    # needed). Sends search keywords taken from the task to GitHub. A token
    # raises the rate limit from 10 to 30 searches a minute.
    REPO_SEARCH_ENABLED: bool = True
    GITHUB_TOKEN: str = ""
    REPO_SEARCH_TIMEOUT_SECONDS: float = 8.0

    # SQLite file for run history. Empty means backend/aethermesh.db.
    DATABASE_PATH: str = ""

    # How many finished runs to keep in memory for the live endpoints;
    # older ones are still served from SQLite.
    MAX_IN_MEMORY_RUNS: int = 50

    # --- TEMPORARY DEBUG HOOK — REMOVE BEFORE DEMO ---
    # Forces specific recovery-policy scenarios to occur on every run, for
    # manually verifying the frontend against paths that don't occur
    # naturally in local (no-Gemini-key) fallback mode.
    # Supported values: "" (off, default), "missing_repo", "timeout".
    DEBUG_FORCE_SCENARIO: str = ""

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
