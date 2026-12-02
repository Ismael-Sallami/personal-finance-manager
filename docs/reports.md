# Reports (PDF & Excel)

Personal Finance Manager generates styled PDF reports with embedded `matplotlib` charts (using `reportlab`) and formatted Excel workbooks (`openpyxl`), accessible from both the web **Reports** page (`/reports`) and the Telegram bot.

!!! info "Fast startup via lazy imports"
    `reportlab`, `matplotlib`, and `openpyxl` are imported inside the report functions rather than at module import time. This keeps boot time fast on hosts that sleep, preventing Telegram webhook timeouts (`tests/test_boot_imports.py` enforces this).

---

## PDF reports

All PDF builders live in `app/services/reports/generate.py` and `app/services/reports/pdf.py`, stamped with `REPORT_OWNER` and `CURRENCY_SYMBOL` from `.env`.

| Report | Web endpoint | Telegram command | Contents |
|---|---|---|---|
| **Monthly PDF** | `GET /reports/pdf/monthly?year=Y&month=M` | `/report` or `/report 03/2026` | Income, expenses, savings rate, investment note, month-over-month deltas, consumption vs 3-month average, daily cumulative spending chart (when bank entries exist), category breakdown, top merchants, detected subscriptions, and net worth summary. |
| **Yearly PDF** | `GET /reports/pdf/yearly?year=Y` | `/report 2026` | 12-month cashflow summary (income vs expenses), annual category breakdown, and total invested amount. |
| **Custom range PDF** | *(via Telegram)* | `/report 01/2026 03/2026` | Aggregated income, expenses, category totals, and invested capital across any start/end month range (`to`, `until`, `-`, `and` connectors supported). |
| **Detailed PDF** | *(via Telegram)* | `/detailed [period]` | Full wealth + cashflow dossier: net worth KPIs, latest investment positions (invested, current value, profit, return %), all bank accounts, expense & income category tables, and monthly cashflow for the period. |
| **Net Worth PDF** | `GET /reports/pdf/net-worth` | *(web download)* | Net worth KPIs, asset split chart across brokers/accounts, investment positions table, and historical net worth evolution chart from `net_worth_snapshots`. |

---

## Excel exports

Excel exports are available on `/reports`:

- **Monthly Excel** (`GET /reports/excel/monthly?year=Y&month=M`): Exports `Expenses_<Month>_<Year>.xlsx` with expenses and income aggregated by category.
- **Yearly Excel** (`GET /reports/excel/yearly?year=Y`): Exports `Yearly_summary_<Year>.xlsx` with month-by-month income/expenses/net and annual expense totals by category.
