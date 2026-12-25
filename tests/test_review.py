"""Investing kept apart, typed amounts, backup, webhook and logs."""
import io
import logging
from datetime import date
from decimal import Decimal as D

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import redact
from app.config import settings
from app.models import BankAccount, Transaction, User
from app.services import aggregation as ag
from app.services import backup, bot
from app.services.amounts import read_amount
from app.services.expenses_parse import parse_line
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _last, _msg


def _add(db, cat, kind, amount):
    db.add(Transaction(date=date(2026, 12, 5), year=2026, month=12, category=cat, kind=kind,
                       amount=D(amount), origin="bank", merchant=cat))


@pytest.fixture
def month(db):
    for row in (("Grants", "income", "2000"), ("Groceries", "expense", "900"),
                ("Investment", "expense", "250"), ("investment", "expense", "200"),
                ("Transfer", "transfer", "700")):
        _add(db, *row)
    db.commit()
    return db


def test_investing_is_not_spending_in_any_total(month):
    assert ag.period_totals(month, 2026, 12) == ag.period_totals(month, 2026, None) == (900.0, 2000.0)
    assert ag.range_totals(month, 2026, 1, 2026, 12) == (900.0, 2000.0)
    assert ag.expense_categories_in_range(month, 2026, 12, 2026, 12) == [("Groceries", 900.0)]
    assert ag.cashflow_in_range(month, 2026, 12, 2026, 12)[1:] == ([2000.0], [900.0])
    d = ag.build_dashboard(month, 2026, 12)
    k = d["kpis"]
    assert (k["month_expense"], k["month_saved"], k["month_invested"]) == (900.0, 1100.0, 450.0)
    assert d["charts"]["categories"]["labels"] == ["Groceries"]
    assert d["charts"]["cashflow"]["expenses"][11] == 900.0


def test_investment_note():
    note = ag.investment_note(1100, 450)
    assert "450.00" in note and "650.00" in note
    assert "100.00" in ag.investment_note(350, 450)
    assert ag.investment_note(10, 0) == ""


def test_excel_and_pdf_keep_investing_apart(month, monkeypatch):
    from openpyxl import load_workbook

    from app.routers import reports as rr
    from app.services.reports import generate
    wb = load_workbook(io.BytesIO(rr.excel_monthly(2026, 12, user=None, db=month).body))
    assert [c.value for c in wb["Expenses"]["A"]] == ["Category", "Groceries"]
    assert [[c.value for c in r] for r in wb["Balance"].iter_rows(min_row=3)] == [
        ["Expenses", 900], ["Saved", 1100], ["Of the savings, invested", 450]]
    wb = load_workbook(io.BytesIO(rr.excel_yearly(2026, user=None, db=month).body))
    assert [c.value for c in wb["Monthly summary"][13]] == ["December", 2000, 900, 1100]
    seen = {}
    monkeypatch.setattr(generate.pdf, "yearly_pdf", lambda *a: seen.update(a=a))
    generate.yearly_pdf(month, 2026)
    assert seen["a"][3][11] == 900.0 and seen["a"][5] == 450.0


@pytest.mark.parametrize("text,value", [
    ("1.500,50", "1500.50"), ("1.500", "1500"), ("1,500", "1500"), ("1,500.50", "1500.50"),
    ("1500,5", "1500.5"), ("12.34", "12.34"), ("0.125", "0.125"), ("-1,200", "-1200"),
    ("1.234.567", "1234567"), ("1,234,567.89", "1234567.89"), ("20 €", "20"), ("", None),
    ("abc", None), ("1.2.3", None), ("nan", None), ("inf", None)])
def test_read_amount(text, value):
    assert read_amount(text) == (D(value) if value else None)


def test_amounts_in_the_bot(captured):  # noqa: F811
    assert read_amount("1.500", thousands=False) == D("1.500")  # units
    for line, v in (("Rent: 1,500", "1500"), ("Rent: 1.500,50", "1500.50"),
                    ("Groceries: 8,53+1,000+(2*3)", "1014.53"), ("X: 10/4", "2.50")):
        assert parse_line(line).amount == D(v)
    _run(bot.handle_update(_msg("Rent 1,500")))
    assert "Rent: 1,500.00" in _last(captured)[0]


def test_backup_round_trip(month):
    from scripts.backup import restore
    month.add_all([User(email="a@b.c", password_hash="hash"),
                   BankAccount(name="B", balance=D("12.34"))])
    month.commit()
    copy = backup.export_data(month)
    month.query(Transaction).delete()
    month.query(BankAccount).update({"balance": 0})
    month.commit()
    restore(month, copy)
    month.expire_all()
    assert backup.export_data(month)["tables"] == copy["tables"]
    assert month.scalar(select(User)).password_hash == "hash"  # your access is not lost
    _add(month, "New", "expense", "1")
    month.commit()  # fails on Postgres when the sequences are not reset
    assert month.query(Transaction).count() == 6


def test_a_failed_restore_deletes_nothing(month):
    from scripts.backup import restore
    copy = backup.export_data(month)
    copy["tables"]["transactions"][0]["amount"] = None
    with pytest.raises(Exception):
        restore(month, copy)
    assert month.query(Transaction).count() == 5


TOKEN = "1234567890:" + "A" * 35


def test_the_token_never_reaches_the_logs(monkeypatch):
    import httpx
    monkeypatch.setattr(settings, "telegram_bot_token", TOKEN)
    monkeypatch.setattr(settings, "tasks_token", "cron-key")
    redact.install()
    out = io.StringIO()
    h = logging.StreamHandler(out)
    lg = logging.getLogger("redaction-test")
    lg.addHandler(h)
    try:
        try:
            httpx.Response(400, request=httpx.Request(
                "POST", bot._url("sendDocument"))).raise_for_status()
        except httpx.HTTPStatusError as exc:
            lg.warning("failed: %s", exc)
            lg.exception("trace")
        lg.warning('%s - "%s %s HTTP/%s" %d', "ip", "POST", "/tasks/backup?token=cron-key", "1.1", 200)
    finally:
        lg.removeHandler(h)
    t = out.getvalue()
    assert TOKEN not in t and "cron-key" not in t
    assert "Traceback" in t and "400 Bad Request" in t
    assert '"POST /tasks/backup?token=*** HTTP/1.1" 200' in t


def test_a_failed_backup_does_not_return_the_token(db, monkeypatch):
    import httpx
    monkeypatch.setattr(settings, "telegram_bot_token", TOKEN)
    monkeypatch.setattr(settings, "telegram_chat_id", "999")
    monkeypatch.setattr(httpx, "post", lambda url, **k: httpx.Response(
        400, request=httpx.Request("POST", url)))
    r = backup.backup_to_telegram(db)
    assert r["sent"] is False and r["failures"] and TOKEN not in str(r)


def test_the_webhook_keeps_the_queue_and_does_not_repeat(monkeypatch):
    from app.routers import telegram
    app = FastAPI()  # the real app only mounts the webhook when there is a token
    app.include_router(telegram.router)
    payload, seen = {}, []

    class Client:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass

        async def post(self, url, json):
            payload.update(json)
            return type("R", (), {"status_code": 200, "text": ""})()

    async def handle(u):
        seen.append(u["update_id"])
    with monkeypatch.context() as m:
        m.setattr(bot.httpx, "AsyncClient", Client)
        m.setattr(settings, "public_base_url", "https://x")
        _run(bot.setup_webhook())
    assert payload["drop_pending_updates"] is False
    telegram._SEEN.clear()
    monkeypatch.setattr(settings, "telegram_webhook_secret", "s")
    monkeypatch.setattr(bot, "handle_update", handle)
    c, h = TestClient(app), {"X-Telegram-Bot-Api-Secret-Token": "s"}
    for u in (1, 1, 2):
        assert c.post("/tg/webhook", json={"update_id": u}, headers=h).status_code == 200
    assert seen == [1, 2] and c.post("/tg/webhook", json={"update_id": 3}).status_code == 403
