"""Cash: ATM withdrawals fill it, what you type by hand spends it."""
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import BankAccount, Transaction
from app.services import bank_sync as bs
from app.services import bot
from tests.test_bank_sync import FakeEB, _cfg, link, raw  # noqa: F401
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _cb, _last, _msg, _tx
from tests.test_duplicates import _button


def _cash(db):
    db.expire_all()
    return db.scalar(select(BankAccount).where(BankAccount.kind == "cash"))


@pytest.mark.parametrize("text,yes", [
    ("REINT.CAJERO", True), ("Cash withdrawal at Somebank", True), ("ATM MADRID", True),
    ("Comisión cajero", False), ("Bizum cajero", False), ("MERCADONA", False)])
def test_recognises_an_atm(text, yes):
    assert bs.is_atm(text) is yes


def test_an_atm_is_not_spending_and_fills_the_cash(db, link):  # noqa: F811
    eb = FakeEB([raw("20", name="REINT.CAJERO", tid="a", day="2026-11-05"),
                 raw("30", name="REINT.CAJERO", tid="b", day="2026-11-06"),
                 raw("5", ind="CRDT", name="INGRESO CAJERO", tid="c", day="2026-11-07")])
    bs.sync_all(db, today=date(2026, 11, 8), client=eb)
    bs.sync_all(db, today=date(2026, 11, 9), client=eb)  # repeating does not duplicate
    assert _cash(db).balance == Decimal("45")
    assert {t.kind for t in db.scalars(select(Transaction))} == {"transfer"}


def test_an_atm_before_your_confirmation_does_not_add(db, link):  # noqa: F811
    db.add(BankAccount(name="Wallet", kind="cash", balance=Decimal("50"),
                       updated_at=datetime(2026, 11, 10)))
    db.commit()
    bs.sync_all(db, today=date(2026, 11, 12), client=FakeEB([
        raw("20", name="REINT.CAJERO", tid="a", day="2026-11-05")]))
    assert _cash(db).balance == Decimal("50")


def test_withdraw_20_and_spend_10(captured):  # noqa: F811
    S = sessionmaker(bind=captured["engine"])
    db = S()
    tid = _tx(S, category="Uncategorized", review=True, merchant="REINT.CAJERO",
              note="REINT.CAJERO", amount=Decimal("20"), account="imagin")
    _run(bot.handle_update(_msg("/pending")))
    assert "CAJERO" not in _last(captured)[0]
    assert _cash(db).balance == Decimal("20") and db.get(Transaction, tid).kind == "transfer"
    _run(bot.handle_update(_msg("groceries 10")))
    assert "Groceries: 10.00" in _last(captured)[0]  # your category, not a new "groceries"
    _run(bot.handle_update(_cb(_button(captured, "Confirm"))))
    assert "left in cash" in _last(captured)[0]
    assert _cash(db).balance == Decimal("10")
    e = db.scalar(select(Transaction).where(Transaction.kind == "expense"))
    assert (e.category, e.amount) == ("Groceries", Decimal("10"))


def test_an_expense_does_not_create_the_cash_account(captured):  # noqa: F811
    db = sessionmaker(bind=captured["engine"])()
    _run(bot.handle_update(_msg("- Groceries: 5")))
    _run(bot.handle_update(_cb(_button(captured, "Confirm"))))
    assert "in cash" not in _last(captured)[0] and _cash(db) is None
