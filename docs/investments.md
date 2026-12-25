# Investments

Personal Finance Manager supports both **valued portfolios** (positions imported from broker statements or added manually, revalued at market prices) and **invested-capital tracking** (for bank-mode setups where investment platforms are tracked by cash sent/returned).

All monetary amounts and quantities use `Decimal` (`NUMERIC(14,2)` and `NUMERIC(20,8)` in SQLAlchemy)—floating-point arithmetic is never used for money.

---

## Valued portfolio (Web UI)

Manage positions from the **Investments** page (`/investments`):

### Broker statement parsers

Upload statements directly in the web UI. Parsers are loaded lazily when a file is uploaded (keeping app startup fast):

| Broker | Format | Parser module | P&L calculation (`app/services/pnl.py`) |
|---|---|---|---|
| **MyInvestor** | CSV | `app/services/parsers/myinvestor.py` | `(current_value + withdrawn) - invested`. If sold and `withdrawn > 50%` of `invested`, `current_value` is excluded so redemptions are not double-counted. |
| **Trade Republic** | PDF | `app/services/parsers/traderepublic.py` | `(current_value - invested) + realised_pnl` (preserves P&L already realised on partial sells). |
| **Kraken** | CSV | `app/services/parsers/kraken.py` | `current_value - invested` (net invested). |

After uploading, an **Import preview** screen lets you inspect and edit every parsed position before saving a `BrokerImport` snapshot.

### Manual positions & opt-in market pricing

You can also add or edit positions manually without a statement. Automatic revaluation (`auto_value`) is **opt-in**:

- **ETFs, shares, and crypto**: Tick auto-pricing or provide a Yahoo Finance symbol (e.g. `VWCE.DE`). If left blank, `app/services/symbol_lookup.py` attempts to resolve:
  1. **Crypto pairs** (`BTC/EUR` → `BTC-EUR`, `ETH`, `SOL`, etc. via `CRYPTO_EUR` in `app/services/prices.py`).
  2. **ISIN lookup**: First probes `yfinance.Search(isin)` preferring EUR-quoted venues (`.F`, `.DE`, `.MC`, `.AS`, `.MI`, `.PA`, `.BR`, `.LS`, `.VI`, `.SW`), then falls back to the [OpenFIGI v3 mapping API](https://www.openfigi.com/api) (`OPENFIGI_API_KEY` optional).
- **Mutual funds**: Kept manual by design unless you explicitly assign a symbol, since fund NAV feeds on Yahoo can lag or be unavailable.

Clicking **Refresh prices** (or running the `prices` scheduled task) fetches latest prices via `yfinance` and updates `current_value = quantity * price` and `profit` for every latest position with `auto_value=True`.

### Contributions (DCA)

`app/services/contributions.py` tracks accumulated cost (`invested`) across three paths:

1. **Initial value** when creating or importing a position.
2. **One-off contribution** (`+ contribute` button on `/investments`): adds `amount` to `invested` (and optional `units` to `quantity`), then revalues via market price if `auto_value` is active, or adds `amount` to `current_value` if manual.
3. **Monthly contribution**: Set a `monthly_contribution` on any position. The `contributions` scheduled job (1st of each month at `06:00`) applies it automatically and updates today's `net_worth_snapshots` row.

---

## Invested capital in Bank mode (`/invested` & `/balance`)

PSD2 bank feeds only expose cash movements and cash balances, not the market value of external ETFs or funds. When you use Bank mode with `INVESTMENT_BANKS` (default `trade republic,myinvestor`) or assign a connected bank the **Investment** role:

- Transfers sent from spending accounts to an investment platform are classified as an **Investment** expense and added to that platform's `BankAccount` of kind `"investment"`.
- Money returned from the platform subtracts from its invested capital (floored at `0`).
- Internal buys/sells inside the platform are ignored, except Trade Republic's: they are classified on their own when clear and asked in `/pending` otherwise.
- Investing is never counted as spending: it is left out of expenses and shown next to the savings.
- Use `/invested [platform amount]` to view or set your baseline invested capital before connecting the bank (accepts both `1.500,50` and `1500.50`), and `/balance [name amount]` to manage non-synced accounts (`account`, `savings`, `investment`, `cash`).

!!! note "Precedence in Net Worth"
    In `app/services/aggregation.py`, `portfolio.investment_values(db)` combines market-valued holdings (when a platform has positions) and invested-capital accounts (only for platforms without positions), so platforms are never double-counted. Legacy zero-unit rows are ignored once real holdings exist. If a platform connector is unavailable or still in beta at Enable Banking, the bot reminds you every 30 days to confirm the amount via `/invested`.

---

## Market-valued portfolio in Telegram (`/portfolio`, `/returns`, `/split`, `/adjust`)

In addition to the web UI, `app/services/extractos.py`, `app/services/portfolio.py`, and `app/services/bot_portfolio.py` let you keep a full market-valued portfolio directly from Telegram:

### Uploading broker statements

Send a PDF or CSV (up to 5 MB, owner allowlist required) directly in chat. Format detection is deterministic by content/headers (no AI):

| Platform | File | Effect |
|---|---|---|
| **Trade Republic** | Net-worth statement (PDF) | Replaces current holdings (`Investment`) with exact units and links cost basis from stored events. |
| **Trade Republic** | Transactions export (CSV) | Appends buys, sells, dividends, interest, fees, taxes, and deposits/withdrawals to `investment_events` (deduplicated) and recalculates average cost for matching positions. |
| **MyInvestor** | Orders / movements (CSV `;`) | Appends historical events to `investment_events`. Units are calibrated via `/adjust` or `/split`. |

### Portfolio commands and pricing

- **`/portfolio`**: Grouped holdings tables (`<pre>`) per platform with current value, return %, and today's change (`current_price - previous_price`), plus inline buttons for **Returns**, **Chart** (donut PNG), **Refresh prices**, **Split**, and **How to update**. Assets with partial sells display an asterisk (`*`) noting that the average-cost return is approximate and realised gains are shown in `/returns`.
- **`/returns`**: Total and year-by-year breakdown of dividends, interest, realised gains (average cost), fees, and taxes, plus per-asset realised sales.
- **`/split <platform> <asset amount>...`**: Configures how detected bank contributions to a platform are automatically split across holdings at that day's EUR price (otherwise contributions become `pending` in `/pending` so you can assign them with buttons or by typing amounts/new stock names).
- **`/adjust <platform> <asset> <value> [gain | gain%]`**: Calibrates a holding's units and cost basis from today's market value and optional gain in EUR or percentage (useful for mutual funds whose CSVs omit switches).
- **EUR valuation & symbol resolution**: `portfolio.quote()` (using `yfinance==1.8.0`) fetches current price and previous close, falls back to 10-day close history for mutual funds, and converts USD/GBP/GBp quotes to EUR. Symbols are resolved via `app/services/symbol_lookup.py` (ISIN search) and cached on each position; `SYMBOLS` in `app/services/portfolio.py` is intentionally empty in the public repository.
