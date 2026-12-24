# MyKnowledge chat Backend

A password-protected web app that lets people ask questions of the MyKnowledge Copilot Studio agent from a custom
chat page. Every answer lists the SharePoint documents it came from.

```
browser  ->  MyKnowledge Chat  ->  MyKnowledge agent  ->  SharePoint
             (FastAPI)             (Copilot Studio)
             password gate,
             service-account sign-in
```

The agent does all the searching. This app signs in as a dedicated service account, keeps one agent conversation
per visitor, forwards questions, and reshapes the answers for the page. The browser never sees a Microsoft token.

**Full step-by-step instructions, prerequisites and troubleshooting are in the accompanying
*MyKnowledge Chat - Installation Guide*.** This README is the short version.

## What is in this package

| Path | Purpose |
| --- | --- |
| `app/` | Backend (Python, FastAPI): API, password gate, sign-in refresh, agent client |
| `static/` | Chat page (plain HTML, CSS and JavaScript; libraries and fonts bundled) |
| `login.py` | One-time service-account sign-in |
| `smoke_test.py` | Asks the real agent one question from the command line |
| `render.yaml`, `render_start.sh` | Render hosting configuration and start command |
| `tests/` | Automated tests (pytest) |
| `.env.example` | Settings template. Copy it to `.env` |
| `requirements.txt`, `requirements-dev.txt` | Python packages (server / server + tests) |

Not included on purpose: `.env` (your settings), `.secrets/` (the saved sign-in) and `.venv/`. You create these
during installation.

## Requirements

- Python 3.11 or newer (tested on 3.13) and a web browser on the same machine.
- A Microsoft Entra app registration with redirect URI `http://localhost` (Mobile and desktop), public client flows
  allowed, and the delegated permission Power Platform API > CopilotStudio.Copilots.Invoke with admin consent.
- The MyKnowledge agent published in Copilot Studio, and a service account allowed to use it.

## Quick start

Unzip the package, open a terminal in the unzipped folder, then:

1. Install:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements-dev.txt
   ```
   macOS and Linux: activate with `source .venv/bin/activate`.
2. Configure: copy `.env.example` to `.env` and fill in the values (see Configuration below).
3. Try the page without signing in:
   ```
   $env:MOCK_AGENT="true"; uvicorn app.main:app --port 8000
   ```
   Open http://localhost:8000. Every question gets a fake cited answer. Stop the server with Ctrl+C.
4. Sign in the service account once. A link is printed; open it on this machine and sign in as the service account:
   ```
   python login.py --link
   python login.py --check
   ```
5. Run against the real agent:
   ```
   $env:MOCK_AGENT="false"; uvicorn app.main:app --port 8000
   ```
   Answers take 1 to 2 minutes.
6. Optional checks: `python -m pytest -q` (expect 50 passed, 1 skipped) and
   `python smoke_test.py "What topics can you help me with?"`.

## Configuration

Set in `.env` locally, or in the hosting provider's environment settings.

| Variable | Required | Notes |
| --- | --- | --- |
| `TENANT_ID` | Yes | Entra tenant ID |
| `CLIENT_ID` | Yes | App registration (client) ID |
| `ENVIRONMENT_ID` | Yes | Power Platform environment of the agent |
| `AGENT_SCHEMA_NAME` | Yes | Agent schema name from Copilot Studio |
| `VOICE_AGENT_SCHEMA_NAME` | No | Voice agent for the avatar API. Default `craf4_MyKnowledgeAvatarVoice` |
| `SERVICE_ACCOUNT_USERNAME` | Yes | Service account sign-in name. Never store its password |
| `APP_PASSWORD` | On shared servers | Shared password for every page and API call. Secret |
| `REQUIRE_APP_PASSWORD` | No | `true` = refuse to start without `APP_PASSWORD` |
| `ENABLE_DOCS` | No | `true` = Swagger UI at `/docs`, behind the password |
| `MOCK_AGENT` | No | `true` = fake answers, for trying the page |
| `TOKEN_CACHE_PATH` | No | Default `./.secrets/msal_cache.bin`. Secret file |
| `TOKEN_SCOPE`, `STRIP_LINK_HOSTS`, `MAX_QUESTION_CHARS`, `TURN_TIMEOUT_SECONDS` (600), `KEEPALIVE_SECONDS` (15) | No | Leave the defaults |

## Deploy to Render

Render deploys from a Git repository, so first put the unzipped folder in a **private** repository (GitHub, GitLab
or Bitbucket). Then:

1. Render > **New > Blueprint** > pick the repository. Render reads `render.yaml`.
2. Enter `SERVICE_ACCOUNT_USERNAME` and a long random `APP_PASSWORD`, then **Deploy Blueprint**.
3. Service > **Environment > Secret Files > Add file**: name `msal_cache.bin`, contents = your local
   `.secrets/msal_cache.bin`. Click **Save Changes**, then redeploy if no deploy starts.
4. Open `https://<service>.onrender.com`, enter the password (any username) and ask a question.

The first deploy fails with "No token cache" until step 3 is done; that is expected. Run one instance only.

## API

All endpoints except `/healthz` need HTTP Basic auth with `APP_PASSWORD` (any username).

| Endpoint | What it does |
| --- | --- |
| `GET /healthz` | `{"status": "ok", "mock": false}` |
| `POST /api/chat/start` | Starts a conversation. Returns `{session_id, greeting}` |
| `POST /api/chat/message` | Body `{session_id, text}`. Streams Server-Sent Events |
| `GET /docs` | Swagger UI, when `ENABLE_DOCS=true` |

Event types: `thinking` (working), `answer` (`markdown`, `citations` with `title` and `excerpt`, `suggestions`),
`done` (turn finished), `ended` (start a new conversation), `error` (`message`). A follow-up, including a Yes/No
reply, is another message with the same `session_id`. `static/chat.js` shows a complete client.

### Avatar API (voice agent)

For the Unity avatar. It calls the voice agent `craf4_MyKnowledgeAvatarVoice` (same environment and sign-in) and
streams its answer one sentence at a time, so speech can start before the answer is finished. The chat page is not
affected and keeps using `AGENT_SCHEMA_NAME`.

| Endpoint | What it does |
| --- | --- |
| `POST /api/avatar/sessions` | Visitor taps "begin". Returns `{sessionId}`: one agent conversation per visitor |
| `POST /api/avatar/sessions/{sessionId}/ask` | Body `{text}`. Streams named Server-Sent Events (below) |
| `DELETE /api/avatar/sessions/{sessionId}` | Visitor leaves or goes idle. The next visitor gets a new conversation |

| Event | Data | What the avatar does |
| --- | --- | --- |
| `status` | `{"state":"thinking"}` | Sent at once. Holding line: "Let me check ZS's knowledge on that." |
| `specialist` | `{"agent":"MyKnowledgeZSCompetitorMonitor"}` | About 5 s in, after the visitor accepted a specialist. "Deeper look" line and waiting animation |
| `sentence` | `{"text":"..."}` | Speak it, in order |
| `done` | `{"text":"full answer","specialist":true,"seconds":155.5}` | Answer finished |
| `error` | `{"message":"..."}` | Short apology; let the visitor ask again |
| `: keep-alive` | comment, every 15 s | Ignore |

The specialist's raw report is muted and never sent; informative notes and the agent's internal thoughts are dropped;
answers are not summarised. Allow at least 10 minutes per request on the client: specialist turns take 2 to 3 minutes.

## Security

- **The saved sign-in is a long-lived credential.** Anyone with `.secrets/msal_cache.bin` can use the agent as the
  service account. Never email it or commit it; delete local copies once it is uploaded to the server.
- Everyone with the app password uses the knowledge base as the one service account. Share the password only with
  intended users, and add per-user sign-in and rate limiting before wider use.
- Questions and answers are never logged. Answers are sanitised before display, SharePoint links are removed, and the
  page sends a strict Content-Security-Policy.
- If the app reports "signed out", run `python login.py --link` again and replace the secret file.

## Project layout

```
app/main.py          routes, streaming, password gate, security headers
app/auth.py          token cache, silent token refresh
app/agent_client.py  Copilot Studio client and the mock agent
app/mapping.py       agent activities -> browser events
app/sessions.py      session id -> conversation id (in memory)
app/config.py        settings from environment variables
login.py             one-time sign-in (--link prints the link, --check verifies)
smoke_test.py        ask the real agent from the command line
render.yaml          Render Blueprint
render_start.sh      Render start command
static/              chat page
tests/               pytest suite
```
