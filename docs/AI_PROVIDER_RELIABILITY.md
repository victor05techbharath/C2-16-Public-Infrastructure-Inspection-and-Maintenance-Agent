# AI Provider Reliability, Quota Protection & OpenRouter Fallback

## 1. Root-Cause Audit of Previous `ward/agent.py` Implementation

Inspection of the original Gemini client in `ward/agent.py` identified five production reliability & security issues:
1. **API Key in Query String:** `_call_gemini()` passed `GEMINI_API_KEY` via `params={"key": ...}`, risking credential exposure in HTTP tracebacks or proxy access logs.
2. **Zero Retry / Backoff Handling:** `429 RESOURCE_EXHAUSTED` and transient `503`/`500`/network timeouts failed immediately via `res.raise_for_status()`.
3. **No Fallback Provider Path:** Free-tier / quota exhaustion on Gemini caused chat, triage, and photo checks to fail even when a secondary provider key (`OPENROUTER_API_KEY`) was available.
4. **Unsafe Candidate Parsing:** `data.get("candidates", [{}])[0]...` did not classify safety-blocked (`promptFeedback.blockReason`), malformed JSON, or empty-part payloads cleanly.
5. **Unbounded Wait & Payload Size:** Fixed single `timeout=120` without separate connect/read bounds or local prompt-size budget guard.

---

## 2. Implemented Reliability Architecture (`ward/agent.py`)

### A. Provider Endpoint & Authentication Verification
- **Gemini Primary:** Uses `POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` (valid `v1beta` endpoint for `gemini-3.5-flash-lite` and `gemini-2.5-flash-lite`) with key sent **only in header** `x-goog-api-key` (never query strings) and `_sanitize_error_text()` stripping accidental keys/tokens from raised messages.
- **OpenRouter Secondary Fallback:** Uses `POST https://openrouter.ai/api/v1/chat/completions` with `Authorization: Bearer <OPENROUTER_API_KEY>`, translating Anthropic-style message turns, base64 images (`data:image/...;base64,...`), and tool declarations (`type: "function"`) to OpenAI chat-completions format and normalizing responses back into internal `{content: [...]}` blocks.
- **Deterministic Non-AI Fallback:** When `not available()` or when both external providers fail during `/api/agent/chat`, `/api/agent/run`, complaint triage (`run_ai`), or `/api/orders/<id>/check-photo`, WardSense preserves 100% of rule-based risk evaluation, work-order creation, and workflow actions (`ward/app.py`, `ward/service.py`).

### B. Error Classification, Exponential Backoff & Quota Controls
All provider errors inherit from `AIProviderError(requests.RequestException)`, keeping compatibility with existing route exception handlers:

| Condition | Exception Class | Retried? | Triggers OpenRouter Fallback? |
|---|---|---|---|
| HTTP `401` / `403` | `AIAuthError` | No (fail fast) | No (unless `AI_FALLBACK_ON_AUTH_ERROR=1`) |
| HTTP `404` (bad model) | `AIModelNotFoundError` | No | **Yes** |
| HTTP `429` transient RPM rate limit | `AIQuotaError` (`retryable=True`) | **Yes** (honors `Retry-After` or exp backoff + jitter) | **Yes** (after bounded retries) |
| HTTP `429` hard quota (`limit: 0`, `per day`, `daily`, `insufficient_quota`) | `AIQuotaError` (`quota_exhausted=True`, `retryable=False`) | No (avoids wasted quota retries) | **Yes** (immediately) |
| HTTP `408`/`500`/`502`/`503`/`504`, `Timeout`, `ConnectionError` | `AITransientError` | **Yes** (up to `AI_MAX_RETRIES`, default `2`, capped `<= 5`) | **Yes** (after retries exhausted) |
| Invalid JSON, empty `candidates`/`choices`, prompt over cap | `AIResponseError` | No | **Yes** (on provider malformed output) |

### C. Quota & Cost Controls (Configurable via Environment Variables)
- `AI_CONNECT_TIMEOUT_SECONDS` (default `10`), `AI_TIMEOUT_SECONDS` (default `45`) -> tuple `(connect, read)` timeout.
- `AI_MAX_RETRIES` (default `2`, clamped `0..5`), `AI_RETRY_BASE_SECONDS` (`1.0`), `AI_RETRY_MAX_SECONDS` (`8.0`).
- `AI_MAX_PROMPT_CHARS` (default `120000`) & `AI_MAX_OUTPUT_TOKENS` (default `4000`, clamped `256..8192`).
- `AI_CACHE_TTL_SECONDS` (`15` in staging/Render; `0` default for strict non-cached unit calls) -> short TTL deduplication for identical non-tool-result requests.
- `AI_QUOTA_COOLDOWN_SECONDS` (`60` in staging/Render) -> routes requests directly to OpenRouter during active Gemini quota cooldown without burning failed primary calls.

---

## 3. Automated Test Coverage (`ward-asset-sentinel/tests/test_ai_reliability.py`)

All 12 mocked reliability tests executed and passed (`0` live paid external AI API calls required):
- Gemini header auth (zero `?key=` in URL) & provider telemetry.
- `429` transient retry honoring `Retry-After`.
- Hard quota exhaustion (`limit: 0`) bypassing wasted retries and failing over immediately to OpenRouter.
- `503` retry bound + OpenRouter failover.
- `Timeout` bounded retries.
- `404` model-not-found direct failover without retry.
- `401` permanent credential error failing fast + credential string redaction.
- Malformed JSON failover + `SAFETY` block `AIResponseError` classification.
- OpenRouter multimodal & function-calling roundtrip translation.
- Both providers down -> clean Flask `/api/agent/chat` degradation (`200` safe fallback message).
- Duplicate TTL cache hits, active cooldown bypass to OpenRouter, and `PROMPT_BUDGET_EXCEEDED` guard.
