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

- **Request and routing.** React sends a chat request to FastAPI and receives streamed progress. LangGraph combines the message with conversation context to identify the intent, ask for missing details, or route to the appropriate agent.
- **Models and tools.** Agents use the configured OpenRouter or Gemini model for language tasks. When an agent needs Google data, the graph calls the MCP gateway. The Gmail and Calendar MCP servers run locally as subprocesses or in-process. They load or refresh credentials granted through Google OAuth before calling the hosted Google APIs.
- **Approval and persistence.** The graph saves proposed writes without running them. A separate approval request lets the execution service call the gateway; rejection does not call Google. SQLAlchemy persists accounts and encrypted Google credentials, conversation context, approval outcomes, and run history in PostgreSQL.

[PlantUML source](docs/architecture.puml)

## How the Application Works

A chat turn begins in the API: it checks conversation ownership, saves the user's message, and invokes the graph. The streaming endpoint sends node and tool progress to the UI while the turn runs. The eight nodes in [`graph.py`](backend/app/workflows/graph.py) are:

| Node | Responsibility |
| --- | --- |
| `load_context` | Loads recent messages, structured memory, and any unfinished request for this conversation, excluding the new message already supplied to the graph. |
| `understand_request` | Combines service selection and intent recognition. The service selector provides a Gmail or Calendar hint when available, and intent recognition uses the message and conversation context to identify an operation and extract details. |
| `prepare_request` | Resolves references and relative dates in the user's timezone, merges new details into a pending follow-up when applicable, and checks the operation's required parameters. If the request is not ready, it produces a clarification instead of dispatching the operation. |
| `run_operation` | Dispatches by intent to the appropriate Gmail or Calendar agent. The agent can request read tools, ask a follow-up question, return a result, or propose a write. |
| `mcp_tools` | Calls the requested tools through the gateway and adds their results to the turn state. On success it returns control to the operation agent, which can use those results or request more information. The graph bounds that loop. |
| `request_approval` | Persists the proposed write as an action awaiting approval; it does not run the write tool. |
| `generate_response` | Formats the outcome as a result, clarification question, approval preview, or failure. It does not call a write tool. |
| `persist_turn` | Saves the assistant's reply and turn metadata, updates remembered context, and records what is still needed to continue a known request. |

Graph **nodes** control routing and state, operation-specific **agents** decide what information or action an intent needs, and MCP **tools** perform individual Google API operations. An early clarification can skip tool calls entirely; a lookup can also reveal several matching events and prompt the user to choose. For example, “Move my meeting with Rahul” can trigger a question about the new time. A reply with that time starts a new turn that uses the saved request. The assistant may then present a concrete reschedule for approval, but supplying the time is not approval.

[`constants.py`](backend/app/constants.py) defines the supported intents by service, their write-action subsets, aliases such as `email` for `gmail`, and each intent's required details and clarification prompts. It holds shared definitions, not decision logic: [`schemas/intent.py`](backend/app/schemas/intent.py) validates intent data against those rules, while agents and the graph resolve context and route the request.

## MCP Integration and Approval Flow

The request-scoped MCP gateway connects to a server only when it is needed. It uses `tools/list` to discover available tools and caches their names and input schemas for that connection. Before invoking `tools/call`, the gateway checks that the server is configured and that the tool was discovered. The MCP server validates arguments against its typed tool definitions and delegates to the Gmail or Calendar integration. The gateway reports tool, protocol, or transport failures to the caller rather than treating them as successful results.

- The **Gmail MCP server** exposes message search, message and thread retrieval, and write tools for sending, replying, or creating a draft. Email summarization happens in the assistant, not in the MCP server.
- The **Calendar MCP server** exposes event lookup and listing, free/busy checks, and tools that create, update, or delete events on the user's primary calendar.

The default `stdio` transport starts a subprocess for each server used, bound to the authenticated user's application ID. The optional `inprocess` transport uses the same servers and MCP protocol over an in-memory connection. In either mode, the server checks that the user has connected the requested service and uses that user's stored Google credentials. Tokens do not travel in MCP messages.

1. **Propose.** Agents can look up email or event details without approval. Sending or replying to mail, creating a draft, or creating, moving, or canceling an event requires a persisted proposal with the intended action and its parameters.
2. **Decide.** The React UI shows a preview and Approve/Reject controls. The API checks that the action belongs to the authenticated user and is still awaiting approval. Rejection records the decision without calling Google.
3. **Execute and record.** Approval is a separate API request, not a resumed chat turn. After checking the Google connection, the endpoint opens the user's MCP gateway. `workflow_service.execute` marks the action as running and calls the gateway directly with the saved parameters (for example, a reschedule uses Calendar's `update_event`). The API saves the result or error, adds an outcome message to the conversation, and updates the originating run when one is linked.

### Authentication and Authorization

- **Google OAuth** verifies the user's Google identity and grants the Gmail and Calendar scopes used by the integrations. The callback checks signed OAuth state against a browser nonce, exchanges the authorization code, and verifies the Google ID token.
- **Application JWT** authenticates requests to FastAPI, not to Google. The browser sends the signed app token as a Bearer credential. The API verifies it, checks that the account is active, and scopes conversations, approvals, and execution history to that user. Google operations additionally require a connected account with the service's scopes.
- **Encrypted Google credentials** are stored separately from the app JWT. The backend encrypts Google access and refresh tokens with Fernet before saving them. Only server-side code decrypts them and refreshes an expired access token when a refresh token is available.

## Database and Persistence

PostgreSQL stores the application state across requests and restarts. SQLAlchemy maps the records, and Alembic tracks schema changes.

- **Users and conversations:** A user owns their Google credential record and conversations. Each conversation holds its own user and assistant messages.
- **Conversation context:** Structured memory remembers relevant contacts and email or event references. A pending clarification tracks what is known and what still needs an answer; it is separate from a proposal awaiting approval.
- **Approvals and execution history:** Workflow execution records track proposed writes and their outcomes. Separate agent run records capture each chat turn's status, graph steps, model and MCP call metadata, and any linked approval decision. The UI can use a saved run to recover the result after a stream disconnects without resending the request.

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
├── docs/                     # UML component diagram source and rendered SVG
└── docker-compose.yml        # PostgreSQL, backend, and frontend services
```

## Important Design Decisions

- **Use LangGraph for explicit routing.** A turn has predictable stages, but it may need several tool calls or no tool calls at all. The graph makes these branches visible in the trace. Consolidating service/intent selection, context/validation, and operation dispatch removes transitions that did not need separate routing.
- **Keep Google operations behind MCP.** The graph and approval endpoint share a discoverable, typed tool interface instead of each managing Google API calls. Server-side scopes keep credential access in the integration layer.
- **Persist conversational state in PostgreSQL.** A follow-up or approval arrives as a new HTTP request. Saving messages, context, and proposals makes that request independent of the process that handled the previous turn.
- **Separate planning from writes.** Models and agents can propose an action based on their interpretation, but the user decides whether the recorded action is allowed to change external data.
- **Centralize stable mappings.** Keeping intent-to-service mappings, required parameters, and clarification text in one module gives routing and validation a shared vocabulary without mixing those definitions with Pydantic schemas or decision logic.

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
