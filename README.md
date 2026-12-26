# Twiggy Genie - Food Delivery Assistant & MCP Agent

## Setup & Run Commands

1. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure Environment:**
   Copy `.env.example` to `.env` and configure your settings:
   ```bash
   cp .env.example .env
   ```

3. **Run Tests:**
   ```python
   C:\Python315\python.exe -m pytest -q
   ```

4. **Run Intent Evaluation:**
   ```python
   C:\Python315\python.exe -m backend.eval_intents
   ```

5. **Run End-to-End Evaluation:**
   ```python
   C:\Python315\python.exe -m scripts.eval_e2e
   ```

6. **Start FastAPI Backend & Web UI:**
   ```python
   uvicorn backend.api:app --reload --host 127.0.0.1 --port 8000
   ```
   Open `http://127.0.0.1:8000` in your browser to access the Genie Web UI.

---

## Authentication: Getting a Test Token

To interact with protected endpoints and MCP tools, obtain an evaluation session token via `POST /api/eval/token`:

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```

Returns:
```json
{
  "token": "eval-token-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
}
```
Use this token in the `Authorization: Bearer <token>` header for MCP and quote/order requests.

---

## Evaluation Benchmark

*Note: Evaluation runs against the intent benchmark suite and will later run a real Gemini tool-calling agent.*

| Metric | Result |
| :--- | :--- |
| **Intents Evaluated** | 35 / 35 (≥25 required) |
| **Constraint Violations** | 0 |
| **Average Tool Calls** | 3.37 per intent |
| **Average Latency** | 0.0009s |
| **Simulated Cost** | $0.00 |
| **Base Eval Passed** | 40 / 40 (`failed=0`, `raw_injections_detected=8`) |

---

## Concise AI Usage Log & Feature Checklist

- [x] **Dataset Seeding & IDs:** 120 restaurants (`R001..R120`), 3,000 dishes (`D0001..D3000`).
- [x] **Indirect Prompt-Injection Guardrails:** Sanitization on display with regex/security scanner while preserving raw description records.
- [x] **Order Invariants & Re-Confirmation:** Closed restaurant rejection, allergen/diet violation checks, address override blocking, and subtotal > ₹2,000 re-confirmation enforcement.
- [x] **Streamable HTTP MCP at `/mcp`:** Bearer token authentication with exact tools (`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`).
- [x] **Genie Web UI (`genie/index.html`):** Streaming chat, visible tool-call traces, live cart panel, and order confirmation / re-confirmation prompts.
- [x] **Order Lifecycle Management:** `PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED` (and `CANCELLED`).
