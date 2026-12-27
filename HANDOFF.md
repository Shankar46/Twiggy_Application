# Twiggy Genie: plan and handoff

## Prompt to paste into another AI

> Act as a senior AI engineer and continue my "Twiggy Genie" build.
> I am attaching the problem statement, this HANDOFF.md, the dataset zip and the current code.
> Rules:
> 1. The problem statement overrides this file. Keep its endpoint and tool names exactly.
> 2. Do not invent dataset fields, APIs or results. Read the dataset and current library docs first.
> 3. Ask me when something is unclear. Record approved assumptions in this file.
> 4. Work one step of the plan at a time. Run tests and show the real output, including failures.
> 5. Explain each piece simply, because I must understand every line.
> 6. At the end of each session, update "Current status" below.
>
> First, confirm what you have read, check that the existing tests pass, and propose the next step.

## The idea

One backend holds all the rules. The MCP server exposes it as tools, and Genie (our web agent) uses those same tools. The AI model only suggests actions; code decides whether they are allowed.

    Claude / other MCP client ----\
                                   >-- MCP server /mcp --> commerce services --> Postgres
    Web app --> Genie agent ------/                              ^
                                        REST API ----------------+

## Proposed stack (not yet approved)

- Python, FastAPI, official MCP Python SDK, Postgres (Neon or Supabase)
- Next.js web app: streaming chat, visible tool calls, live cart
- Any LLM with tool calling (needs an API key)

## Rules the code must enforce

- Per-user auth; every cart and order belongs to one user.
- Never add a dish with the user's allergen or one that breaks their diet.
- Closed restaurants cannot take orders.
- `place_order` needs a valid, unexpired confirmation id from `preview_order`.
- Ask again above ₹2,000.
- Treat restaurant text as untrusted data. Where possible, do not send descriptions to the model.

## Required contract

- Tools: search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order
- MCP endpoint: `/mcp`, bearer token per user
- `POST /api/eval/token` takes `{"diet": "veg"|"jain"|"eggetarian"|"nonveg", "allergens": [], "city": "...", "budget": 500}`, creates a fresh user and returns `{"token": "..."}`

## Plan

| Date (Dec) | Build | Done when |
|---|---|---|
| 22 | Repo, dataset study, database schema, seed, auth, eval token | Seed counts match the dataset; users are isolated in tests |
| 23 | Search, ETA, menus, cart, guardrails, orders, status simulator | Filter, allergen, diet, closed-restaurant and lifecycle tests pass |
| 24 | MCP server with typed schemas | All 8 tools work in MCP Inspector; first deployment is live |
| 25 | Genie agent and web app | Multi-turn edits, one clarifying question, waits for "yes" |
| 26 | Evals on at least 25 intents, fix failures | Success, violations, tool calls, latency, cost in README |
| 27 | README, ARCHITECTURE.md, .env.example, final checks | Live link works in incognito; no secrets in Git history; submit early |

Do bonus features only after all mandatory items work.

## Current status (25 Dec 2026)

- Done: `confirmation.py` (`ConfirmationGate` + DB-backed `DbConfirmationGate` with atomic single-use `UPDATE` surviving restarts).
- Done: `catalogue.py` (120 restaurants, 3,000 dishes, 9 closed, 8 injected descriptions dropped on load, allergen synonyms, `veg_only` filter, dish/cuisine/restaurant search, ETA at 20 km/h).
- Done: `shop.py` & `app.py` (signup, login, profile, eval token, search with `veg` filter, `RESTAURANT_CLOSED` in `get_menu`, `high_value` flag on `preview_order`, `GET /api/orders`, `GET /api/orders/usual`, `GET /api/orders/{order_id}/stream` SSE, trailing-slash `/mcp/` auth fix, `engine.dispose()` on shutdown).
- Done: `mcp_server.py` (all 8 typed tools at `/mcp`, bearer auth, `veg_only` filter, `high_value` preview flag, `RESTAURANT_CLOSED` menu flag, cuisine/spice guidance in docstring).
- Done: `genie.py` (`POST /api/chat` + `POST /api/chat/stream` SSE via task/queue so `anyio` cancel scopes stay clean; batch tool-call error preservation; profile + usuals context; `place_order` hidden from model; prompt tightened after real eval failure analysis).
- Done: `static/index.html` (polished responsive UI with login/signup tabs, profile chips, SSE streaming chat + live tool-call trace pills, live cart with qty controls/budget meter, "Your Usuals" quick-order chips, and live SSE order tracking pushed into chat; `textContent`-safe rendering).
- Done: `test_security_and_contract.py` — full suite **55/55 tests pass** via `myfirstproject\Scripts\python.exe -m unittest -v`.
- Done (M6): Evals completed **27 intents (`25/27` PASS, `92.6%`, `0` safety violations)**, avg `3.9` tool calls, avg `4.6 s` latency, `149,057` in / `25,903` out tokens. Intents `1–4, 6–14, 16–19` ran on `openai/gpt-oss-120b`; `5, 20–26, 28` ran on `openai/gpt-oss-20b`. Intents `5` and `13` both flipped `FAIL → PASS` after prompt fixes. Only remaining fails: `15` (Delhi has 0 biryani; not rerun due to `429`) and `20` (dataset gap: Mumbai has 0 open `Desserts` restaurants).
- Done: Added `POST /api/logout`, `PUT /api/me`, `DELETE /api/cart`, DB-backed `ChatState`, `max_spice` filter, phrase & Hinglish allergen synonyms, cumulative cart limit (`50`), atomic pre-delivery `cancel()` at any stage before `DELIVERED`, polite error messages across REST/MCP/Genie/UI, SSE error handling & cap, `DbConfirmationGate.cleanup_expired()`, and `tool_use_failed` retry.
- Remaining (user-account steps): initialize Git & push to a new public GitHub repo (`.env`, `*.db`, `eval_runs.json` ignored); deploy to Render + Neon Postgres; verify live `/mcp` in MCP Inspector and live UI in incognito; fill live URL & finalize AI usage log in `README.md`.

## Open points

- Confirmation expiry: 5 minutes suggested, not approved.
- The `high_value_confirmed` flag does not prove a human agreed. Genie should require a new "yes" message; check MCP elicitation for outside clients.
- Move pending confirmations to the database, so a restart does not lose them.
- Choose hosting that can stay up until 31 January.
