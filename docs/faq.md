# Frequently Asked Questions

### Why is it single-user?
Personal Finance Manager is intentionally built around one login (`APP_USER_EMAIL` / `APP_USER_PASSWORD`) and a single ledger. Removing multi-tenancy keeps queries, Telegram allowlisting (`TELEGRAM_CHAT_ID`), and deployment simple and auditable.

### Can I switch between Manual mode and Bank mode later?
Yes. Both modes store movements in the same `transactions` table. Starting in Manual mode and adding `EB_APP_ID` / `EB_PRIVATE_KEY` later switches on Bank mode (`ENTRY_MODE=auto`) without losing history. Set `BANK_SYNC_FROM=yyyy-mm-dd` so bank sync does not re-import movements you already logged by hand.

### Will Bank mode overwrite my manually typed entries?
No. Bank movements are tagged with `origin="bank"` and deduplicated by the bank's `external_id`. Even the **replace** option on the web importer only deletes manually entered rows for that month—never bank-synced entries.

### Why does Enable Banking ask me to "link my own accounts" first?
Enable Banking's free **restricted mode** lets you connect only bank accounts you personally own. Before `/connect` can authorise a bank, you must link that bank inside the Enable Banking control panel (*Activate by linking accounts*). Also ensure `PUBLIC_BASE_URL` matches your redirect URL `<PUBLIC_BASE_URL>/bank-sync/callback`.

### Why do banks sometimes return HTTP 429 during sync?
Under PSD2, banks limit background (non-interactive) queries to roughly 4 requests per account per day. Each sync uses 2 queries (balances + transactions), so the app enforces a 4-hour cooldown per bank on manual `/sync` and month-end close runs (`app/services/bank_sync.py`). If a 429 occurs, it is reported cleanly and retried the next day.

### Why are mutual funds kept manual for pricing?
Market pricing via `yfinance` is reliable for listed ETFs, equities, and major crypto pairs, whereas unlisted mutual fund NAVs often lag or fail to resolve. Automatic revaluation (`auto_value`) is therefore opt-in per position: positions without a Yahoo symbol keep their typed or statement value.

### Why did net worth switch from my uploaded broker positions to `/invested`?
In `app/services/aggregation.py`, whenever any `BankAccount` with `kind="investment"` exists (created automatically in Bank mode or via `/invested` / `/balance`), net worth uses those invested-capital totals because PSD2 cannot query market portfolio valuations. If no `"investment"` accounts exist, net worth uses `latest_investments(db)`.

### Why does login fail in production or why won't the app boot?
1. **`RuntimeError: SECRET_KEY is not configured in production`**: When `IS_PROD=true`, you must replace the default `SECRET_KEY`.
2. **Login redirects right back to `/login`**: `COOKIE_SECURE=true` prevents browsers from sending the `fm_session` cookie over plain `http://`. Either serve over HTTPS or set `COOKIE_SECURE=false` for local HTTP testing.

### How do backups handle my password?
Database backups (`POST /tasks/backup` or `python -m scripts.backup dump`) intentionally omit `users.password_hash`. After restoring a backup into an empty database, run `python -m scripts.seed` to recreate the user login from `.env`.
