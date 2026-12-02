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
- Internal buys/sells inside the investment platform are ignored.
- Use `/invested [platform amount]` to view or set your baseline invested capital before connecting the bank (accepts both `1.500,50` and `1500.50`), and `/balance [name amount]` to manage non-synced accounts (`account`, `savings`, `investment`, `cash`).

!!! note "Precedence in Net Worth"
    In `app/services/aggregation.py`, whenever any account with `kind="investment"` exists, net worth totals use those invested-capital accounts (`invested_capital(db)`) instead of the valued `investments` table (`latest_investments(db)`), and `/banks` omits investment accounts so they are not double-counted. If a platform connector is unavailable or still in beta at Enable Banking, the bot reminds you every 30 days to confirm the amount via `/invested`.
