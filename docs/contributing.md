# Contributing

Contributions, bug reports, and broker parser additions are welcome. Please keep the repository clean of any personal data, account identifiers, or hardcoded paths.

## Development setup

```bash
git clone https://github.com/Ismael-Sallami/personal-finance-manager.git
cd personal-finance-manager

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-docs.txt
```

Run the test suite:

```bash
python -m pytest -q
```

Build the documentation strictly (warnings fail the build):

```bash
mkdocs build --strict
```

## Engineering conventions

1. **Money is always `Decimal`**: Never use `float` for monetary amounts or quantities in parsers, services, or database columns (`NUMERIC(14,2)` / `NUMERIC(20,8)`).
2. **Keep startup fast (lazy heavy imports)**: `tests/test_boot_imports.py` asserts that importing `app.main` does **not** import `pandas`, `matplotlib`, `reportlab`, `openpyxl`, or `pdfplumber`. Import heavy libraries inside the functions that need them.
3. **Business logic lives in `app/services/`**: Keep `app/routers/` thin (form validation, CSRF checks, calling services, rendering templates) so the web UI, Telegram bot, and PDF reports share identical calculations.
4. **No personal data**: Tests and documentation must use neutral synthetic examples only—never real names, IBANs, emails, cities, or account IDs.

## Adding a new broker parser

1. Create `app/services/parsers/<broker>.py` implementing `parse(content: bytes) -> ParseResult`. Never raise on malformed files; return errors in `ParseResult.warnings`.
2. Register the module path in `PARSER_MODULES` inside `app/services/parsers/dispatch.py`.
3. If the broker's statement calculates realised/unrealised P&L differently, add a branch in `total_profit()` inside `app/services/pnl.py`.
4. Add unit tests using a small synthetic fixture following `tests/test_parsers.py`.
