# Telegram bot

The Telegram bot runs over standard HTTP webhooks (`POST /tg/webhook`) using `httpx`—no polling loop or third-party Telegram SDK required.

## Setup

1. Create a bot with [@BotFather](https://t.me/botfather) and copy the token into `TELEGRAM_BOT_TOKEN`.
2. Leave `TELEGRAM_CHAT_ID` empty temporarily, boot the app with `PUBLIC_BASE_URL` set to your HTTPS URL, and send any message to the bot. Because the allowlist is empty in setup mode, the bot replies with your numeric `chat_id`.
3. Set `TELEGRAM_CHAT_ID` to your `chat_id` (comma-separated if you want multiple chats) and generate a `TELEGRAM_WEBHOOK_SECRET`:

    ```bash
    python -c "import secrets; print(secrets.token_hex(16))"
    ```

On every boot, `app/main.py` calls `setup_webhook()` (with `secret_token`) and `setup_commands()` so typing `/` in Telegram shows autocomplete for all 32 commands.

---

## Command reference

Every command registered in `COMMANDS` (`app/services/bot.py`):

| Command | Arguments / Example | Description |
|---|---|---|
| `/menu` | `/menu` | Opens the inline button menu (`/start` also opens it). Shows bank buttons when bank sync is enabled. |
| `/summary` | `/summary` or `/summary 03/2026` | Income, expenses, savings, current pace (for the current month), and net worth breakdown. |
| `/pace` | `/pace` | Consumption spent so far this month, end-of-month projection, 3-month average comparison, and top category deltas vs last month on the same day. |
| `/expenses` | `/expenses` or `/expenses 03/2026` | Expenses grouped by category (plus a warning if any category ended negative from refunds). |
| `/income` | `/income` or `/income 2026` | Income grouped by category for a month or full year. |
| `/merchants` | `/merchants` or `/merchants 03/2026` | Top 10 merchants by consumption spend for the period. |
| `/subscriptions` | `/subscriptions` | Detected recurring monthly charges (3+ charges spaced 25–35 days apart) with monthly and yearly totals, flagging price increases. |
| `/pending` | `/pending` | Interactive wizard to resolve advance Bizum matches, mirror transfer pairs, unknown IBAN destinations, and uncategorised movements. |
| `/categories` | `/categories` | Lists your active expense/income categories (count and month spend) plus built-in base categories created automatically on match. |
| `/move` | `/move` or `/move amazon` | Paginated list of classified entries to reassign their category, mark as transfer, or send back to `/pending` (updates the learned rule). |
| `/breakdown` | `/breakdown` or `/breakdown 03/2026 Groceries` | Itemised transaction list for a period and optional category/merchant filter, or an interactive category picker when no filter is given. |
| `/budget` | `/budget` or `/budget Eating out 150` | View monthly budget progress bars, create/update a monthly limit (triggers alerts at 80% and 100%), or pass `0` to remove a budget. |
| `/net` | `/net 01/2026 03/2026` | Income, expenses, and net balance for a month, year, or range (`mm/yyyy mm/yyyy`, `to`, `until`, `-`, `and`). |
| `/savings` | `/savings` or `/savings 03/2026` | Net savings for the month or year, calling out how much was invested separately. |
| `/cashflow` | `/cashflow` or `/cashflow 2026` | Month-by-month income vs expenses summary for the year. |
| `/portfolio` | `/portfolio` | Market-valued portfolio per platform with return %, today's change, and action buttons. |
| `/returns` | `/returns` | Dividends, interest, realised gains, fees, and taxes by year. |
| `/split` | `/split MyInvestor EM 50 SP500 100` | View or set how bank contributions to a platform are split automatically. |
| `/adjust` | `/adjust MyInvestor MSCI 1500 200` | Adjust a position's units and cost basis from today's value and optional gain (€ or `%`). |
| `/networth` | `/networth` | Combined net worth: either grouped account balances (when invested capital accounts exist) or valued investment positions + bank balances. |
| `/balance` | `/balance` or `/balance Cash 200` | Lists accounts grouped by kind (`account`, `savings`, `investment`, `cash`). Creating a new name prompts for its kind via inline buttons. |
| `/prepaid` | `/prepaid spotify 12 12/2026` | Lists prepaid plans or creates one so upfront annual Bizums are amortised as monthly refunds (`total / months`). |
| `/invested` | `/invested` or `/invested MyInvestor 1500` | Shows or manually updates invested capital per investment platform (supports `1.500,50` and `1500.50`). |
| `/banks` | `/banks` | Lists non-investment accounts and total liquid balance. |
| `/bank` | `/bank Savings 1500` | Creates or updates an account balance by hand and refreshes today's net worth snapshot. |
| `/sync` | `/sync` | *(Bank mode)* Triggers a bank sync immediately (respects the 4-hour per-bank cooldown). |
| `/connections` | `/connections` | *(Bank mode)* Shows connected banks, consent days left, last sync date, and buttons to change bank role (`main`, `secondary`, `investment`, `savings`). |
| `/connect` | `/connect` or `/connect country PT` | *(Bank mode)* Generates a read-only Enable Banking authorisation link, or opens country selection and bank search. |
| `/disconnect` | `/disconnect` | *(Bank mode)* Prompts for confirmation, revokes the session at Enable Banking, and keeps already imported movements. |
| `/report` | `/report 01/2026 03/2026` | Generates and sends a PDF report with charts (monthly, yearly, or custom month range). |
| `/detailed` | `/detailed 2026` | Generates and sends the comprehensive PDF report (net worth, positions, accounts, categories, cashflow). |
| `/help` | `/help` | Displays the compact command summary and free-text paste example. |

---

## Interactive workflows

### Inline menu (`/menu`)

`/menu` renders an inline keyboard grouped by **This month** (`Summary`, `Pace`, `Net`), **Breakdown** (`Expenses`, `Income`, `Breakdown`, `Merchants`, `Categories`), **Planning** (`Subscriptions`, `Budgets`), **Portfolio** (`Portfolio`, `Returns`), **Wealth** (`Net worth`, `Balances`, `Cashflow`), **Bank sync** (only visible when bank mode is active: `Pending (N)`, `Move`, `Sync`, `Connections`, `Connect bank`), and **Reports** (`PDF report`, `Detailed PDF`).

### Free-text expense logging

Sending plain text without a leading `/` is parsed as expense/income lines (for example `Groceries: 15-1+3`). The bot responds with a **Confirm / Cancel** card before writing anything to the database.

### The `/pending` wizard

When bank sync imports movements that do not match a base category or learned rule, `/pending` walks you through a priority queue in a single self-updating card:

1. **Advance Bizums**: If incoming Bizums match the key of a charge that arrived later, asks whether to subtract them as refunds from that charge.
2. **Mirror transfer pairs**: If the same amount leaves one account and enters another within 3 days, asks *"Is this the same money moving between your accounts?"*. Confirming converts both sides to `transfer`; declining marks them reviewed so you are not asked again.
3. **Unknown IBAN transfers in your name**: If a transfer has your name (`REPORT_OWNER`) to an unrecognised IBAN, lets you save `iban:<IBAN>` as an investment contribution or an internal transfer.
4. **Uncategorised movements**: Shows date, account, merchant, amount, and whether a rule will be learned (`pattern_of(...)`). Bizum movements never auto-learn a rule. You can pick a suggested category, tap **Other** to type a new category name, mark as **My own transfer**, **Skip**, or mark incoming money as a **Refund**.

### Refunds & headroom protection

Marking an incoming movement as a **Refund** stores it as a negative `expense` in the chosen expense category, reducing that category's net spend instead of inflating income. If subtracting the refund would push that month's category below zero (`NoHeadroom`), the bot blocks it and asks you to pick another category or classify it as income (`Bizum received` / `Other income`). When `/pending` starts, `reopen_negatives_bot()` also sends any existing negative-category refunds back to pending review.

### Prepaid plans (`/prepaid`)

For shared annual subscriptions paid upfront by friends (e.g. a family plan):

```text
/prepaid spotify 12 12/2026 Subscriptions
/prepaid spotify2025 12 12/2025 Subscriptions 210
```

- Incoming Bizums containing the plan's key (4-letter prefix match) are marked `kind="prepaid"` so they do not count as income.
- Each monthly subscription charge automatically receives a matching refund credit of `total / months` (capped at the charge amount). Passing a fixed total at the end skips matching incoming Bizums for historical cycles.
