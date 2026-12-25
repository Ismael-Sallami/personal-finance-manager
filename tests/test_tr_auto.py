"""Trade Republic only gives amount and date: what is deduced and what is asked."""
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app.models import BankLink, Investment, InvestmentEvent, Transaction
from app.services import portfolio, tr_auto

TODAY = date(2027, 1, 20)
AC, BE = "US0000000001", "US0000000002"


@pytest.fixture
def tr(db, monkeypatch):
    monkeypatch.setattr(portfolio, "quote", lambda s: (Decimal("100"), Decimal("100")))
    db.add(BankLink(bank="Trade Republic", session_id="s", uid="u", identification_hash="h",
                    role="investment", valid_until=datetime(2030, 1, 1)))
    for i, (n, isin) in enumerate((("Acme Corp.", AC), ("Beta Inc.", BE)), 1):
        db.add(Investment(id=i, broker="traderepublic", asset=n, isin=isin, quantity=Decimal("10"),
                          invested=Decimal("900"), current_value=Decimal("1000"), yahoo_symbol="X",
                          valued_on=date(2026, 12, 2)))
    db.commit()
    return db


def _ev(db, amount, day, kind="tr_move", **kw):
    e = InvestmentEvent(broker="traderepublic", date=day, kind=kind, amount=Decimal(amount),
                        key=f"k{db.query(InvestmentEvent).count()}", **kw)
    db.add(e)
    db.commit()
    return e


def _buys(db, *isins):
    for n, isin in enumerate(isins):
        _ev(db, "-100", date(2026, 12, 1) + timedelta(days=n), "buy", isin=isin, origin="statement")


def test_interest_and_dividends_on_their_own(tr):
    a = _ev(tr, "0.75", date(2027, 1, 1))
    b = _ev(tr, "1.44", date(2027, 1, 13))
    c = _ev(tr, "565.04", date(2027, 1, 13))
    assert len(tr_auto.classify(tr, TODAY)) == 2
    assert (a.kind, b.kind, c.kind) == ("interest", "dividend", "tr_move")  # 565 may be a sale
    assert tr_auto.classify(tr, TODAY) == []


def test_buy_of_the_usual_asset(tr):
    _buys(tr, BE, AC, AC, AC)
    _ev(tr, "-200", date(2027, 1, 10))
    assert "Acme" in tr_auto.classify(tr, TODAY)[0]
    assert tr.get(Investment, 1).quantity == Decimal("12")
    assert tr.get(Investment, 2).quantity == Decimal("10")


def test_without_a_clear_habit_it_is_asked(tr):
    _buys(tr, AC, BE, AC)
    e = _ev(tr, "-200", date(2027, 1, 10))
    assert tr_auto.classify(tr, TODAY) == [] and e.kind == "tr_move"


def test_a_recorded_buy_is_not_duplicated_and_counts_once(tr):
    _buys(tr, AC, AC, AC)
    _ev(tr, "-250", date(2027, 1, 8), "buy", isin=AC, origin="manual")
    a, b = _ev(tr, "-247.12", date(2027, 1, 8)), _ev(tr, "-247.12", date(2027, 1, 9))
    done = tr_auto.classify(tr, TODAY)
    assert a.kind == "resolved" and len(done) == 1 and b.kind == "resolved"
    assert tr.get(Investment, 1).quantity == Decimal("12.4712")  # only the second one


def test_contribution_and_buy_are_the_same_money(tr):
    _buys(tr, AC, AC, AC)
    _ev(tr, "250", TODAY, "pending", origin="bank")
    _ev(tr, "-247", TODAY)
    assert len(tr_auto.classify(tr, TODAY)) == 1
    assert portfolio.pending_contributions(tr) == [] and portfolio.pending_tr_moves(tr) == []
    assert tr.get(Investment, 1).quantity == Decimal("12.47")


def test_a_withdrawal_to_your_bank_is_not_a_buy(tr):
    _buys(tr, AC, AC, AC)
    e = _ev(tr, "-300", TODAY - timedelta(days=1))
    assert tr_auto.classify(tr, TODAY) == [] and e.kind == "tr_move"  # recent: it waits
    tr.add(Transaction(date=TODAY, year=2027, month=1, category="Transfer", kind="transfer",
                       amount=Decimal("300"), origin="bank", account="Revolut"))
    tr.commit()
    assert tr_auto.classify(tr, TODAY + timedelta(days=5)) == [] and e.kind == "ignored"
    assert tr.get(Investment, 1).quantity == Decimal("10")


def test_without_a_price_it_stays_pending(tr, monkeypatch):
    _buys(tr, AC, AC, AC)
    monkeypatch.setattr(portfolio, "quote", lambda s: None)
    e = _ev(tr, "-200", date(2027, 1, 10))
    tr_auto.classify(tr, TODAY)
    assert tr.get(Investment, 1).quantity == Decimal("10") and e.kind == "tr_move"
