# Frameforge AI Copilot

A small Python service that turns an editing goal into a structured, time-bounded video edit plan using an OpenAI-compatible provider.

## Run it

Requires Python 3.10+. Copy `.env.example` settings into your shell, set your provider URL, API key, and model, then run:

```sh
export AI_BASE_URL="https://your-provider.example/v1"
export AI_API_KEY="your-key"
export AI_MODEL="your-model"
export AI_MAX_OUTPUT_TOKENS=2048
export AI_DAILY_TOKEN_BUDGET=20000
python3 server.py
```

The service listens on `127.0.0.1:4180` by default.

## API

- `GET /health` — configuration and server caps.
- `GET /usage` — token usage recorded today.
- `POST /v1/plan` — accepts `{"goal":"...","durationSeconds":90,"style":"documentary","maxTokens":1200}`; returns a JSON edit plan and provider-reported token usage.

The API key is read only from the server environment. The daily budget is checked before the provider call, and completion usage is recorded in a local SQLite ledger. This is a single-user local prototype; add authentication, durable quota reservations, and deployment controls before exposing it to a network.

Token capacity and cost are set by the provider, model, and account plan. The project enforces configurable caps; it does not supply billions of tokens or unlimited inference.
