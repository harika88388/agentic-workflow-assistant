# Agentic Workflow Assistant

## Project Overview

Agentic Workflow Assistant is a web app for working with Gmail and Google Calendar through conversation. It replaces tasks that normally involve several screens—searching for an email, reading it for meeting details, or locating and moving an event—with a natural-language request and, when necessary, a short exchange to fill in missing details. The assistant can use earlier results in the same conversation instead of asking the user to repeat them.

Looking up information and changing it are separate steps. The assistant can read data to answer a question or prepare an action, but it shows the proposed change and waits for approval before sending mail, saving a draft, or modifying an event.

> This README describes the simplified source snapshot supplied for the redesign. The documentation branch does not import that snapshot's application changes; its GitHub base still uses the earlier graph and approval dispatch.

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
| React and Vite | Build the chat, approval, and execution-history UI; Vitest and React Testing Library test it. |

## UML Component Architecture

The diagram source below can be rendered with PlantUML. Dashed arrows point from a caller to the component it depends on.

```plantuml
@startuml
!pragma layout smetana
skinparam componentStyle uml2

actor User
component "React Frontend" as Frontend
component "FastAPI Backend" as API
component "LangGraph Workflow" as Graph
component "LLM Integration\n(OpenRouter / Gemini)" as LLM
component "MCP Gateway" as Gateway
component "Gmail MCP Server" as Gmail
component "Calendar MCP Server" as Calendar
database "PostgreSQL" as DB

User --> Frontend : Chat / approve or reject
Frontend ..> API : HTTP / streamed progress
API ..> Graph : Run chat turn
API ..> Gateway : Execute approved write
API ..> DB : Accounts and execution records
Graph ..> LLM : Intent and language tasks
Graph ..> DB : Conversation context and messages
Graph ..> Gateway : Read tool calls
Gateway ..> Gmail : MCP
Gateway ..> Calendar : MCP
Gmail ..> DB : Load user credentials
Calendar ..> DB : Load user credentials
@enduml
```

## How the Application Works

A chat turn begins in the API: it checks conversation ownership, saves the user's message, and invokes the graph. The eight nodes in `backend/app/workflows/graph.py` are:

| Node | Responsibility |
| --- | --- |
| `load_context` | Loads recent messages, structured memory, and any unfinished request for the current conversation. |
| `understand_request` | Combines service selection and intent recognition. It uses the message and conversation context to identify a Gmail or Calendar operation and extract relevant details. |
| `prepare_request` | Combines context enhancement with required-parameter checks. It merges details from a pending request, resolves references and dates in the user's timezone, and asks for clarification if the request is not ready. |
| `run_operation` | Replaces separate Gmail and Calendar graph nodes. It dispatches by intent to the appropriate operation-specific agent, which can ask for tools or clarification, return a result, or propose a write. |
| `mcp_tools` | Runs the requested tool calls through the gateway, adds the results to graph state, and returns control to `run_operation`. This lets an agent, for example, search for emails and then read the relevant messages before answering. |
| `request_approval` | Stores a proposed write as an action awaiting approval; does not execute it. |
| `generate_response` | Converts the outcome into a result, clarification question, approval preview, or error for the user. |
| `persist_turn` | Saves the assistant's message and updates conversation memory and pending-request state. |

Graph **nodes** control routing and state, operation-specific **agents** decide what information or action an intent needs, and MCP **tools** perform individual Google API operations. An early clarification skips operation dispatch; an agent can also ask for clarification after a lookup. The user answers in a new turn, using the saved pending request rather than resuming a suspended graph. Write approval is a separate API request.

`backend/app/constants.py` centralizes stable intent-to-service mappings, service aliases, required parameters, clarification questions, and write intents. Pydantic schemas and requirement validation remain in `app/schemas/`; context resolution and routing live in the agents and graph.

## MCP Integration and Approval Flow

The request-scoped MCP gateway connects lazily to the Gmail or Calendar server, discovers tools with MCP `tools/list`, and caches the names and input schemas for that connection. It rejects unknown servers and tool names and invokes known tools with `tools/call`. Tool arguments are validated by the server's typed definitions; the server calls the corresponding integration service, and the gateway surfaces protocol, transport, or tool errors to the caller.

- The **Gmail MCP server** exposes message search, message and thread retrieval, and write tools for sending, replying, or creating a draft. Email summarization happens in the assistant, not in the MCP server.
- The **Calendar MCP server** exposes event lookup and listing, free/busy checks, and tools that create, update, or delete events on the user's primary calendar.

The default `stdio` transport starts the servers as subprocesses bound to the signed-in user. The `inprocess` transport uses the same MCP servers over an in-memory connection. In both cases, the server's service scope checks the user's Google connection and obtains or refreshes the token from the credential store; Google tokens are not tool arguments.

1. **Propose.** Agents can look up email or event details without approval. Sending or replying to mail, creating a draft, or creating, moving, or canceling an event requires a persisted proposal with the intended action and its parameters.
2. **Decide.** The React UI shows a preview and Approve/Reject controls. The API checks that the action belongs to the authenticated user and is still awaiting approval. Rejection records the decision without calling Google.
3. **Execute and record.** The approval endpoint opens the user's MCP gateway, and `workflow_service.execute` calls it directly with the appropriate write tool (for example, a reschedule uses Calendar's `update_event`). The API saves the action's status and result or error, adds an outcome message to the conversation, and records the decision in execution history.

**Security.** Google OAuth handles Google sign-in and consent to Gmail and Calendar scopes; the callback verifies OAuth state against the browser's nonce. The app issues its own signed JWT for authenticated API requests. Google access and refresh tokens are encrypted with Fernet before storage and decrypted server-side when needed. The application JWT is not a Google access token.

## Database and Persistence

PostgreSQL is the durable store. SQLAlchemy maps users to their OAuth credentials and conversations. Each conversation owns its messages and its own structured context: remembered contacts, email or event references, and any pending clarification. A pending clarification is an incomplete request, not permission to execute a write.

Approval proposals and their outcomes are stored as workflow executions linked to the user and conversation. Agent runs provide a separate per-turn execution history, including status, graph steps, model and MCP call metadata, and the linked approval outcome when applicable. The frontend can use this history to recover a saved turn without resending the request. Alembic manages both the initial application schema and the migration that added agent runs.

## Project Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── main.py           # FastAPI application and middleware
│   │   ├── constants.py      # Shared intent and clarification definitions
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
│   ├── alembic/              # Database migrations
│   ├── .env.example          # Backend settings template
│   └── requirements.txt
├── frontend/
│   ├── src/                  # React UI, HTTP client, styles, and Vitest suite
│   └── package.json
└── docker-compose.yml        # PostgreSQL, backend, and frontend services
```

## Important Design Decisions

- **Use LangGraph for explicit routing.** A turn has predictable stages, but it may need several tool calls or no tool calls at all. The graph makes these branches visible in the trace. Consolidating service/intent selection, context/validation, and operation dispatch removes transitions that did not need separate routing.
- **Keep Google operations behind MCP.** The graph and approval endpoint share a discoverable, typed tool interface instead of each managing Google API calls. Server-side scopes keep credential access in the integration layer.
- **Persist conversational state in PostgreSQL.** A follow-up or approval arrives as a new HTTP request. Saving messages, context, and proposals makes that request independent of the process that handled the previous turn.
- **Separate planning from writes.** Models and agents can propose an action based on their interpretation, but the user decides whether the recorded action is allowed to change external data.

## Installation and Setup

Use Git, Python 3.12, Node.js 24 LTS with npm, and a PostgreSQL instance. Docker with Compose is an alternative for the database or the full local stack. Live use also requires a Google Cloud project and an API key for each configured LLM provider.

### 1. Get the project and install backend dependencies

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
