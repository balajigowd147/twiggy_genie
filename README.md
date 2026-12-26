# Twiggy Genie - Food Delivery Assistant & MCP Agent

**Live Production URL:** [https://twiggy-balaji.eastasia.cloudapp.azure.com](https://twiggy-balaji.eastasia.cloudapp.azure.com)

---

## Setup & Run Commands

1. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure Environment:** set variables in your shell (the app does not load a `.env` file). `.env.example` lists them.
   ```bash
   export NVIDIA_API_KEY=your_key        # PowerShell: $env:NVIDIA_API_KEY="your_key"
   ```
   Optional: `NEMOTRON_MODEL`, `TWIGGY_DB_PATH`, `TWIGGY_SIM_SPEED` (order simulator speed, default 10).

3. **Run Tests:**
   ```bash
   python -m pytest -q
   ```

4. **Run Intent Evaluation:**
   ```bash
   python -m backend.eval_intents
   ```

5. **Run End-to-End Evaluation:**
   ```python
   python -m scripts.eval_e2e --no-preview
   ```

6. **Start FastAPI Backend & Web UI:**
   ```bash
   uvicorn backend.api:app --reload --host 127.0.0.1 --port 8000
   ```
   Open `http://127.0.0.1:8000` in your browser to access the Genie Web UI.

---

## Environment Configuration (`.env.example`)

```env
PORT=8000
HOST=127.0.0.1
NVIDIA_API_KEY=your_nvidia_api_key_here
NEMOTRON_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b
```

---

## Authentication & Access

### 1. Getting an Evaluation Token
Obtain an evaluation session token via `POST /api/eval/token`:
```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
```
Returns:
```json
{
  "token": "<random-token>"
}
```
Use this token in the `Authorization: Bearer <token>` header for MCP and authenticated endpoints.

### 2. Test Signup & Login Steps
- **Signup:**
  ```bash
  curl -X POST http://127.0.0.1:8000/api/signup \
    -H "Content-Type: application/json" \
    -d '{"email": "user@example.com", "password": "securepassword123", "diet": "veg", "allergens": [], "city": "Bengaluru"}'
  ```
- **Login:**
  ```bash
  curl -X POST http://127.0.0.1:8000/api/login \
    -H "Content-Type: application/json" \
    -d '{"email": "user@example.com", "password": "securepassword123"}'
  ```
  Returns a session token upon successful authentication.

### 3. Connecting MCP
Connect MCP clients to the streamable HTTP MCP endpoint at `/mcp` using the Bearer token authorization header:
- **Endpoint:** `https://twiggy-balaji.eastasia.cloudapp.azure.com/mcp` (or local `http://127.0.0.1:8000/mcp`)
- **Methods:** `POST` (tool calls) and `DELETE`, with `Authorization: Bearer <token>`. `GET` returns 405.

---

## Evaluation Benchmark & Results

Evaluations run against the intent benchmark suite (`intents.json`) using the strict scorer and the real Nemotron agent (`backend/chat_service.py`), with one message per intent and 1 run each across 25 intents:

| Metric / Stage | Result |
| :--- | :--- |
| **First Run (25 Intents)** | 11 / 25 passed |
| **After Fixes (25 Intents)** | 21 / 25 passed |
| **Constraint Violations** | 0 (both runs) |
| **Latest Average Tool Calls** | 4.36 per intent |
| **Latest Average Latency** | 37.85 seconds |
| **Token Usage (Latest)** | 511,140 input tokens, 29,613 output tokens |
| **Actual Cost** | $0.00 |

### Failure Breakdown
- **Intent 5:** No warning above ₹2,000 threshold.
- **Intent 15:** Item not added / order unfulfilled.
- **Intent 20:** Item not added / order unfulfilled.
- **Intent 23:** Item not added / order unfulfilled.

*(See `DATASET.md` for full dataset details).*

---

## Feature Status & Checklist

- **Done:**
  - Dataset Seeding & IDs (`restaurants.json`/`csv`, `dishes.json`/`csv`, 120 restaurants, 3,000 dishes).
  - Indirect Prompt-Injection Guardrails & Security Scanner (`backend/security.py`).
  - Order Invariants & Re-Confirmation (`backend/security.py`, `backend/tools.py`).
  - Streamable HTTP MCP at `/mcp` (`backend/mcp_server.py`).
  - Genie Web UI (`web/index.html`).
  - Time-based order simulator (`backend/persistence.py`), 10x real time by default.
  - Persistent SQLite Layer (`backend/persistence.py`).
  - Streaming Chat Service backed by NVIDIA OpenAI-compatible API / Nemotron (`backend/chat_service.py`).
- **Partial:**
  - Multi-turn conversational repair (history is sent as text and each message allows up to 8 tool rounds; the eval tests single messages only).
- **Not Done:**
  - External payment gateway integration (simulated order placement only).

---

## Known Limitations
- LLM inference latency varies based on NVIDIA API availability and rate limits (< 40 requests per minute).
- Currency and pricing are fixed to INR (₹) as defined in the static catalog.
- Simulated orders do not execute real financial transactions.

---

## AI Usage Log
- **Claude:** Used for code review, architectural guidance, and debugging fixes.
- **Gemini CLI:** Used as the interactive AI agent for codebase navigation, testing, and implementation.
- **NVIDIA Nemotron (`nvidia/nemotron-3.5-lightning-30b-a3b`):** Used as the primary LLM model powering the chat assistant in `backend/chat_service.py`.
