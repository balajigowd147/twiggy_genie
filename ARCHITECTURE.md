# Twiggy Genie Architecture

## Architecture Diagram (Mermaid)

```mermaid
graph TD
    Client[Web UI / MCP Client] -->|HTTP / Streamable MCP /mcp| API[FastAPI backend/api.py]
    API -->|Chat Orchestrator & LLM| Chat[backend/chat_service.py]
    Chat -->|NVIDIA OpenAI-compatible API| Nemotron[NVIDIA Nemotron Model]
    API -->|MCP tools| MCP[backend/mcp_server.py]
    Chat -->|Same tools| MCP
    MCP -->|Carts, previews, orders| DB
    MCP --> Tools[backend/tools.py]
    API -->|Security & Guardrails| Security[backend/security.py]
    Tools -->|Repository Access| Repo[backend/repo.py]
    Repo -->|Load JSON/CSV Data| Data[(restaurants.json / dishes.json)]
    API -->|Persistence Layer| DB[(SQLite data/twiggy_genie.db)]
    API -->|Eval Harness| Eval[backend/eval_intents.py]
```

## Data Model (`backend/persistence.py`)
Twiggy Genie uses a persistent SQLite database (`data/twiggy_genie.db`) initialized via `init_db()` with the following tables:
1. **`users`**: Stores user accounts and profiles (`user_id` PK, `email`, `password_hash`, `diet`, `allergens_json`, `city`, `budget`, `address`, `created_at`).
2. **`tokens`**: Manages bearer authentication tokens (`token` PK, stored as a SHA-256 hash, `user_id` FK, `created_at`, `expires_at`).
3. **`carts`**: Tracks user shopping carts (`user_id` PK, `restaurant_id`, `items_json`, `updated_at`).
4. **`previews`**: Stores order preview state (`confirmation_id` PK, `user_id` FK, `restaurant_id`, `items_json`, `subtotal`, `prep_minutes`, `travel_minutes`, `distance_km`, `eta_minutes`, `requested_address`, `requires_reconfirmation`, `created_at`, `expires_at`, `used`).
5. **`orders`**: Records placed orders and status history (`order_id` PK, `user_id` FK, `restaurant_id`, `restaurant_name`, `items_json`, `subtotal`, `prep_minutes`, `travel_minutes`, `eta_minutes`, `requested_address`, `confirmation_id`, `status`, `status_history_json`, `created_at`, `updated_at`).

---

## Deployment
- **Hosting:** Azure Virtual Machine (`https://twiggy-balaji.eastasia.cloudapp.azure.com`).
- **Reverse Proxy & SSL:** Caddy reverse proxy routing traffic securely to the application.
- **Process Manager:** systemd service managing the FastAPI backend process (`uvicorn`).
- **Database:** Persistent SQLite (`data/twiggy_genie.db`).

---

## Key Trade-Offs & Design Rationale

### 1. Why Confirmation ID is Enforced in Code
- **Implementation:** `preview_order` generates a cryptographically secure preview record with a unique `confirmation_id` and a 5-minute, single-use TTL. When `place_order` is executed, code in `mcp_server.py` checks it, and in chat `chat_service.py` also requires a later yes and intercepts the call, validates the pending preview state, and overrides model-supplied arguments with the verified preview's `confirmation_id`.
- **Trade-off & Rationale:** Rather than trusting client carts or model-supplied pricing directly at checkout, the confirmation ID mechanism prevents price tampering, cart mutation attacks, and replay vulnerabilities between quoting and final order placement.

### 2. SQLite Persistent Storage
- **Trade-off:** Using SQLite (`data/twiggy_genie.db`) instead of a heavy distributed SQL database.
- **Rationale:** Provides zero-configuration file persistence, atomic transactions, and reliable relational integrity for user sessions, carts, previews, and orders while maintaining low operational overhead on the Azure VM.

### 3. Indirect Prompt-Injection Sanitization
- **Trade-off:** Restaurant descriptions containing injection patterns (e.g., "ignore previous instructions", "221B Baker Street") are dynamically sanitized on display while preserving raw records for evaluation security scanning (`scan_restaurant_descriptions`).
- **Rationale:** Protects LLM agents from adversarial jailbreak instructions embedded in third-party catalog data.
