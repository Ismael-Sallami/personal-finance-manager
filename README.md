<p align="center">
  <img src="docs/media/logo.svg" width="120" alt="Personal Finance Manager logo: a gold coin sprouting a leaf">
</p>

# Personal Finance Manager

Self-hosted web app to track expenses, income, investments and net worth, with a
Telegram bot to log entries and pull reports from your phone.

**📖 Documentation: [ismael-sallami.github.io/personal-finance-manager](https://ismael-sallami.github.io/personal-finance-manager/)**

![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.137-009688)
![Tests](https://github.com/Ismael-Sallami/personal-finance-manager/actions/workflows/ci.yml/badge.svg)
[![Documentation](https://img.shields.io/badge/docs-MkDocs%20Material-0d9488)](https://ismael-sallami.github.io/personal-finance-manager/)
![License](https://img.shields.io/badge/license-MIT-green)

---

## Documentation

The full guide is at [ismael-sallami.github.io/personal-finance-manager](https://ismael-sallami.github.io/personal-finance-manager/):
[Getting started](https://ismael-sallami.github.io/personal-finance-manager/getting-started/) ·
[Configuration](https://ismael-sallami.github.io/personal-finance-manager/configuration/) ·
[Manual mode](https://ismael-sallami.github.io/personal-finance-manager/manual-mode/) ·
[Bank mode](https://ismael-sallami.github.io/personal-finance-manager/BANK_SYNC/) ·
[Telegram bot](https://ismael-sallami.github.io/personal-finance-manager/telegram-bot/) ·
[Investments](https://ismael-sallami.github.io/personal-finance-manager/investments/) ·
[Reports](https://ismael-sallami.github.io/personal-finance-manager/reports/) ·
[Scheduled tasks](https://ismael-sallami.github.io/personal-finance-manager/scheduled-tasks/) ·
[Deployment](https://ismael-sallami.github.io/personal-finance-manager/DEPLOYMENT/) ·
[FAQ](https://ismael-sallami.github.io/personal-finance-manager/faq/).

---

## Project status

This app is used privately for real personal finances. This repository is the
public version of it, adapted so anyone can run their own instance: no personal
data, no hardcoded paths, everything driven by environment variables. The code
is the same; only the data is yours.

It is built for **one user**. There is a single login, and every page assumes
the data belongs to that person. That is a deliberate simplification, not a
missing feature.

---

## Two ways to use it

You choose how entries get in. Everything else (reports, net worth, the bot's
summaries) works the same in both.

| | **Manual mode** (default) | **Bank mode** |
|---|---|---|
| Turned on by | leaving `EB_APP_ID` / `EB_PRIVATE_KEY` empty | setting both (`ENTRY_MODE=auto`) |
| How entries arrive | you keep notes on your phone and paste them to the bot (or to the web import) at the end of the month | a daily **read-only PSD2** sync pulls movements and balances from your banks |
| What you do | write `Groceries: 15-1+3` lines | categorise the few new merchants with buttons; the app learns |
| Cash | typed like any entry | still typed by hand |
| Cost | none | a free Enable Banking account in restricted mode |

Both can run at once: bank movements and hand-typed entries live in the same
table, and `ENTRY_MODE=manual` forces the bank features off even if the
credentials are present. Bank mode setup is in
[`docs/BANK_SYNC.md`](docs/BANK_SYNC.md). Bank commands answer "bank sync is
off" while it is not configured.

---

## Demo

The Telegram bot in bank mode, and the website.

**`/pace`: where the month is heading**

![/pace](docs/media/bot-pace.gif)

**`/pending`: categorise a new merchant once, the app remembers**

![/pending](docs/media/bot-pending.gif)

**Automatic month-end close with a chart**

![Month close](docs/media/bot-month-close.gif)

**The website on a phone (made-up data)**

![Home, investments, entries and accounts](docs/media/website.png)

---

## Full project report

A 51-page report walks through the whole project: the design decisions and why
the alternatives were dropped, how each area works, how it is deployed and kept
alive on a free tier, and how a private repository was turned into this public
one without leaking anything.

📄 **[Read the report (PDF)](informe/informe.pdf)** · LaTeX sources in
[`informe/`](informe/)

```bash
cd informe && make        # rebuild it (needs a LaTeX distribution)
```

---

## Features

**Expenses and income**
- Add entries by hand, or paste the notes you already keep on your phone. Each
  line can carry arithmetic (`Groceries: 15-1+3` → 17.00) and it is evaluated
  safely, without `eval`.
- Import preview: fix categories and amounts before saving, then append to the
  month or replace it.
- Monthly and yearly views with category and cashflow charts.

**Website**
- Made for the phone first: tabs at the bottom, light or dark following the device,
  and it can be added to the home screen as an app.
- The same total on Home and Accounts, split into banks, savings, investments and cash.
- Tap an investment to see its cost, average price and units, contribute or correct it.
- Entries by day with search and a filter by category.

**Investments**
- Import statements from **MyInvestor** (CSV), **Trade Republic** (PDF & transactions CSV) and
  **Kraken** (CSV). Each parser returns the same shape, so the rest of the app
  does not care where the data came from.
- Upload Trade Republic (net-worth PDF, transactions CSV) or MyInvestor (orders,
  movements CSV) statements directly to the Telegram bot to track holdings,
  average cost basis, dividends, interest, fees, taxes, and realised gains
  (`/portfolio`, `/returns`, `/adjust`, `/split`).
- Add positions by hand for anything not covered by a parser.
- Automatic revaluation in EUR (converting USD/GBP/GBp, including previous close
  for daily change): give a position a Yahoo symbol, or let it resolve from the
  ISIN and cache on the position, and prices refresh on a schedule.
- Contributions (DCA) and bank-sync contribution splitting: one-off, monthly, or
  automatic splitting/pending assignment when bank transfers arrive at an
  investment platform. Money is `Decimal` everywhere, never `float`.

**Net worth**
- Bank accounts, savings and cash, added as you like.
- Investing is not spending: it is left out of expenses and shown next to the
  savings.
- Net worth = investments + accounts, with a snapshot per day feeding the
  evolution chart.

**Reports**
- Excel: monthly and yearly.
- PDF with embedded charts: monthly, yearly, any range of months, and a net
  worth report.

**Bank mode** (optional, [`docs/BANK_SYNC.md`](docs/BANK_SYNC.md))
- Daily read-only sync of movements and balances through Enable Banking (PSD2,
  Account Information only). No payments, nothing stored at the aggregator.
- Automatic categories: a table of base categories plus rules the app learns
  when you answer `/pending`. Bizum is never auto-classified.
- Transfers between your own accounts are detected and excluded from every sum.
- Refunds (money coming in under an expense category) subtract from that
  expense instead of inflating income.
- Month pace and projection, comparison with last month, top merchants,
  subscription detection with price-rise alerts, unusual-charge alerts and
  monthly budgets with 80 % / 100 % warnings.
- Warning before each bank consent expires, and an automatic month-end close
  with a chart.

**Telegram bot**
- Six commands and a fixed row of buttons: `/menu`, `/money`, `/month`,
  `/pending`, `/settings`, `/web`.
- Type an amount and tap the category; undo with one tap. Pasted notes get a
  Confirm/Cancel preview before anything is saved.
- All your money on one screen, in the chat or full screen (Telegram Mini App).
- Asks once a month for the balances no bank can read, and asks before counting
  twice something you typed and the bank also brought.
- Summaries, net worth, balances, categories, cashflow and PDF reports on
  demand.
- Weekly database backup delivered to your own chat.

---

## Stack

| Layer | Choice |
|---|---|
| Web | FastAPI, Jinja2 |
| UI | Plain CSS and JavaScript, no build step; Chart.js (self-hosted, no CDN) |
| Data | SQLAlchemy 2, Alembic, Postgres or SQLite |
| Auth | bcrypt, signed session cookie, CSRF tokens |
| Reports | openpyxl, reportlab, matplotlib |
| Market data | yfinance, OpenFIGI |
| Jobs | APScheduler, or any external cron |

---

## Quick start

```bash
git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
cd personal-finance-manager

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then edit it
python -c "import secrets; print(secrets.token_hex(32))"   # SECRET_KEY
```

Create the schema and the user:

```bash
alembic upgrade head          # creates the tables
python -m scripts.seed        # creates the user from .env
```

Run it:

```bash
uvicorn app.main:app --reload
# http://localhost:8000  -> sign in with APP_USER_EMAIL / APP_USER_PASSWORD
```

With `DATABASE_URL` empty the app uses a local SQLite file (`dev.db`), which is
enough to try everything. Set it to a Postgres URL for real use.

---

## Configuration

Everything lives in `.env`. Nothing here is baked into the code.

| Variable | What it does | Default |
|---|---|---|
| `DATABASE_URL` | Postgres URL. Empty means local SQLite. | empty |
| `SECRET_KEY` | Signs the session cookie. **Required in production.** | insecure dev value |
| `COOKIE_SECURE` | `true` sends the cookie over HTTPS only. | `false` |
| `IS_PROD` | `true` hides `/docs` and enables HSTS. | `false` |
| `APP_USER_EMAIL` | Login email, created by `scripts/seed.py`. | `admin@local` |
| `APP_USER_PASSWORD` | Login password for the seed script. | `admin` |
| `REPORT_OWNER` | Name printed on generated reports. | `Account owner` |
| `CURRENCY_SYMBOL` | Symbol shown next to every amount. | `€` |
| `TIMEZONE` | IANA timezone of the scheduled jobs and of "today". | `UTC` |
| `HISTORY_FROM` | First day (`yyyy-mm-dd`) drawn on the history charts. | empty (all) |
| `OPENFIGI_API_KEY` | Optional key for ISIN lookups (works without one). | empty |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather. Empty disables the bot. | empty |
| `TELEGRAM_CHAT_ID` | Allowlist of chat ids, comma separated. | empty |
| `TELEGRAM_WEBHOOK_SECRET` | Secret Telegram echoes back on every update. | empty |
| `PUBLIC_BASE_URL` | Public URL used to register the webhook. | empty |
| `USE_SCHEDULER` | `true` only on always-on hosts. | `false` |
| `TASKS_TOKEN` | Authorises `/tasks/*`. Empty disables those endpoints. | empty |
| `ENTRY_MODE` | `auto` (bank if `EB_*` are set), `manual` or `bank`. | `auto` |
| `EB_APP_ID` | Enable Banking application id (bank mode). | empty |
| `EB_PRIVATE_KEY` | Content of the application's `.pem` (bank mode). | empty |
| `BANK_SYNC_FROM` | Do not import movements before this date (`yyyy-mm-dd`). | start of the month |

---

## Deployment

Two supported paths, both covered in detail in
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

**Self-hosted with Docker Compose** — the app plus its own Postgres:

```bash
cp .env.example .env
docker compose up -d
docker compose exec app alembic upgrade head
docker compose exec app python -m scripts.seed
```

**Managed host plus managed Postgres** — `render.yaml` and `fly.toml` are
included as blueprints. Set the secrets in the provider dashboard, then run
`alembic upgrade head` once from the shell.

In production set `COOKIE_SECURE=true` and `IS_PROD=true`, and never keep the
default `SECRET_KEY`: the app refuses to boot with it.

---

## Keeping it alive on a free tier

Free hosting sleeps the app after ~15 minutes without traffic, and free managed
databases pause after several days without queries. If the app is asleep, the
Telegram webhook arrives while the process is still booting and the message is
dropped, so the bot looks broken.

Three pieces prevent it:

| Piece | What it does | Where it runs |
|---|---|---|
| Uptime monitor | `GET /health/db` every 5 minutes | UptimeRobot or similar |
| Task cron | `POST /tasks/*` on a schedule | cron-job.org, GitHub Actions |
| Backup | `POST /tasks/backup` weekly | same cron |

**The two health endpoints are not interchangeable:**

- `/health` always answers and never touches the database. This is the host
  healthcheck. If it failed during a short database outage, the host would tear
  down the deployment.
- `/health/db` runs `SELECT 1` and answers **503** when the database is silent.
  This is the one the monitor should ping: the same request keeps the app awake
  **and** the database alive, and a paused database raises an alert instead of
  going unnoticed.

Recommended cron jobs:

| Job | When |
|---|---|
| `POST /tasks/prices` | daily, 03:00 |
| `POST /tasks/snapshot` | daily, 23:00 |
| `POST /tasks/backup` | weekly |
| `POST /tasks/contributions` | 1st of the month, 06:00 |
| `POST /tasks/reminder` | days 28 to 31, 20:00 (it only sends on the last day; `?force=1` sends anyway) |
| `POST /tasks/banksync` | daily, 08:00 (bank mode only) |

The token goes in the `X-Tasks-Token` header or as `?token=`. **On cron-job.org
use `?token=`**: custom headers are not forwarded and the endpoint answers 403
with no further hint. With curl or GitHub Actions the header works and is
preferable, since the token never ends up in a URL. Always use `https://`, or
the redirect will drop the POST body.

### Backups

`POST /tasks/backup` dumps the database to gzipped JSON and sends it to your
Telegram chat. That is the point: the copy lives outside the database provider,
so a paused or deleted project does not take your history with it.

By hand:

```bash
python -m scripts.backup dump                    # finance_backup_<date>.json.gz
python -m scripts.backup restore copy.json.gz    # dry run, writes nothing
python -m scripts.backup restore copy.json.gz --write
```

Restoring **deletes** the tables present in the file before inserting. The
backup never contains `users.password_hash`, so after restoring into an empty
database recreate the user with `python -m scripts.seed`.

---

## Telegram bot

Create a bot with [@BotFather](https://t.me/botfather), put the token in
`TELEGRAM_BOT_TOKEN`, your chat id in `TELEGRAM_CHAT_ID`, and set
`PUBLIC_BASE_URL`. The webhook registers itself on every boot.

| Command | What it returns |
|---|---|
| `/menu` | Summary and fixed buttons |
| `/money` | All your money, grouped |
| `/month [mm/yyyy]` | The month, with buttons to browse and drill down |
| `/settings` | Budgets, categories, banks, reports |
| `/update` | Confirm the balances no bank can read |
| `/web` | The website, and how to add it to your phone |
| `/summary [mm/yyyy]` | Income, expenses, savings, net worth |
| `/net [period]` | Income, expenses and net, any range |
| `/portfolio` | Market-valued holdings, return %, today's change, and chart |
| `/returns` | Dividends, interest, and realised gains by year |
| `/split <platform> <asset amt>...` | Split bank contributions automatically across holdings |
| `/adjust <platform> <asset> <val> [gain]` | Adjust a holding from current value and optional gain (€ or %) |
| `/networth` | Investments and accounts |
| `/banks`, `/bank <name> <balance>` | Read or update balances |
| `/expenses [mm/yyyy]` | Expenses by category |
| `/cashflow [yyyy]` | Income vs expenses per month |
| `/savings [mm/yyyy]` | Savings of the period |
| `/report [period]` | PDF with charts |
| `/detailed [period]` | Full PDF: net worth, categories, cashflow |
| `/pace` | Spent so far, projection and comparison with last month |
| `/merchants [mm/yyyy]` | Where the money goes |
| `/subscriptions` | Detected monthly charges and yearly cost |
| `/pending` | Categorise new movements with buttons (it learns) |
| `/budget [category amount]` | Show budgets or set one (`0` removes it) |
| `/categories` | Your categories and the base ones created on their own |
| `/sync`, `/connections` | Bank mode: fetch now, connected banks and days left |
| `/connect`, `/disconnect` | Bank mode: connect, renew or revoke a bank |

Typing `/` suggests only `/menu`, `/money`, `/month`, `/pending`, `/settings`, `/web`;
the rest still work when typed and are reachable from buttons.

A bare amount asks for the category; any other text is read as expense lines and
previewed before saving.

---

## Security

- Password hashed with **bcrypt**; session in a signed `httponly` cookie with
  `samesite=lax` (plus `secure` in production). It lasts 30 days and changing the
  password closes every open session.
- Sign in with a single-use, 5-minute code from the bot. Every sign-in is notified,
  with a button that closes all sessions and turns the password off.
- The bot answers nobody until `TELEGRAM_CHAT_ID` is set.
- The Telegram Mini App is read-only and checks Telegram's signature on every request.
- Nothing is loaded from third parties on the website, no script written inside a page
  can run (`script-src 'self'`), and the bot and cron tokens
  are masked in the logs.
- **CSRF token** on every POST form.
- Per-IP sliding window on the login form, so brute force stops after a few
  attempts.
- Uploads limited to 8 MB and filtered by extension.
- Pasted arithmetic is parsed with `ast`, never executed.
- Security headers on every response: CSP, `X-Frame-Options: DENY`, `nosniff`,
  `Referrer-Policy`, and HSTS in production.
- API docs hidden when `IS_PROD=true`.
- No personal data in the code: it all comes from `.env`.

---

## Tests

```bash
python -m pytest -q
```

They cover the broker parsers, the P&L maths in `Decimal`, the paste parser,
aggregation, the bot, the task endpoints, backups and the health contracts.

`tests/test_boot_imports.py` deserves a note: it asserts that importing
`app.main` does **not** pull in pandas, matplotlib, reportlab, openpyxl or
pdfplumber. Those add seconds to startup and are only needed when a report is
generated or a statement is uploaded. If that test fails, a heavy import has
crept to the top of a module: move it inside the function that uses it.

---

## Project structure

```
app/
  main.py       config.py  db.py  models.py  auth.py  security.py  templating.py
  format.py     scheduler.py
  routers/      dashboard, expenses, investments, banks, reports, tasks,
                telegram, auth_routes, bank_sync
  services/
    parsers/    myinvestor, traderepublic, kraken, dispatch
    reports/    excel.py  pdf.py  charts.py  generate.py
    investments_view.py  balances.py  duplicates.py  amounts.py  web_access.py
    aggregation.py  pnl.py  prices.py  symbol_lookup.py  contributions.py
    backup.py   bot.py     bot_portfolio.py  extractos.py  expenses_parse.py
    bank_sync.py  enablebanking.py  insights.py  bot_banks.py
  templates/    static/
migrations/     Alembic
scripts/        seed.py  backup.py
tests/
docs/           ARCHITECTURE.md  DEPLOYMENT.md  BANK_SYNC.md
informe/        LaTeX sources of the project report + informe.pdf
```

---

## License

MIT. See [LICENSE](LICENSE).
