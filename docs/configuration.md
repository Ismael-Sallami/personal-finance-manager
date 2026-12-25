# Configuration

All configuration lives in environment variables loaded by `app/config.py` via `pydantic-settings` from `.env` at the project root. No personal data, account IDs, or machine paths are hardcoded in the repository.

!!! warning "Production boot guard"
    When `IS_PROD=true`, the application **refuses to start** if `SECRET_KEY` is still the default `dev-insecure-change-me`. Generate a random key with `python -c "import secrets; print(secrets.token_hex(32))"`.

## Environment variables

Every setting defined in `app/config.py`:

| Variable | Description | Default |
|---|---|---|
| `DATABASE_URL` | SQLAlchemy database URL (e.g. `postgresql+psycopg2://...?sslmode=require`). Empty uses local SQLite (`dev.db`). | `""` (empty) |
| `SECRET_KEY` | Signs session cookies (`fm_session`) and signed OAuth state tokens. **Required in production.** | `dev-insecure-change-me` |
| `COOKIE_SECURE` | Send session cookies over HTTPS only (`true` in production). Must be `false` on plain `http://localhost`. | `false` |
| `IS_PROD` | Enables production mode: enforces `SECRET_KEY`, hides `/docs`, `/redoc`, `/openapi.json`, and sends HSTS when `COOKIE_SECURE=true`. | `false` |
| `APP_USER_EMAIL` | Single-user login email created by `python -m scripts.seed`. | `admin@local` |
| `APP_USER_PASSWORD` | Single-user login password hashed with bcrypt by `scripts/seed.py`. | `admin` |
| `REPORT_OWNER` | Display name printed on generated PDF reports and matched against counterparty names during bank sync. | `Account owner` |
| `CURRENCY_SYMBOL` | Currency symbol displayed next to amounts across the web UI, bot, and reports. | `€` |
| `TIMEZONE` | IANA timezone of the in-process APScheduler and of what counts as "today" (e.g. `Europe/Madrid`). | `UTC` |
| `HISTORY_FROM` | First day (`yyyy-mm-dd`) drawn on the history charts, for when the first snapshots were taken before every account was added. Nothing is deleted. | empty (all) |
| `OPENFIGI_API_KEY` | Optional API key for ISIN-to-ticker lookups via OpenFIGI (works unauthenticated at a lower rate limit). | `""` (empty) |
| `TELEGRAM_BOT_TOKEN` | Token from `@BotFather`. Empty disables the `/tg/webhook` router and bot registration. | `""` (empty) |
| `TELEGRAM_CHAT_ID` | Comma-separated allowlist of authorised Telegram chat IDs. Leave empty temporarily during setup to reveal your `chat_id`. | `""` (empty) |
| `TELEGRAM_WEBHOOK_SECRET` | Secret sent as `X-Telegram-Bot-Api-Secret-Token` on webhook updates. | `""` (empty) |
| `PUBLIC_BASE_URL` | Public HTTPS base URL (e.g. `https://your-app.example.com`) used to register the Telegram webhook and Enable Banking callback. | `""` (empty) |
| `USE_SCHEDULER` | Enable the in-process APScheduler (`true` on always-on hosts/Docker Compose; `false` on hosts that sleep). | `false` |
| `TASKS_TOKEN` | Bearer/query token authorising `POST /tasks/*` cron endpoints. Empty disables all task endpoints (`403`). | `""` (empty) |
| `ENTRY_MODE` | Entry ingestion mode: `auto` (bank mode if `EB_*` are set, else manual), `manual` (forces bank sync off), or `bank`. | `auto` |
| `EB_APP_ID` | Enable Banking application UUID used as the JWT `kid` header in bank mode. | `""` (empty) |
| `EB_PRIVATE_KEY` | Contents of the Enable Banking RS256 `.pem` private key (multi-line or `\n`-escaped). | `""` (empty) |
| `BANK_SYNC_FROM` | Lower date cutoff (`yyyy-mm-dd`) for imported bank movements so hand-typed history is not duplicated. Empty defaults to the 1st of the current month. | `""` (empty) |
| `INVESTMENT_BANKS` | Comma-separated substrings matching investment-only platforms (e.g. `trade republic,myinvestor`). Transfers to them count as `Investment`; internal movements are skipped (Trade Republic's feed the portfolio). | `trade republic,myinvestor` |
| `BANK_COUNTRY` | Two-letter ISO country code used when querying Enable Banking ASPSPs and checking beta status. | `ES` |

!!! note "Docker Compose database password"
    `docker-compose.yml` also reads an optional `POSTGRES_PASSWORD` variable (defaulting to `finance`) for the `db` container and constructs the `app` container's `DATABASE_URL` automatically.

## How `ENTRY_MODE` resolves

```python
if entry_mode.strip().lower() == "manual":
    bank_sync_enabled = False
else:
    bank_sync_enabled = bool(eb_app_id.strip() and eb_private_key.strip())
```

- **Manual mode** is active when `EB_APP_ID` or `EB_PRIVATE_KEY` is empty, or when `ENTRY_MODE=manual`.
- **Bank mode** is active when both `EB_APP_ID` and `EB_PRIVATE_KEY` are configured and `ENTRY_MODE` is `auto` or `bank`.

Both modes write to the same `transactions` table—even in bank mode, you can still log cash expenses manually via the web UI or Telegram bot.
