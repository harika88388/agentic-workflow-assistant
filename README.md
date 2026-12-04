# Agentic Workflow Assistant

## Project Overview

Agentic Workflow Assistant is a web app for working with Gmail and Google Calendar through conversation. It replaces tasks that normally involve several screens—searching for an email, reading it for meeting details, or locating and moving an event—with a natural-language request and, when necessary, a short exchange to fill in missing details. The assistant can use earlier results in the same conversation instead of asking the user to repeat them.

The backend identifies the service and intent, fills in details from the conversation, and calls the appropriate Gmail or Calendar tools through MCP. Looking up information and changing it are separate steps: the assistant can read data to answer a question or prepare an action, but it shows the proposed change and waits for approval before sending mail, saving a draft, or modifying an event.

## Key Features

- **Gmail:** Search and read messages, answer questions using retrieved email content, summarize messages, and propose sending, replying to, or drafting email.
- **Google Calendar:** List events on the primary calendar, check availability, and propose creating, rescheduling, or canceling events.
- **Multi-turn conversations:** Identify the service and intent, ask for missing information or help picking between matches, and resolve references such as “the latest one” or “that meeting” within the current conversation.
- **Approval and execution history:** Preview proposed writes, approve or reject them, and see the recorded outcome. The chat UI streams progress and can look up a saved result if the connection drops.
- **Account access:** Sign in and grant service access with Google OAuth; authenticate application requests with a JWT. Google access and refresh tokens are encrypted at rest.

## Technology Stack

| Technology | Role |
| --- | --- |
| Python 3.12, FastAPI, Uvicorn | Run the backend HTTP API, including authentication, chat streaming, and approval endpoints. |
| LangGraph | Orchestrates one chat turn as a stateful graph with conditional routing and a bounded tool loop. |
| Pydantic and Pydantic Settings | Define structured request and intent schemas and validate configuration. |
| MCP Python SDK | Discovers and invokes typed tools exposed by the Gmail and Calendar MCP servers. |
| OpenRouter and Gemini | Supply models for intent recognition, summarization, and task assistance. The default routing uses OpenRouter with DeepSeek; Gemini and per-role overrides are supported. |
| PostgreSQL, SQLAlchemy, Alembic | Store application state, map it to Python models, and manage schema migrations. |
| PyJWT and cryptography | Sign and verify application JWTs and encrypt stored Google tokens with Fernet. |
| React and Vite | Build the chat, approval, and execution-history UI; Vitest and React Testing Library test it. |

## Architecture

![Agentic Workflow Assistant UML Component Diagram](docs/architecture.svg)

- **Request and routing.** React/Vite sends a chat request to FastAPI. The chat service prepares the turn and invokes LangGraph, which runs the understanding agents before dispatching to a Gmail or Calendar operation agent.
- **Models and tools.** Agents use OpenRouter or Gemini for language tasks. When an operation agent requests Google data, the graph calls the MCP gateway. The Gmail and Calendar MCP servers delegate to integration services and REST clients, which use the authenticated user's Google credentials to call the Google APIs.
- **Approval and persistence.** The graph saves proposed writes without running them. A separate approval request lets the execution service call the gateway; rejection does not call Google. SQLAlchemy persists accounts and encrypted Google credentials, conversation context, approval outcomes, and run history in PostgreSQL.

[PlantUML source](docs/architecture.puml)

## How the Application Works

A chat turn begins in the API with a conversation ownership check. [`chat_service.py`](backend/app/workflows/chat_service.py) saves the user message, starts the execution history record, and invokes the graph. In [`state.py`](backend/app/workflows/state.py), `WorkflowState` carries the turn's evolving data (intent, normalized request, tool results, outcome, and trace); `WorkflowDeps` supplies runtime dependencies (DB session, user, timezone, agents, LLM router, gateway, and progress callback).

| [Graph node](backend/app/workflows/graph.py) | Responsibility and routing |
| --- | --- |
| `load_context` | Loads recent prior messages, structured memory, and pending clarification. Starts every turn; continues to `understand_request` or goes to `generate_response` on error. |
| `understand_request` | Chooses a service hint and recognizes an intent and its entities. Continues to `prepare_request` or goes to `generate_response` on error. |
| `prepare_request` | Resolves context, reconciles the service, and validates required fields. A ready Gmail or Calendar request goes to `run_operation`; an error, clarification, or abandoned request goes to `generate_response`. |
| `run_operation` | Calls the operation agent for the intent. Requested tools go to `mcp_tools`; a proposal goes to `request_approval`; other outcomes and errors go to `generate_response`. |
| `mcp_tools` | Calls tools through the gateway and stores results by key. Loops to `run_operation` on success or goes to `generate_response` on error. |
| `request_approval` | Saves the proposed write without calling its tool, then goes to `generate_response`. |
| `generate_response` | Formats the result, clarification, approval preview, or failure without a separate model call. Continues to `persist_turn`. |
| `persist_turn` | Saves the reply and metadata, updates memory/pending clarification, and ends the graph. The chat service then finalizes the run record. |

### Agents and shared constants

- **Understanding agents:** `service_selector.py` scores weighted Gmail/Calendar regex signals, falls back to a pending service when there is no clear winner, and reconciles that hint with the recognized intent. `intent_agent.py` handles certain explicit email reads directly and otherwise uses the model to extract a typed intent. `context_agent.py` resolves references, relative dates in the user's timezone, and follow-ups using saved context. Providing a missing time for “Move my meeting with Rahul” starts a new turn; it isn't approval.
- **Operation agents:** `gmail_agents.py` searches, reads, and summarizes mail; it proposes sending, replying, and drafting. `calendar_agents.py` lists events and availability and proposes creating, moving, or canceling events. A lookup can ask the user to choose between candidates.
- **Agent-tool loop:** `AgentContext` gives `step()` the validated entities, message, memory, timezone, and prior tool results. `AgentOutcome` carries tool requests, a proposal, a clarification, a result, or an error. The graph, not the model, dispatches tools and feeds results back to the agent. It caps tool-call rounds at eight and fails if the loop reaches that limit.
- **Shared configuration:** [`constants.py`](backend/app/constants.py) defines intent sets and write subsets, intent-to-service mapping, aliases, requirements, clarification questions, and the weighted keyword patterns and thresholds (`MIN_SCORE`, `MARGIN`). Regex compilation, scoring, and service decisions stay in `service_selector.py`; [`schemas/intent.py`](backend/app/schemas/intent.py) applies the shared requirements.

### LLM routing and structured output

- [`LLMRouter`](backend/app/services/llm/router.py) selects OpenRouter or Gemini and a model by role: `intent`, `summarization`, `email_understanding`, or `task_automation`. Roles inherit the default model unless overridden; summarization and email understanding share the summary override. Agents define prompts and render them with `services/llm/prompts.py`.
- `complete_structured()` extracts JSON and validates it with Pydantic. It sends validation feedback for up to three total attempts. Provider transport retries for transient failures are separate and subject to the per-turn LLM budget. There is no automatic provider failover: unusable intent output asks for clarification, unusable composition can fall back to the user's wording, and email search can list matches when analysis is unavailable.
- The router records provider, model, role, duration, success/error, and token counts when returned by the provider. Turn metrics are stored in execution history.

## MCP Integration and Approval Flow

The request-scoped MCP gateway connects to a server only when it is needed. It uses `tools/list` to discover available tools and caches their names and input schemas for that connection. Before invoking `tools/call`, the gateway checks that the server is configured and that the tool was discovered. The MCP server validates arguments against its typed tool definitions and delegates to the Gmail or Calendar integration. The gateway reports tool, protocol, or transport failures to the caller rather than treating them as successful results.

- The **Gmail MCP server** exposes message search, message and thread retrieval, and write tools for sending, replying, or creating a draft. Email summarization happens in the assistant, not in the MCP server.
- The **Calendar MCP server** exposes event lookup and listing, free/busy checks, and tools that create, update, or delete events on the user's primary calendar.

The default `stdio` transport starts a subprocess for each server used, bound to the authenticated user's application ID. The optional `inprocess` transport uses the same servers and MCP protocol over an in-memory connection. In either mode, the server checks that the user has connected the requested service and uses that user's stored Google credentials. Tokens do not travel in MCP messages.

The integration services handle Gmail MIME and threading, Calendar timezones and event matching, and write verification. Their REST clients use `GoogleHTTP` to attach bearer tokens and map Google failures to typed errors. Idempotent calls can retry on rate limits, transient server errors, and network failures; non-idempotent sends are not retried after ambiguous failures such as timeouts.

1. **Propose.** Agents can look up email or event details without approval. Sending or replying to mail, creating a draft, or creating, moving, or canceling an event requires a persisted proposal with the intended action and its parameters.
2. **Decide.** The React UI shows a preview and Approve/Reject controls. The API checks that the action belongs to the authenticated user and is still awaiting approval. Rejection records the decision without calling Google.
3. **Execute and record.** Approval is a separate API request, not a resumed chat turn. After checking the Google connection, the endpoint opens the user's MCP gateway. `workflow_service.execute` marks the action as running and calls the gateway directly with the saved parameters (for example, a reschedule uses Calendar's `update_event`). The API saves the result or error, adds an outcome message to the conversation, and updates the originating run when one is linked.
4. **Avoid duplicate effects and verify.** Proposals are keyed per user for reuse; event creation derives a stable Google event ID from the workflow ID. Gmail checks the sent label, reply thread, or draft existence and reports when it cannot verify the result. Calendar re-reads creates and moves and checks that cancellations are gone or marked canceled.

### Authentication and Authorization

- **Google OAuth** verifies the user's Google identity and grants the Gmail and Calendar scopes used by the integrations. The callback checks signed OAuth state against a browser nonce, exchanges the authorization code, and verifies the Google ID token.
- **Application JWT** authenticates requests to FastAPI, not to Google. The browser stores it in local storage and sends it as a Bearer credential. The API verifies it, checks that the account is active, and enforces ownership of conversations, approvals, and execution history. Google operations additionally require a connected account with the service's scopes.
- **Encrypted Google credentials** are stored separately from the app JWT. The backend encrypts Google access and refresh tokens with Fernet; only server code decrypts them and refreshes the Google access token shortly before expiry when a refresh token is available.
- **Current limits:** App logout removes the browser JWT but does not revoke it server-side. The browser token is accessible to page JavaScript; a server-revocable session or HttpOnly cookie-based session would be a separate change. Write approval and post-write checks are implemented as described above; local environment file handling still has the risks below.

## Database and Persistence

PostgreSQL stores the application state across requests and restarts. SQLAlchemy maps the records, and Alembic tracks schema changes.

| SQLAlchemy model | Relationship and responsibility |
| --- | --- |
| `User` (`users`) | Google identity, profile, timezone, and account status; owns credentials and conversations. |
| `OAuthCredential` (`oauth_credentials`) | Belongs to a user; holds encrypted tokens, expiry, granted scopes, and connection status per provider. |
| `Conversation` (`conversations`) | Belongs to a user; groups messages, context, proposals, and agent runs. |
| `Message` (`messages`) | Belongs to a conversation; stores user or assistant text and structured message metadata. |
| `SessionContext` (`session_contexts`) | One per conversation; stores remembered contacts and email/event references and an optional pending clarification. It represents missing information, not approval to act. |
| `WorkflowExecution` (`workflow_executions`) | Belongs to a user and conversation; stores a proposed write, idempotency key, decision state, and action result/error. |
| `AgentRun` (`agent_runs`) | Belongs to a user and conversation; links messages and an optional workflow. Records turn status, graph steps, tool/model metrics, and any linked approval outcome. |

## Streaming and Execution Recovery

- `POST /api/conversations/{id}/messages/stream` runs the same chat service as the non-streaming messages endpoint in a worker thread with its own DB session. NDJSON lines carry `started`, node `progress`, MCP `tool`, and a terminal `result` or `error`. A `heartbeat` is sent after five seconds without an event; this is workflow progress, not token streaming.
- The browser supplies `X-Request-ID` and can also get an execution ID from `started`. If the stream is interrupted, the backend gives the worker a bounded grace period to finish. The UI looks up the saved run under `/api/executions` by execution ID or request ID and reloads the conversation; it does not automatically resubmit the message. Activity shows the same persisted runs and their details.

## Project Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py           # FastAPI application and middleware
│   │   ├── constants.py      # Intent, service, validation, and selector configuration
│   │   ├── api/              # Route handlers and authentication dependencies
│   │   ├── workflows/        # Graph, turn state, and chat orchestration
│   │   ├── agents/           # Request understanding, context, and operation logic
│   │   ├── mcp/              # Gateway, Gmail/Calendar servers, and user-scoped runtime
│   │   ├── integrations/     # Gmail and Calendar clients and service logic
│   │   ├── services/         # OAuth, token refresh, LLM routing, approvals, and run history
│   │   ├── database/         # SQLAlchemy models and sessions
│   │   ├── schemas/          # Pydantic models and request validation
│   │   ├── core/             # Settings, security, logging, and shared validators
│   │   └── tests/            # Backend pytest suite
│   ├── alembic/versions/     # Initial schema and agent-run migrations
│   ├── .env.example          # Backend settings template
│   ├── Dockerfile            # Backend image (migrate, then start Uvicorn)
│   └── requirements.txt
├── frontend/
│   ├── src/                  # React UI, HTTP client, styles, and Vitest suite
│   ├── Dockerfile            # Frontend dev server image
│   └── package.json
├── docs/                     # UML component diagram source and rendered SVG
├── docker-compose.yml        # PostgreSQL, backend, and frontend services
└── vercel.json               # Vite/FastAPI deployment routing
```

## Important Design Decisions

- **Use LangGraph for explicit routing.** A turn has predictable stages, but it may need several tool calls or no tool calls at all. The graph makes these branches visible in the trace. Consolidating service/intent selection, context/validation, and operation dispatch removes transitions that did not need separate routing.
- **Keep Google operations behind MCP.** The graph and approval endpoint share a discoverable, typed tool interface instead of each managing Google API calls. Server-side scopes keep credential access in the integration layer.
- **Persist conversational state in PostgreSQL.** A follow-up or approval arrives as a new HTTP request. Saving messages, context, and proposals makes that request independent of the process that handled the previous turn.
- **Separate planning from writes.** Models and agents can propose an action based on their interpretation, but the user decides whether the recorded action is allowed to change external data.
- **Centralize stable configuration.** Intent mappings, validation requirements, clarification text, and selector weights have one source; schemas and agents still own the logic that uses them.

## Installation and Setup

Use Git, Python 3.12, Node.js 24 LTS with npm, and a PostgreSQL instance. Docker with Compose is an alternative for the database or the full local stack. Live use also requires a Google Cloud project and an API key for each configured LLM provider.

### 1. Get the project and install backend dependencies

If you already have a checkout or extracted project, skip the clone command and start from its `backend/` directory. Copy the environment template only if you do not already have a local `.env`.

```bash
git clone https://github.com/harika88388/agentic-workflow-assistant.git
cd agentic-workflow-assistant/backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

On Windows PowerShell, use the same clone and directory commands, then:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

With the environment active, generate these values and put them in `backend/.env` as `JWT_SECRET` and `TOKEN_ENCRYPTION_KEY`, respectively. Keep the file private; retain the same encryption key to read existing Google credentials.

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 2. Configure Google and the model provider

Enable the Gmail API and Google Calendar API in Google Cloud, configure the OAuth consent screen, and add your account as a test user if the consent screen is in testing. Create an OAuth **Web application** client. Register `http://localhost:5173` as the JavaScript origin and `http://localhost:8000/api/auth/google/callback` as the authorized redirect URI. Put the client ID and secret in `backend/.env`. Open the app on `localhost`, not `127.0.0.1`, to use the configured frontend origin.

Add `OPENROUTER_API_KEY` for the default configuration. To use the existing Gemini provider instead, set `LLM_PROVIDER=gemini`, choose a Gemini model ID available to your key in `LLM_MODEL`, and set `GEMINI_API_KEY`.

### 3. Start PostgreSQL and apply migrations

Set `DATABASE_URL` to your PostgreSQL instance. To use the database from Compose while running the backend and frontend on the host, run the following from the repository root after creating `backend/.env`:

```bash
docker compose up -d --wait db
```

For that database, the local `DATABASE_URL` in the template already matches the Compose configuration. Its credentials and exposed port are for local development only. From `backend/` with the virtual environment active, apply migrations:

```bash
alembic upgrade head
```

### 4. Install the frontend

From `frontend/`, in either Bash or PowerShell:

```bash
npm ci
```

### Full stack with Docker Compose

After creating and configuring `backend/.env`, run this from the repository root instead of starting the services by hand:

```bash
docker compose up --build
```

Compose starts PostgreSQL and passes the container database URL to the backend. The backend container applies Alembic migrations before starting Uvicorn. The frontend runs at `http://localhost:5173`, the API at `http://localhost:8000/api`. Do not run the host-started services at the same time on those ports or publish the locally built backend image: its build context includes the local `backend/.env`.

### Vercel deployment

[`vercel.json`](vercel.json) serves the Vite single-page app and routes `/api/*`, `/docs`, and `/openapi.json` to FastAPI with a 300-second function limit. Configure backend secrets in the deployment environment, register the HTTPS OAuth callback, and apply migrations to the target PostgreSQL database separately; the deployed function excludes Alembic and does not run migrations at startup.

## Environment Variables

Backend settings are loaded from the environment and `backend/.env`. Use `backend/.env.example` as the template.

### Required for normal operation

| Variable | Purpose |
| --- | --- |
| `JWT_SECRET` | Signs application JWTs; at least 32 characters. Required even without live integrations. |
| `TOKEN_ENCRYPTION_KEY` | Valid Fernet key for Google token encryption. Required even without live integrations. |
| `DATABASE_URL` | PostgreSQL connection URL. The default matches the local Compose database exposed on the host; set it for a different database. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth Web application credentials; needed for Google sign-in and consent. |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | Provide the key for each provider actually used, including any per-role overrides. Both are not required when using only one provider. |

### Optional settings and overrides

| Variables | Purpose |
| --- | --- |
| `GOOGLE_REDIRECT_URI`, `FRONTEND_URL`, `CORS_ORIGINS` | OAuth callback URL, UI URL, and comma-separated allowed origins. The template supplies localhost defaults. The callback must match the OAuth client registration. |
| `APP_ENV`, `VERCEL_PROJECT_PRODUCTION_URL` | Selects development or production checks; in production the Vercel host can supply public HTTPS URLs if the localhost defaults were left in place. |
| `JWT_ALGORITHM`, `JWT_EXPIRE_MINUTES` | JWT signing algorithm and lifetime (default `HS256`, 480 minutes). |
| `LLM_PROVIDER`, `LLM_MODEL` | Default provider and model (default `openrouter`, `deepseek/deepseek-r1-0528`). Set a compatible model when switching providers. |
| `INTENT_LLM_PROVIDER`, `INTENT_LLM_MODEL`, `SUMMARY_LLM_PROVIDER`, `SUMMARY_LLM_MODEL`, `TASK_LLM_PROVIDER`, `TASK_LLM_MODEL` | Optional per-role routing. Blank values inherit the defaults; switching a role to a different provider requires an explicit model for that role. |
| `OPENROUTER_BASE_URL`, `OPENROUTER_JSON_MODE`, `GEMINI_BASE_URL` | Override provider endpoints or enable OpenRouter JSON mode (off by default). |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`, `LLM_MAX_TOKENS`, `LLM_TURN_BUDGET_SECONDS` | Set the provider timeout, retry count, output token limit, and overall LLM time budget per chat turn. |
| `MCP_TRANSPORT`, `MCP_TIMEOUT_SECONDS` | Select `stdio` (default) or `inprocess`; set the tool call timeout. |

The **frontend** optionally reads `VITE_API_URL`. Vite development defaults to `http://localhost:8000/api`; production defaults to same-origin `/api`.

### Secret-handling warnings

- **Docker:** Neither build context has a `.dockerignore`, and both Dockerfiles use `COPY . .`. The backend image can contain `backend/.env` after the documented Compose setup; frontend-local env files can also enter the frontend image. Compose's `env_file` supplies runtime configuration but does not exclude files from the build. Do not distribute these local images. Excluding secret files from build contexts and supplying secrets at runtime is outstanding.
- **Git:** `.gitignore` ignores local `.env*` files except the tracked `frontend/.env.production` (public API path); `backend/.env.example` is a tracked template with blank secret fields. Only those two env files were found in the checked Git history. Ignore rules do not protect already tracked files or force-adds. Never put secrets in tracked templates, or in `VITE_*` variables, which are exposed to the browser.

## Running and Testing

Start the backend from `backend/` with the virtual environment active and migrations applied, then start the frontend from `frontend/` in a separate terminal. The commands work in Bash and PowerShell.

```bash
# backend/
uvicorn app.main:app --reload
```

```bash
# frontend/
npm run dev
```

Open [the app](http://localhost:5173). The API exposes [interactive docs](http://localhost:8000/docs) and a [database readiness endpoint](http://localhost:8000/api/health/ready).

| Suite | Run from | Command | Coverage |
| --- | --- | --- | --- |
| Backend | `backend/`, with the virtual environment active | `python -m pytest -q` | API authentication, conversation isolation and follow-ups, graph routing, MCP discovery and dispatch, approval, streaming, and history. Database-backed tests use in-memory SQLite; the suite uses fake or mocked Google and LLM calls. |
| Frontend | `frontend/`, after `npm ci` | `npx vitest run` (or `npm test`) | Stream parsing and recovery, chat progress, approval decisions, and execution history using mocked HTTP responses and a simulated DOM. |

These suites do not validate a live Google consent flow, Gmail or Calendar operations, or responses from OpenRouter or Gemini. Live verification requires real credentials, a migrated PostgreSQL database, and a connected Google account.
