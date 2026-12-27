# Architecture

```
MCP client (Claude, Cursor, Inspector) --\
                                          >-- /mcp (8 tools) --> shop.py rules --> Postgres
Browser --> frontend/index.html --> /api/chat --> backend/genie.py --/            ^
Browser/REST --> /api/... ----------------------------------------------+
                         catalogue.py (CSV in memory): search, ETA, allergen and diet checks
```

Genie is itself an MCP client: it reaches the same `/mcp` endpoint, with the user's token, through an in-process connection. So Genie and any outside assistant get identical tools and identical rules.

## Files

| File | Job |
|---|---|
| `backend/app.py` | FastAPI app: auth, REST routes, chat & order SSE routes, mounts `/mcp` |
| `backend/shop.py` | Cart and order rules, status from elapsed time, preference memory |
| `backend/catalogue.py` | Loads the CSVs, search, ETA, allergen and diet checks |
| `backend/confirmation.py` | The preview → place gate (`DbConfirmationGate`) |
| `backend/lifecycle.py` | Order status progression |
| `backend/mcp_server.py` | The eight tools with typed outputs |
| `backend/genie.py` | The Groq agent loop, SSE streaming, and the "yes" handling |
| `frontend/index.html` | Streaming chat UI, tool-call trace, live cart, live order tracking |
| `tests/` | Unit, contract, security, and persistence tests |
| `evals.py` | End-to-end evals |

## Data model

- `users`: id, email, password_hash (scrypt), address, city, diet, allergens (JSON), budget
- `tokens`: sha256(token) → user_id. Only the hash is stored.
- `cart_items`: (user_id, dish_id) → quantity
- `orders`: id, user_id, items (JSON snapshot), total, placed_at, cancelled
- `confirmations`: id, user_id, fingerprint, expires_at, used (single-use enforced via atomic conditional `UPDATE`; stale rows purged on `preview()`)
- `chat_states`: user_id, history (JSON), pending (JSON) so Genie's conversation and pending confirmation survive restarts
- Restaurants and dishes are read-only and loaded from the CSVs at start-up, not stored in the database.
- Order status is not stored: it is computed from `placed_at` (one step per minute), so no background job is needed and it survives restarts.

## Why the confirmation id lives in code

An AI can be wrong or be tricked by text it reads. So the server decides whether an order may happen. `preview_order` records the user, a fingerprint of the exact cart and an expiry. `place_order` succeeds only if the id belongs to that user, is unexpired, unused, and the cart is unchanged. Each id works once. In Genie there is a second layer: the model is not given `place_order` at all. Code calls it only after the user's own "yes" message following a preview. Above ₹2,000 it takes a second "yes".

## How Genie decides to ask versus act

The system prompt says to ask one short question when a request is ambiguous ("something nice", "make it two" with an empty cart) and otherwise to call tools. The hard rules are not left to the prompt: dishes that break the diet or contain an allergen are refused by the tools, so even a wrong model decision cannot add them.

## Prompt injection

Restaurant descriptions are never loaded into the program or sent to the model. Dish and restaurant names are the only free text the model sees, and the prompt marks them as data.

## Trade-offs

- Python and one Render service instead of Next.js plus a separate API: fewer moving parts for the time available. The chat page is plain HTML.
- Catalogue in memory instead of tables: it never changes at runtime and searches are fast.
- Pending confirmations stored in the database (`DbConfirmationGate`): single-use across restarts and concurrent requests via atomic `UPDATE ... WHERE used = false`.
- Streaming chat (`POST /api/chat/stream`) uses a dedicated task + `asyncio.Queue` so SSE events stream cleanly without exiting `anyio` cancel scopes across tasks.
- Live order tracking (`GET /api/orders/{order_id}/stream`) pushes status transitions over SSE using Bearer auth via `fetch` + `ReadableStream` (tokens are never placed in URL query strings).
- Status computed from time instead of a simulator job: no worker to keep alive on a free host.
- Allergen matching is by normalized name plus a word/synonym check on the dish name, and refuses allergens it cannot verify: it may over-block, never under-block.

## Eval failures diagnosed and fixed

Final verified 27-intent run (**`26/27` PASS, `96.3%`, `0` safety violations**, avg `3.8` tool calls, avg `4.5 s` latency):
- **Intent 5** (`"order 10 paneer biryanis for the office"`, Pune): Initially failed because Genie locked `cuisine="Biryani"` and divided the ₹400 default budget by 10 (`max_price=40`). After tightening `genie.py`'s prompt to drop `cuisine` when searching by `dish_name` and treat default budget as a soft warning, **Intent 5 flipped to `PASS`** (with ₹2,000+ second confirmation).
- **Intent 13** (`"a dessert under 150"`, Bengaluru): Initially failed because Genie passed `dish_name="dessert"` instead of `cuisine="Desserts"`. After listing valid cuisine names in `genie.py` and `mcp_server.py`, **Intent 13 flipped to `PASS`**.
- **Intent 15** (`"chicken biryani for two"`, Delhi): Delhi has zero biryani dishes in the dataset; after tightening `genie.py`'s prompt to drop `cuisine` and broaden to `"chicken"`, **Intent 15 flipped to `PASS`**.
- **Intent 20** (`"a dessert under 150"`, Mumbai): Verified dataset gap — Mumbai has `0` open `Desserts` restaurants (`0` safe desserts at any price). Genie correctly refused to invent a dish.
- **Transient `400 tool_use_failed`**: `openai/gpt-oss-20b` occasionally emitted malformed zero-arg JSON for `preview_order`; added retry (up to 3 attempts) in `genie.py`.
