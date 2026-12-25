# Manual mode

Manual mode is the default when `EB_APP_ID` and `EB_PRIVATE_KEY` are left empty (or when `ENTRY_MODE=manual`). You keep simple expense notes on your phone or computer and paste them into the Telegram bot or the web importer whenever you like.

## Paste syntax

The parser in `app/services/expenses_parse.py` accepts plain lines or bulleted lists (`-`, `*`, `•`, `‣`, `◦`, `▪`, `·`, `–`, `—`) with one item per line:

```text
June
- Groceries: 15-1+3
- Expense: Fuel: 50
• Food: 8,53+1+26.25
Transport: (10+5)*2
- Income: Salary: 1200
```

### Parsing rules

- **Month header**: If the first non-empty line is an English month name (e.g. `June`) without `:`, all entries are assigned to that month of the current year. Otherwise, the current month is used.
- **Prefix (`kind`)**: Start a line with `Expense:` (aliases: `expenses`, `out`, `-`) or `Income:` (aliases: `incomes`, `in`, `+`), case-insensitively. If omitted, the line defaults to `expense`.
- **Categories**: Everything before the last `:` (after stripping the optional kind prefix) is used as the category name.
- **Decimals**: Both `.` and `,` are accepted as decimal separators (the format assumes no thousands separators in expressions, so `8,53` becomes `8.53`).

### Safe arithmetic evaluation

Each amount expression is parsed with Python's `ast` module (`mode="eval"`), never `eval()`:

- Allowed operators: `+`, `-`, `*`, `/`, `//`, `%`, unary `+`/`-`, and parentheses `()`.
- Disallowed: powers (`**`), variable names, function calls, division by zero, and expressions longer than 120 characters.
- Results are quantised to two decimal places as `Decimal`.

## Adding entries via Telegram

Send any multi-line or single-line text directly to your configured Telegram bot:

1. The bot parses the text and replies with a **preview card** showing the target month, each item, any skipped lines, and **Confirm / Cancel** buttons.
2. Pending previews are stored in memory (`_PENDING`, capped at 50 entries). Nothing is written to the database until you tap **Confirm**.
3. Entries for the current month are saved with today's date (so they align with `/pace`); entries for another month are saved on day 1 of that month.

## Adding entries via the Web UI

On the **Expenses** page you can:

- Add individual entries with the quick form (supports the same arithmetic expressions).
- Paste a full list into the **Import preview** form to inspect parsed rows, adjust categories or amounts, and choose between **append** (add to existing entries) and **replace** (clears manually entered rows for that month while preserving any bank-synced movements).

## Tracking cash and account balances

Even without bank sync, you can track bank accounts, savings, and cash:

- **Web UI**: Manage accounts on the **Banks** page.
- **Telegram**:
  - `/bank <name> <balance>` creates or updates a standard account.
  - `/balance <name> <amount>` creates or updates an account and lets you classify its kind (`account`, `savings`, `investment`, or `cash`).
  - `/update` goes through the balances one by one to confirm or correct them.

Every balance change updates today's row in `net_worth_snapshots` so your net worth evolution chart stays current.
