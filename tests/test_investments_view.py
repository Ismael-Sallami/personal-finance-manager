"""Investments and accounts on the website: the same figures as the bot and the home page."""
import json
import re
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import app.routers.banks as banks_router
import app.routers.expenses as expenses_router
import app.routers.investments as inv_router
from app.auth import require_user
from app.config import settings
from app.db import get_session
from app.main import app
from app.models import BankAccount, Investment, InvestmentEvent, NetWorthSnapshot, Transaction, User
from app.services import balances, contributions, portfolio, prices
from app.services.aggregation import build_dashboard
from app.services.investments_view import view
from app.services.reports import generate
from tests.conftest import make_engine

TODAY = date.today()
X = {"csrf_token": "x"}


@pytest.fixture
def web(monkeypatch):
    db = sessionmaker(bind=make_engine())()
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[require_user] = lambda: User(id=1, email="a@b.c", password_hash="x")
    for r in (inv_router, banks_router, expenses_router):
        monkeypatch.setattr(r, "validate_csrf", lambda *a, **k: True)
    monkeypatch.setattr(portfolio, "quote", lambda s: (D("50"), D("49")))
    yield TestClient(app), db
    app.dependency_overrides.clear()
    db.close()


def _pos(db, asset="Fund A", quantity="10", cost="400", value="500", broker="myinvestor", **k):
    i = Investment(broker=broker, asset=asset, quantity=D(quantity), invested=D(cost),
                   current_value=D(value), withdrawn=D("0"), valued_on=TODAY,
                   profit=D(value) - D(cost), **k)
    db.add(i)
    db.commit()
    return i


def test_old_rows_count_neither_on_the_web_nor_in_the_pdf(web, monkeypatch):
    c, db = web
    _pos(db)
    _pos(db, "Old row", "0", "1000", "0")
    v = view(db)
    assert (v["value"], v["cost"], v["gain"]) == (D("500.00"), D("400.00"), D("100.00"))
    html = c.get("/investments").text
    assert "+100.00 € (+25.00%)" in html and "0E-" not in html and "1 old row not counted" in html
    seen = {}
    monkeypatch.setattr(generate.pdf, "net_worth_pdf", lambda *a, **k: seen.update(invs=a[3]) or b"")
    generate.net_worth_pdf(db)
    assert [i[0] for i in seen["invs"]] == ["Fund A"]


def test_same_total_on_home_accounts_and_investments(web):
    c, db = web
    _pos(db)
    db.add_all([BankAccount(name="Myinvestor", kind="account", balance=D("20")),
                BankAccount(name="MyInvestor", kind="investment", balance=D("9999"))])
    db.commit()
    for url in ("/investments", "/", "/banks"):
        assert '<div class="figure">520.00 €' in c.get(url).text, url
    assert "Old accounts not counted" in c.get("/banks").text


def test_confirm_on_the_web_and_correct_the_units(web):
    c, db = web
    inv = _pos(db)
    c.post("/banks/confirm", data={**X, "key": "pmyinvestor", "balance": "550"})
    assert view(db)["total"] == D("550.00")
    assert "+50.00 €" in c.get("/investments").text  # the adjustment is visible
    data = {**X, "asset": "Fund A", "invested": "400", "current_value": "500"}
    c.post(f"/investments/position/{inv.id}/edit", data={**data, "quantity": "10"})
    assert portfolio.adjustment(db, "MyInvestor")[0] != 1  # same units: it is kept
    c.post(f"/investments/position/{inv.id}/edit", data={**data, "quantity": "11"})
    assert portfolio.adjustment(db, "MyInvestor")[0] == 1
    for bad, error in (("abc", "amount"), ("-5", "balance")):
        r = c.post("/banks/confirm", data={**X, "key": "pmyinvestor", "balance": bad},
                   follow_redirects=False)
        assert r.headers["location"].endswith("error=" + error)


def test_add_with_what_the_app_shows(web):
    c, db = web
    base = {**X, "broker": "traderepublic", "asset": "us5949181045"}
    r = c.post("/investments/exact", data={**base, "value": "100", "gain": "-20"})
    inv = db.scalars(select(Investment)).one()
    assert "Saved" in r.text and inv.isin == "US5949181045"
    assert (inv.quantity, inv.invested, inv.profit) == (D("2"), D("120"), D("-20"))
    assert "Nothing was saved" in c.post("/investments/exact", data={**base, "value": "0"}).text


def test_prices_in_euros_and_a_contribution_is_not_a_loss(web):
    c, db = web
    assert prices.fetch_price("X") == D("50") and prices.fetch_price("") is None
    inv = _pos(db, yahoo_symbol="A", auto_value=True, current_price=D("50"))
    contributions.contribute(db, inv, D("100"))
    assert (inv.quantity, inv.current_value, inv.profit) == (D("12"), D("600"), D("100"))
    c.post(f"/investments/position/{inv.id}/contribute", data={**X, "amount": "50"})
    assert inv.quantity == D("13")


def test_uploading_a_statement_uses_the_bot_reader(web):
    c, _ = web
    r = c.post("/investments/upload", data={**X, "broker": "myinvestor"},
               files={"file": ("odd.csv", b"a;b\n1;2\n")})
    assert "Unrecognised file" in r.text and "&lt;b&gt;" not in r.text


def test_entries_by_day_with_a_real_date_and_cash(web):
    c, db = web
    db.add(Transaction(date=TODAY, year=TODAY.year, month=TODAY.month, category="Transfer",
                       kind="transfer", amount=D("77"), note="Between my accounts"))
    db.commit()
    assert 'name="cash"' not in c.get("/expenses").text  # there is no cash account
    db.add(BankAccount(name="Cash", kind="cash", balance=D("30")))
    db.commit()
    base = {**X, "kind": "expense", "category": "Leisure", "amount": "10",
            "year": TODAY.year, "month": TODAY.month}

    def cash():
        return db.scalar(select(BankAccount.balance))
    c.post("/expenses/add", data={**base, "day_of": TODAY.isoformat(), "cash": "on"})
    assert cash() == D("20")
    past = TODAY.replace(day=1) - timedelta(days=1)  # day 28 to 31: it used to stay at 28
    c.post("/expenses/add", data={**base, "day_of": past.isoformat(), "cash": "on"})
    assert cash() == D("20")  # another month: cash is not touched
    assert db.scalar(select(Transaction).where(Transaction.date == past)) is not None
    html = c.get("/expenses").text
    assert 'name="cash"' in html and 'data-internal="1"' in html
    assert "−10.00 €" in html and "Typed by hand" in html
    r = c.post("/expenses/add", data={**base, "day_of": "yesterday"}, follow_redirects=False)
    assert "error=amount" in r.headers["location"]


def test_charts_have_data_and_impossible_months_do_not_fail(web):
    c, db = web
    db.add(NetWorthSnapshot(date=TODAY, total=D("5"), investments=D("3"), banks=D("2")))
    db.commit()
    _pos(db)
    for url, key in (("/", "history"), ("/investments", "history"), ("/expenses/yearly", "income")):
        raw = re.search(r'id="data">(.*?)</script>', c.get(url).text, re.S).group(1)
        assert json.loads(raw)[key], url
    for url in ("/?month=13&year=1", "/expenses?month=0&year=99999"):
        assert c.get(url).status_code == 200
    assert balances.overview(db)["total"] == "500.00"


def test_the_web_warns_about_what_the_bot_asks(web):
    c, db = web
    _pos(db, broker="traderepublic")
    db.add_all([InvestmentEvent(broker="traderepublic", date=TODAY - timedelta(days=d), kind="tr_move",
                                amount=D("-50"), origin="bank", key=f"m{d}") for d in (0, 5)])
    db.commit()
    assert view(db)["unclassified"] == 2
    portfolio.set_total(db, "Trade Republic", D("500"), TODAY - timedelta(days=1))
    db.commit()
    assert "1 investment movement needs" in c.get("/investments").text  # the total covers the other


def test_history_can_start_when_every_account_is_in(web, monkeypatch):
    _, db = web
    _pos(db)
    db.add_all([NetWorthSnapshot(date=date(2026, 1, d), total=D(d), investments=D(d), banks=D("0"))
                for d in (1, 2, 3)])
    db.commit()
    monkeypatch.setattr(settings, "history_from", "2026-01-02")
    assert [p[1] for p in view(db)["history"]] == [2.0, 3.0]
    assert build_dashboard(db)["charts"]["net_worth"]["data"] == [2.0, 3.0]
    monkeypatch.setattr(settings, "history_from", "")
    assert len(view(db)["history"]) == 3


def test_myinvestor_orders_with_a_decimal_dot(web):
    from app.services.extractos import _num_es, detect_and_read
    _, db = web
    for text, n in (("13.13", "13.13"), ("0.984", "0.984"), ("1.270", "1270"), ("1.270,44", "1270.44"),
                    ("60 EUR", "60"), ("-4,5", "-4.5")):
        assert _num_es(text) == D(n), text
    csv = ("Fecha de la orden;ISIN;Importe estimado;Nº de participaciones;Estado\n"
           "25/07/2025;IE0000000001;13.13 EUR;0,984;Finalizada\n").encode()
    db.add(InvestmentEvent(broker="myinvestor", date=date(2025, 7, 25), kind="buy", isin="IE0000000001",
                           units=D("0.984"), amount=D("-1313"), origin="statement", key="old"))
    db.commit()
    for _ in range(2):  # it corrects the wrong one and does not repeat it
        portfolio.import_statement(db, detect_and_read("orders.csv", csv))
        assert [e.amount for e in db.scalars(select(InvestmentEvent))] == [D("-13.13")]
