# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

KOLIBRATOR: probabilistic predictions for forex, stocks and football, with an LLM assistant that explains them. Monorepo:
- `services/api`: Python 3.12 FastAPI backend, ARQ worker, quant engines (managed with `uv`)
- `apps/web`: Next.js 15 / React 19 / Tailwind 4 frontend (npm)
- `docker-compose.yml`: TimescaleDB (pg16), Redis, api, worker, web. Config comes from `.env` (template: `.env.example`).
- `Dockerfile` (repo root, root build context, only `services/api` goes in) builds the API/worker image for both docker-compose and Fly.io; `fly.toml` deploys the API as app `kolibrator` (secrets via `fly secrets set`, never in the file) on a free-tier layout: one always-on 512 MB machine with the ARQ worker running inside the API process (`RUN_WORKER_IN_API`), models on the `kolibrator_models` volume. Keep it at one machine. The Fly org must have a credit card: on the free trial Fly stops every machine after 5 minutes (and caps the trial at 2 VM hours), which halts the built-in worker. The image's entrypoint drops root after chowning the volume. TimescaleDB is optional: migration 0001 only creates hypertables when the extension is available (plain Postgres + pgvector works). The website is deployed separately on Vercel from `apps/web`.

Code comments refer to spec sections (`§1.2`, `§7.1`, …) and to delivery phases: 3 = grading, history replay, performance; 4 = watchlists, alerts, settings; 5 = paper trading and betting. All are built.

## Commands

All are in the root `Makefile`. Host targets reach the Docker DB at `localhost:5432`.

```bash
make install            # uv sync (backend deps)
make infra              # start only db + redis in Docker
make migrate-host       # alembic upgrade head against the Docker DB
make migrate            # same, but run inside the api container; `make migrate-sql` prints the SQL
make psql               # psql shell into the Docker DB (user aether, db aether_quant)
make seed               # seed the original core instruments
make universe           # load all ~6.4k US stocks + ETFs, ~290 FX pairs, 42 football competitions
make api                # uvicorn --reload on :8000 (host)
make web                # next dev on :3000
make up / make down     # full stack in Docker

make test               # unit tests
make test-all           # unit + guardrails tests
make test-integration   # needs Postgres running (make infra)
make lint               # ruff check + mypy app (strict)
make web-build          # tsc --noEmit + eslint + next build (never while `next dev` runs: both write .next)
make types              # regenerate apps/web/src/lib/types.generated.ts from the FastAPI OpenAPI schema

make train-forex | train-stocks | train-sports   # train models, write artifacts, register them in the DB
                                                 # (train-sports --sync also downloads results/fixtures)
```

Single test: `cd services/api && uv run pytest tests/unit/test_devig.py::test_name -q`
`tests/conftest.py` sets a test `JWT_SECRET_KEY`. Tests marked `integration` (in `tests/integration/`) need Postgres. Running scripts or the API from the host needs `DATABASE_URL`/`REDIS_URL` pointed at localhost. The Makefile targets set them, so copy those env vars when you run a script by hand.

## Backend architecture (`services/api/app`)

**Request flow for predictions:** `api/v1/*` routers → `services/analysis.py` (`analyze_forex`/`analyze_stocks`/sports) → loads data via `services/data_sync.py` and `services/providers.py` → loads the active model through `engines/common/registry.get_active_model` → runs the domain engine (`engines/{forex,stocks,sports}/engine.py`) in a thread → returns an `EngineResult` (`engines/common/result.py`) → persisted as a `Prediction`. A prediction is only saved when a deployed model exists. Without one, the result is returned but not stored.

**Engines:**
- `engines/common/walkforward.py`: LightGBM trained with expanding-window folds and an embargo gap. Calibration is out-of-fold isotonic (`calibration.py`). Reported metrics come from the last unseen fold.
- `engines/common/abstention.py`: deterministic data-quality score, model-confidence score and the abstention gate (`MIN_DATA_QUALITY = 0.65`). Engines must abstain instead of guessing.
- `engines/common/registry.py`: `ModelArtifact`s are joblib files under `services/api/artifacts/models/<domain>/<model>/<version>.joblib` (gitignored, mounted into Docker). Each has a `model_registry` DB row. Only one row is active per domain/model. On load, the artifact's feature-schema hash must match the row's hash.
- Sports uses Dixon-Coles (`dixon_coles.py`) and bookmaker odds de-vigging (`devig.py`).
- **No look-ahead:** features may only use data available at prediction time. For example, fundamentals are filtered by `filing_date`, not `period_end`, and only completed bars are used. `tests/unit/test_leakage.py` enforces this. Keep it passing when you change features.

**Universe (`services/universe.py`, `scripts/sync_universe.py`):** every listed instrument can be analysed on demand (its bars are fetched at analysis time), but only the *core* lists (`CORE_FX`, `CORE_STOCKS`) are kept warm by the worker and used for training. Never loop over `list_instruments("STOCK")` in jobs: it is thousands of rows and the Twelve Data free plan is 8 req/min, 800/day. `/instruments` returns the core list without `q` and searches the full listing with it.

**Providers (`providers/`):** Twelve Data (FX/stocks), FMP (fundamentals; free plan returns 402), football-data.co.uk (`footballdata.py`: free CSV results, xG, fixtures and odds for ~37 leagues; kick-off times are UK time converted to UTC), The Odds API (`oddsapi.py`: the `/events` fixture listing is free, `/odds` costs 2 credits; monthly budget enforced by its token bucket). football-data.org (`footballdataorg.py`, free key `FOOTBALL_DATA_ORG_API_KEY`, 10 req/min, no match minute on the free tier, scores may lag a few minutes) feeds the live goals page. API-Football is legacy (free plan stops at 2024). `base.py` has the Redis token bucket, circuit breaker and read-through cache: on upstream failure the last good payload is served marked `STALE`, with no cached copy `ProviderUnavailable` is raised. Hitting our own limiter raises `LocalRateLimited`; Twelve Data bars opt out of the stale fallback for it (`raise_rate_limited`) so interactive analyses wait for a slot (`INTERACTIVE_WAIT_S`) instead of using an hours-old copy. Adapters never fabricate data.

**Football data model:** teams from football-data are country-scoped (`FD_<COUNTRY>_<NAME>`) so same-named clubs never share a rating. Fixture natural keys are `af_fixture_id`, `fd_key` or `odds_event_id`; a match seen by two sources is merged (`find_fixture`, `merge_fixture_into`). Odds API names are mapped onto football-data names by `oddsapi.match_team` (strict: aliases, club-type-word guard, leftover-word check, reserve markers); when it cannot decide it returns None rather than guess. Cups (UCL/UEL/UECL/LIB/SAU, `family == "oddsapi"`) are never rating-fitted; the engine forecasts them from the de-vigged bookmaker consensus.

**Grading (`evaluation/grader.py`, `services/grading.py`):** an expired, non-abstained prediction is graded with the *same label definition its model trained on* (forex: the bar after `domain_metrics.reference_bar_open` vs `target_threshold`; stocks: `HORIZON_BARS[h]` completed daily bars after the reference day, recovered from `expires_at`; sports: full-time score). Keep the grader in step if you change `make_labels`/`direction_labels` or how `expires_at` is computed. Bars come from Postgres; at most 3 provider fetches per run. `/performance` aggregates over all owners (no rows exposed) and compares Brier with an in-sample base rate; `/predictions/{id}/replay` serves the stored evidence pack unchanged.

**Alerts (`alerts/`):** rules live in `watchlist_items.alert_rules_json` as `{"rules": [...]}`, validated by the `AlertRule` union in `schemas/alerts.py` (`PRICE_CROSS`, `PREDICTION_SIGNAL`, `EVENT_IMMINENT`). `rules.py` is pure; `service.py` evaluates, applies Redis cooldowns (`aq:alert:*`) and fans out through `delivery.py` (in-app `alerts_log` row + Redis pub/sub for `/alerts/stream`, Resend email, Telegram). Telegram pairing uses `getUpdates` polling and a `/start <token>` deep link, so no public webhook is needed. Worker code snapshots ORM rows into plain dataclasses before I/O: a rollback expires loaded objects, and touching one afterwards raises `MissingGreenlet`.

**Paper trading (`paper_trading/`):** simulated ledgers only, amounts in USD. `execution.py` and `betting.py` are pure (fills cross the spread plus slippage, SL beats TP when one bar touches both, limit fills when a later bar trades through, quarter-Kelly stakes capped at 5%, positive EV only, CLV against the sharp book's de-vigged closing price). `service.py` handles prices, margin (open notional / leverage: FX 30, stocks 1, within equity), marks and the equity curve; the `mark_paper` job fills limits, triggers SL/TP from bars after the order and settles bets. Only bars that open after an order count. Placing or closing an order fetches one fresh price; listing reads Postgres only.

**Live goals (`services/live.py`, public `GET /api/v1/live/football`, web `/live`):** no sign-in (an `OPEN_ROUTES` page in `AppShell`), rate-limited per IP, board cached 30 s in Redis (`aq:live:board`) so traffic costs one build. Matches are linked to fixtures by league (`COMPETITION_TO_LEAGUE`), kick-off ±3 h and `match_team` on both the short and official team names; no confident link → no forecast. Only system (ownerless) forecasts are shown; up to 4 are created per build for covered matches before kick-off. Final scores are written back to the fixture so grading runs right after the whistle. The `refresh_live_board` job rebuilds it every 10 min. The free feed has no match clock: `estimate_clock` gives "~67'" from kick-off and the first seen restart after half-time (Redis `aq:live:2h:*`), else an assumed 17-min break.

**Abstention policy:** abstain only for real blockers (no model, a model with no proven edge, data quality < 0.65, imminent high-impact event, no distribution). "No proven edge" = the deployed model's validation Brier does not beat the base rate (`edge_block`/`beats_baseline`): stocks and forex then abstain, football falls back to the de-vigged bookmaker consensus. The stock models currently have no edge (Brier 0.500 vs 0.499 base rate on ~29k unseen cases, for both up/down and beat-the-S&P labels), so stock forecasts abstain until a retrained model passes. A weak separation is issued as a LOW-confidence "slight lean". Football ratings count as stale after 3 days (`RATINGS_MAX_AGE`, −0.40 data quality), so the daily `refit_football_ratings` job must keep running; its CPU-heavy fits run in `asyncio.to_thread` because the worker shares the API process on Fly.

**AI (`ai/`):** `LLM_PROVIDER` selects OpenAI (`OPENAI_MODEL_NAME`) or Anthropic (`LLM_MODEL_NAME`). Prompts are written for non-experts (no jargon). `service.py` streams chat with read-only tools (`tools.py`) and SSE events. The LLM never produces or changes probabilities. It only receives the read-only `PredictionEvidencePack`. `verifier.py` checks every percentage written next to a probability keyword against the evidence or tool results (±0.2pp). Untraceable numbers trigger a correction prompt. These rules are tested in `tests/guardrails/`.

**Worker:** `workers/settings.py` (ARQ): one core FX pair/timeframe every 5 min plus core stocks after the US close (daily Twelve Data budget), football-data + free Odds API fixtures every 3 h, Odds API odds once a day (cups first), a daily Dixon-Coles refit (`engines/sports/training.py`), `grade_predictions` every 15 min, `evaluate_alerts` every 5 min, `refresh_watched` every 30 min, `poll_telegram` every minute, `mark_paper` every 15 min and `refresh_live_board` every 10 min.

**Security:** login (per IP+email, per IP and per email), registration, analyses and AI calls are rate-limited (`core/ratelimit.py`, fail-open on Redis errors). Refresh tokens are single-use: `_consume` claims the jti atomically (SET NX) and fails *closed* without Redis. Predictions are visible only to their owner or when system-owned (`predictions.visible_to`), including through AI tools; every watchlist, alert, settings and paper route is owner-scoped, and paper money moves under a row lock (`with_for_update`). Request models with floats set `allow_inf_nan=False`. Unexpected errors become a generic JSON 500 inside the CORS layer (`main.py`); operator details (missing keys, provider config) are logged, never returned. Behind a hosting proxy uvicorn runs with `--proxy-headers` and `FORWARDED_ALLOW_IPS` so rate limits see real IPs. API and web send security headers; the web CSP lives in `next.config.ts`, which also fails a Vercel build when `NEXT_PUBLIC_API_URL` is unset. User-facing wording: the frontend translates engine codes and reasons via `lib/plain-language.ts`; keep UI text free of internal jargon.

**Other:** async SQLAlchemy 2 + asyncpg. Models live in `db/models`, queries in `db/repositories`, migrations in `alembic/versions`. Auth uses argon2 and JWT. The refresh token is an httpOnly cookie scoped to `/api/v1/auth`; set `COOKIE_SAMESITE=none` when the web app and API are on different sites (e.g. Vercel + Railway). Logging uses structlog. Ruff line length is 100. Math symbols in comments are allowed (RUF001-003 ignored).

## Frontend architecture (`apps/web/src`)

- `lib/types.generated.ts` is generated by `make types`. Do not edit it by hand. Regenerate it after changing backend schemas. `lib/api-types.ts` re-exports the named schema types.
- `lib/api-client.ts`: fetch wrapper with a bearer token that is kept in memory only (Zustand store `stores/auth.ts`). It refreshes the token once, silently, using `credentials: "include"`. `lib/sse.ts` consumes the AI chat stream.
- App Router pages are one per domain (`forex`, `stocks`, `sports`, …). They share the prediction components in `components/prediction/`, and `lib/prediction-view.ts` turns the evidence pack into view data.
- API base URL: `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`).
