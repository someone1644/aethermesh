# 🕸️ AetherMesh — Adaptive Multi-Agent AI Runtime Kernel

> **Ctrl Alt Defeat** | Hackathon Entry  
> **Team Members:** Advaith Suriyanarayanan · K V Lokesh Kumar · Viswa Danuskka · Sinduja U V

---

## 💡 What is AetherMesh?

**AetherMesh** is an **adaptive multi-agent execution kernel** that solves the biggest vulnerability in multi-agent AI systems: **brittleness and unmonitored failure compounding**.

When traditional AI agent pipelines run, a single hallucination, low-confidence output, or missing repository resource can cause the entire system to fail silently. 

AetherMesh acts as a **runtime operating system for AI agents**:
* 🔍 **Monitors** multi-agent execution in real time via Server-Sent Events (SSE).
* 🛡️ **Evaluates Safety Policies** after every agent step (low confidence, contradiction detection, missing resources, low sources, execution timeouts).
* ↻ **Dynamically Mutates DAG Workflows** live during execution (node additions, substitutions, or deletions).
* 🛑 **Human-in-the-Loop (HITL) Controls**: Suspends high-risk graph mutations for human operator approval (`[Approve Mutation]`, `[Abort Run]`).
* 💾 **Frame-by-Frame Execution Replay**: Persists all runs in SQLite (`aethermesh.db`), allowing any past run to be replayed step-by-step.

---

## 🏗️ System Architecture

```mermaid
graph TD
    subgraph Client["Frontend Cockpit (React / Vite / Tailwind)"]
        UI[Dashboard / Prompt Input] -->|POST /execute/start| API
        Run[Live Run View] <==>|SSE /execute/id/stream| API
        Past[Past Runs / Replay] -->|GET /history & /replay/id| API
        HITL[HITL Approval Modal] -->|POST /execute/id/approve| API
    end

    subgraph Kernel["Backend Execution Engine (FastAPI / Python)"]
        API[API Router] --> WG[WorkflowGenerator - Gemini]
        WG --> RE[RuntimeEngine Execution Loop]
        RE --> AR[AgentRegistry]
        
        subgraph Agents["Specialized Agent Swarm"]
            AR --> PA[PlannerAgent]
            AR --> RA[ResearcherAgent]
            AR --> CA[CoderAgent]
            AR --> SA[SecurityAuditorAgent]
            AR --> OA[OptimizerAgent]
            AR --> DA[DebuggerAgent]
            AR --> SR[SandboxRunnerAgent]
            AR --> RV[ReviewerAgent]
            AR --> EA[EvaluatorAgent]
        end

        RE --> PE[PolicyEngine Evaluation]
        PE -->|Policy Triggered| DE[DecisionEngine & Priority]
        DE --> ME[MutationEngine DAG Mutation]
        ME -->|Graph Update| RE
        RE --> EL[EventLogger]
        EL --> DB[(SQLite DB - aethermesh.db)]
    end
```

---

## ✨ Key Features

### 1. 🧠 Dynamic Workflow Planning
Powered by **Google Gemini**, the `WorkflowGenerator` analyzes plain-text task prompts, classifies the domain (`cybersecurity`, `performance`, `web development`), and constructs an ordered DAG workflow.

### 2. 🛡️ Policy Engine & Self-Healing Mutations
After each agent finishes, the `PolicyEngine` evaluates safety rules:
* **Low Confidence Policy:** Adds an extra research step when run confidence drops below 0.4.
* **Contradiction Policy:** Adds a re-evaluation step when the contradiction score exceeds 0.6.
* **Missing Repository Policy:** Adds a repository-search step when no repository was found.
* **Low Sources Policy:** Adds a research step when fewer than 3 sources were found.
* **Execution Timeout Policy:** Once a run exceeds its time budget (120s by default), skips every step that has not started yet.

Each added step is spliced in directly after the step that triggered it, so it runs next. Without a Gemini key (or when Gemini fails), the specialist agents below fall back to simulated placeholders, which report 0 confidence and are left out of the run's confidence, and they never replace the run's final output.

### 3. 🤖 Specialized Domain Agent Swarm
* 🛠️ **`DebuggerAgent`**: Diagnoses the root cause of failures (using real sandbox output when available) and proposes a patch. It does not apply the patch.
* 🔒 **`SecurityAuditorAgent`**: Reviews the code or design for security problems (OWASP Top 10, secrets, injection) with severities and fixes. It runs no scanners.
* ⚡ **`OptimizerAgent`**: Proposes behaviour-preserving optimizations with complexity reasoning. It runs no benchmarks.
* 📊 **`AnalystAgent`**: Compares options, trade-offs and risks for the task and recommends one.
* 🧪 **`SandboxRunnerAgent`**: Runs the Python from the coder's output in a subprocess (isolated mode, empty temp directory, no secrets in its environment, hard timeout) and reports pass/fail with stdout/stderr; the reviewer sees the result. **Off by default:** set `SANDBOX_EXECUTION_ENABLED=true` in `backend/.env`. A subprocess is not a security boundary, since the code can still reach the network and your files, so only enable it on a machine where you accept running model-generated code.
* 📝 **`PlannerAgent`**, **`ResearcherAgent`**, **`CoderAgent`**, **`ReviewerAgent`**, **`EvaluatorAgent`**.

### 4. 🛑 Human-in-the-Loop (HITL) Interventions
In live runs (started from the UI via `POST /execute/start`), a policy decision with priority `APPROVAL_MIN_PRIORITY` or higher (default 3: the missing-repository search and the timeout skip) **pauses the run** before the change is applied. The run's status becomes `paused_for_approval`, and the Run page shows what the policy proposes, with three buttons:
* **Approve:** apply the change and continue.
* **Reject:** continue without it; that policy is not asked again in this run.
* **Abort Run:** skip all remaining steps and end the run as failed. Abort also works while a run is not paused.

If nobody answers within `APPROVAL_TIMEOUT_SECONDS` (default 300), the change is rejected and the run continues. Time spent waiting does not count toward the execution timeout. The synchronous `POST /execute` endpoint never pauses. Set `APPROVAL_MIN_PRIORITY=0` to turn approval off.

API: `POST /execute/{id}/approve?action=approve|reject|abort`.

### 5. 💾 Replayable Audit Trails & SQLite Persistence
Every execution state, confidence metric, and event log is persisted to SQLite (`aethermesh.db`). Navigate to **Past Runs** (`/runs`) or **Replay** (`/replay`) to inspect any past run frame-by-frame.

---

## 🚀 Quick Start Guide

### Prerequisites
* **Python 3.10+**
* **Node.js 18+** & **npm**

---

### 1. Backend Setup

```bash
# Navigate to backend directory
cd backend

# Create and activate virtual environment (optional)
python -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Configure Gemini API Key in .env
cp .env.example .env
```

Edit `backend/.env` and insert your Gemini API Key:
```env
GEMINI_API_KEY=your_actual_gemini_api_key_here
GEMINI_MODEL=gemini-2.5-flash
```

Run the backend tests (they never call Gemini and use a temporary database):
```bash
pip install -r requirements-dev.txt
python -m pytest
```

Start the FastAPI backend server:
```bash
python -m uvicorn app:app --reload --port 8000
```
> The API server will be available at `http://localhost:8000`. Health check: `http://localhost:8000/health`.

---

### 2. Frontend Setup

In a new terminal window:

```bash
# Navigate to frontend directory
cd frontend

# Install dependencies
npm install

# Start Vite development server
npm run dev
```
> The frontend application will be live at `http://localhost:5173`.

---

## 🧪 Sample Prompts to Test

Try entering these prompts in the UI prompt input box (`http://localhost:5173/prompt`):

1. **Security Infrastructure Audit:**
   > `Scan AWS Terraform infrastructure definitions for open S3 buckets and exposed IAM keys`
2. **Concurrency & Memory Leak Debugging:**
   > `Audit a Golang gRPC microservice for unhandled goroutine leaks and race conditions`
3. **Vulnerability Detection:**
   > `Detect SQL injection vulnerabilities in legacy Express API endpoints`
4. **CI/CD Self-Healing Test:**
   > `Diagnose the failing checkout-service CI pipeline and ship a fix`

---

## 👥 Team — Ctrl Alt Defeat

* **Advaith Suriyanarayanan**
* **K V Lokesh Kumar**
* **Viswa Danuskka**
* **Sinduja U V**
