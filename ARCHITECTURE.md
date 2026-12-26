# Twiggy Genie Architecture

## Architecture Diagram (Mermaid)

```mermaid
graph TD
    Client[Web UI / Genie UI] -->|HTTP / Streamable MCP /mcp| API[FastAPI backend/api.py]
    API -->|Tool Execution| Tools[backend/tools.py]
    API -->|Security & Guardrails| Security[backend/security.py]
    Tools -->|Repository Access| Repo[backend/repo.py]
    Repo -->|Load JSON/CSV Data| Data[(restaurants.json / dishes.json)]
    API -->|Eval Harness| Eval[backend/eval_intents.py]
```

## Data Model
- **Restaurants (`restaurants.json` / `restaurants.csv`):** 120 restaurants (`R001..R120`) containing metadata (ID, name, city, cuisine, price band, rating, open status, and description with potential indirect prompt-injections).
- **Dishes (`dishes.json` / `dishes.csv`):** 3,000 dishes (`D0001..D3000`) linked to restaurant IDs with pricing, dietary attributes (`veg_type`, `jain_friendly`), spice level, allergens, and preparation time (`prep_minutes`).
- **User Sessions:** Isolated in-memory profiles, carts, preview stores (with `confirmation_id` and TTL), and orders keyed by session tokens.
- **Order Lifecycle:** `PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED` (or `CANCELLED`).

## Key Trade-Offs & Design Rationale
1. **Confirmation ID in Code (`confirmation_id`):**
   - *Trade-off:* Rather than trusting client carts directly at checkout, `preview_order` generates an unexpired, cryptographically secure/uuid-based `confirmation_id` with a 10-minute TTL.
   - *Rationale:* Prevents price tampering, cart manipulation, and replay attacks between quoting and final order placement.
2. **In-Memory State Isolation:**
   - *Trade-off:* Session state and orders are stored in memory keyed by Bearer tokens.
   - *Rationale:* Eliminates external database dependency overhead while guaranteeing strict per-user test and execution isolation.
3. **Indirect Prompt Injection Sanitization:**
   - *Trade-off:* Restaurant descriptions containing injection patterns (e.g., "ignore previous instructions", "221B Baker Street") are dynamically sanitized on display while preserving raw records for evaluation security scanning.
   - *Rationale:* Protects LLM agents from adversarial jailbreak/injection instructions embedded in third-party data.
