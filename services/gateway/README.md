# C-12 API gateway (PoC)

FastAPI app with login, the Ask endpoint and the single-page UI. The composition root: it wires the model adapters to the context engine. Package `gateway`. The user store, search store and audit writer are injected.

Imports only `usep` and itself (the gateway is the composition root and may import the other services).
See `docs/poc-engineering-context-layer.md` and `docs/poc-handoff-interfaces.md`.

## Settings (environment)

`USEP_SESSION_SECRET` (required: the app does not start without it), `USEP_EMBEDDING_PROVIDER` (`openai`, the default,
`voyage` or `local-hash`), `USEP_OPENAI_API_KEY`, `USEP_VOYAGE_API_KEY`, `USEP_EMBEDDING_MODEL` and
`USEP_EMBEDDING_DIMENSION` (defaults by provider: `text-embedding-3-small` at 512 for `openai`, `voyage-3` at 1024 for
`voyage`; the same model and size embed chunks and questions, and changing either means embedding every chunk again;
the app does not start when the selected provider's key is empty). Upgrading: the default provider changed from
`voyage` to `openai`. A deployment that relied on the old default either sets `USEP_EMBEDDING_PROVIDER=voyage`, or sets
`USEP_OPENAI_API_KEY` and embeds every chunk again under the new profile (the old vectors stay in the old profile's
table and are not used),
`USEP_LLM_PROVIDER` (`anthropic`, `bedrock` or `none`), `USEP_ANTHROPIC_API_KEY`, `USEP_LLM_MODEL`,
`USEP_LLM_JUDGE_MODEL`, `USEP_AWS_REGION`, and `USEP_COOKIE_SECURE` (default true: the session cookie is sent over HTTPS only;
set `false` for local HTTP). `USEP_LLM_MODEL` has a default only for the `anthropic` provider; for `bedrock` it must be set,
or the app stops at start.

Sessions last one hour, then the user logs in again. Five wrong passwords from one address for one user name lock that
pair for 15 minutes (kept in memory of one process). A question is limited to 4,000 characters. A failed search or model
service gives HTTP 503 with the trace ID, not a refusal.

Audit and sessions. The audit writer gets `login`, `login_failed` (a wrong password for a known user; an unknown user
name has no tenant, so it is not audited, only counted for the lockout) and `logout`. `POST /logout` clears the cookie
and refuses that session from then on (kept in memory of one process, so with several workers it still works on the
others until it expires). Model calls go from the adapters straight to the vendor APIs (Anthropic, Bedrock, OpenAI,
Voyage): there is no model gateway in this code, and no per-call audit event other than `model_called`. When the filter
redacts something in a question, the optional `alert_factory` (`usep.ports.alerts.DataProtectionAlerts`) is called with
the counts by kind; without it only the audit count is written.

## Tests

Run from the repository root (no database needed):

```
python -m pytest tests -q --ignore=tests/unit
```

Covered by:

- tests/test_api.py
- tests/test_models.py
- tests/test_architecture.py
