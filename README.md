# AetherMesh: an adaptive runtime for multi-agent AI

> **Ctrl Alt Defeat** | Hackathon entry
> **Team:** Advaith Suriyanarayanan · K V Lokesh Kumar · Viswa Danuskka · Sinduja U V

---

## What it is

When several AI agents work on a task one after another, a single weak step can quietly spoil everything after it. One agent guesses instead of researching, the next builds on the guess, and the final answer looks confident but is wrong.

AetherMesh runs agents as a workflow and keeps an eye on them while they work. After every step it checks the run against a set of rules, such as "is confidence too low?" or "did we find enough sources?". When a rule fires, it changes the workflow on the fly. Usually that means adding an extra step, such as more research, right where it's needed. Bigger changes can wait for a person to approve them.

You can watch all of this live in the browser. Every run is saved, so you can replay it step by step later.

---

## How a run works

1. **You describe a task** in plain English, for example "Detect SQL injection in our Express API".
2. **A workflow is planned.** With a Gemini key, Gemini picks the agents and their order. Without one, a built-in planner picks them from keywords in the task.
3. **Agents run one at a time.** Each one sees the task and the output of the agents before it.
4. **After each step, the policies are checked.** If one fires, the workflow is changed before the next step runs.
5. **The run finishes** with a final answer, a confidence score, and a full event log.

```mermaid
graph TD
    subgraph Client["Frontend (React, Vite, Tailwind)"]
        UI[Prompt page] -->|POST /execute/start| API
        Run[Live Run page] <-->|SSE /execute/id/stream| API
        Past[Past Runs and Replay] -->|GET /history, /replay/id| API
        HITL[Approval banner] -->|POST /execute/id/approve| API
    end

    subgraph Backend["Backend (FastAPI, Python)"]
        API[API routes] --> WG[Workflow generator]
        WG --> RE[Runtime engine]
        RE --> AR[Agent registry]
        RE --> PE[Policy engine]
        PE -->|a policy fired| DE[Decision engine]
        DE -->|needs approval?| AG[Approval gate]
        DE --> ME[Mutation engine]
        ME -->|updated workflow| RE
        RE --> EL[Event logger]
        EL --> DB[(SQLite)]
    end
```

---

## The agents

| Agent | What it does |
|---|---|
| **Planner** | Breaks the task down and decides what kind of output is needed. |
| **Researcher** | Gathers background using Google Search (through Gemini) and, for coding tasks, looks for related public repositories on GitHub. It lists every page and repository it used, and the source count is exactly that list, never a guess. |
| **Coder** | Writes the code or main deliverable. |
| **Sandbox runner** | Actually runs the coder's Python and reports whether it passed. Off by default; see below. |
| **Security auditor** | Looks for security problems in the code (injection, secrets, auth, OWASP Top 10), each with a severity and a fix. Runs after the coder so it audits real code. |
| **Optimizer** | Suggests faster or leaner versions of the code that behave the same, explaining the gain in terms of complexity. Also runs after the coder. |
| **Debugger** | Explains why code failed, using the real sandbox output when there is some, and proposes a patch. |
| **Analyst** | Compares the options for a task, weighs the risks, and recommends one. |
| **Reviewer** | Reviews the deliverable and gives a verdict: approve, request changes, or reject. |
| **Evaluator** | Scores the final result, which sets the run's confidence. |
| **Summarizer**, **Critic** | Condense the result, or challenge its assumptions. |

### Running without a Gemini key

Everything still runs without a key. Each agent falls back to a simple local version, and the app is honest about that:

- The **analyst, optimizer, debugger and security auditor** return a clearly labelled placeholder. Placeholders report zero confidence and don't count toward the run's score.
- The **evaluator** reports "unscored" instead of making up a number.
- The **researcher** can't search the web, so it only counts GitHub repositories it found (for coding tasks). The low-sources rule therefore fires on most offline runs. This is expected.

An offline run is good for trying out the interface and the runtime. It won't give you real answers.

---

## Policies: how the workflow adapts

After every step, these rules are checked. When more than one fires, the one with the highest priority wins.

| Policy | Fires when | What it does | Priority |
|---|---|---|---|
| Low confidence | Run confidence drops below 0.4 | Adds a research step | 2 |
| Contradiction | The contradiction score goes above 0.6 | Adds a re-evaluation step | 2 |
| Missing repository | A coding task's GitHub search found no related repositories | Adds a broader repository search | 3 |
| Low sources | The researcher retrieved fewer than 3 sources | Adds a research step | 1 |
| Execution timeout | The run has taken longer than 120 seconds | Skips every step that hasn't started | 4 |

Any added step goes directly after the step that triggered it, so it runs next. Steps that were already planned move along to make room. The diagram on the Run page redraws to match.

### How confidence is worked out

Confidence is meant to reflect real evidence, not how sure the agents say they are:

- When the evaluator gives a score, that score becomes the run's confidence. Otherwise, confidence follows the weakest recent result, so one poor step isn't hidden by strong earlier ones.
- Hard evidence sets a ceiling. If the code failed or timed out in the sandbox, confidence can't go above 0.3. A reviewer **reject** also caps it at 0.3, and **request changes** caps it at 0.6. Even a confident evaluator can't lift the run above these limits.

### Where sources come from

The researcher only counts what it actually retrieved:

- **Web pages:** with a Gemini key, the researcher uses Gemini's Google Search grounding, and every page Gemini read is listed with its link. If grounding isn't available for your key or model, the researcher still answers but counts no web sources.
- **Repositories:** when the planner says the task involves code, the researcher searches GitHub for related public repositories using a few keywords from the task. This needs no key. If the search can't run (it's turned off, offline, or rate-limited), the app doesn't claim a repository is missing.

Note that the repository search sends those keywords to GitHub, and grounding sends the research prompt to Google Search. Set `REPO_SEARCH_ENABLED=false` to turn the GitHub search off.

---

## Human approval

For live runs started from the browser, important changes wait for a person. By default these are the missing-repository search and the timeout skip, which are the changes with priority 3 or higher.

When that happens, the run pauses and the Run page shows what the policy wants to do, with three choices:

- **Approve:** make the change and carry on.
- **Reject:** carry on without it. The same policy won't ask again during this run.
- **Abort run:** skip everything that's left and end the run as failed. You can also abort a run at any time while it's running.

If nobody answers within 5 minutes, the change is rejected and the run continues. Time spent waiting doesn't count toward the timeout.

To turn approval off, set `APPROVAL_MIN_PRIORITY=0`. The older `POST /execute` endpoint runs everything in one request, so it never pauses.

---

## The code sandbox

When it's turned on, the sandbox runner takes the Python code from the coder's answer and runs it with a time limit. It runs in a separate Python process, in an empty temporary folder, with no API keys or other secrets passed in. The result (passed, failed or timed out, plus the output) goes to the reviewer and feeds into the confidence ceiling.

**It's off by default, and for good reason.** A separate process is not a real security boundary. The code can still use the network and read files your user account can read. Only turn it on (`SANDBOX_EXECUTION_ENABLED=true`) on a machine where you're comfortable running code an AI wrote. For anything public-facing, run it inside a container or VM instead.

---

## Getting started

You'll need **Python 3.10 or newer** and **Node.js 18 or newer** with npm.

### Backend

```bash
cd backend
python -m venv venv
source venv/bin/activate        # On Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Open `backend/.env` and add your Gemini key. You can leave it out to run offline.

```env
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-2.5-flash
```

Start the server:

```bash
python -m uvicorn app:app --reload --port 8000
```

The API is now at `http://localhost:8000`, and `http://localhost:8000/health` should answer.

### Frontend

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173` in your browser.

### Settings

All settings live in `backend/.env`. The useful ones:

| Setting | Default | What it controls |
|---|---|---|
| `GEMINI_API_KEY` | empty | Your Gemini key. Leave empty to run offline. |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Which Gemini model to use. |
| `GEMINI_AGENT_DELAY_SECONDS` | `2` | Pause between Gemini calls, to stay under the free-tier rate limit. |
| `GEMINI_TIMEOUT_SECONDS` | `60` | How long to wait for one Gemini reply. |
| `SANDBOX_EXECUTION_ENABLED` | `false` | Whether to actually run generated code. |
| `SANDBOX_TIMEOUT_SECONDS` | `10` | Time limit for each sandbox run. |
| `APPROVAL_MIN_PRIORITY` | `3` | Lowest policy priority that needs approval. `0` turns approval off. |
| `APPROVAL_TIMEOUT_SECONDS` | `300` | How long to wait for an approval answer. |
| `REPO_SEARCH_ENABLED` | `true` | Whether the researcher searches GitHub for related repositories. |
| `GITHUB_TOKEN` | empty | Optional. Raises GitHub's search limit from 10 to 30 a minute. |
| `DATABASE_PATH` | `backend/aethermesh.db` | Where run history is stored. |

---

## Tests and CI

Backend tests never call Gemini and use a throwaway database, so they're safe to run any time:

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

For the frontend, `npm run lint` and `npm run build` are the checks.

GitHub Actions runs all of these on every pull request and every push to `main`.

---

## Try these prompts

Paste any of these into the Prompt page:

1. `Scan AWS Terraform infrastructure definitions for open S3 buckets and exposed IAM keys`
2. `Audit a Golang gRPC microservice for unhandled goroutine leaks and race conditions`
3. `Detect SQL injection vulnerabilities in legacy Express API endpoints`
4. `Write a python function to reverse a linked list`. With the sandbox on, you'll see the code actually run.

---

## Pages in the app

- **Dashboard:** overview.
- **Prompt:** start a run.
- **Run:** the live view: workflow diagram, confidence, event log, approval banner, and result.
- **Past runs:** every saved run.
- **Replay:** step through a saved run.
- **Policy, Logs, Timeline:** policy decisions, raw events, and a timeline of the run.
- **About:** about the project.

---

## Team: Ctrl Alt Defeat

- Advaith Suriyanarayanan
- K V Lokesh Kumar
- Viswa Danuskka
- Sinduja U V
