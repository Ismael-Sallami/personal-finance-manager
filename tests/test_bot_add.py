"""Adding entries with buttons: amount -> category -> saved, undo and date."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import BankAccount, Transaction
from app.services import bot, bot_add, bot_banks, bot_money
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _cb, _last, _msg, _tx
from tests.test_duplicates import _button, _first


@pytest.fixture
def cash(captured):  # noqa: F811
    bot_add._SAVED.clear()
    S = sessionmaker(bind=captured["engine"])
    s = S()
    s.add(BankAccount(name="Cash", kind="cash", balance=Decimal("20")))
    s.commit()
    return S


def _balance(S):
    return S().scalar(select(BankAccount.balance).where(BankAccount.kind == "cash"))


def _by_hand(S):
    return S().scalars(select(Transaction).where(Transaction.note == "telegram")).all()


@pytest.mark.parametrize("text,value", [
    ("10", "10"), ("4,60 €", "4.60"), ("3.5", "3.5"), ("12 euros", "12"), ("0", None),
    ("1,500", "1500"), ("1.500", "1500"), ("1,500.50", "1500.50"), ("1.234.5", None),
    ("Groceries 10", None), ("-5", None)])
def test_bare_amount(text, value):
    assert bot_add.bare_amount(text) == (Decimal(value) if value else None)


def test_number_category_saved(captured, cash):  # noqa: F811
    _run(bot.handle_update(_msg("10")))
    if "Groceries" not in str(_last(captured)[1]):
        _run(bot.handle_update(_cb(_button(captured, "More categories"))))
    button = _button(captured, "Groceries")
    _run(bot.handle_update(_cb(button)))
    assert "10.00" in _last(captured)[0] and "left in cash" in _last(captured)[0]
    (t,) = _by_hand(cash)
    assert (t.category, t.kind, t.amount, t.date) == (
        "Groceries", "expense", Decimal("10"), date.today())
    _run(bot.handle_update(_cb(button)))  # double tap
    assert len(_by_hand(cash)) == 1 and _balance(cash) == Decimal("10")


def test_undo_gives_back_exactly_what_left(captured, cash):  # noqa: F811
    _run(bot.handle_update(_msg("50")))  # more than there is: the cash stays at 0
    _run(bot.handle_update(_cb(_first(captured))))
    assert _balance(cash) == 0
    undo = _button(captured, "Undo")
    _run(bot.handle_update(_cb(undo)))
    _run(bot.handle_update(_cb(undo)))
    assert _balance(cash) == Decimal("20") and cash().scalars(select(Transaction)).all() == []


def test_undo_never_deletes_a_bank_entry(captured, cash):  # noqa: F811
    tid = _tx(cash, note="telegram")
    _run(bot.handle_update(_cb(f"ga:u:{tid}:0")))
    assert cash().get(Transaction, tid) is not None


def test_it_was_yesterday_and_income(captured, cash):  # noqa: F811
    _run(bot.handle_update(_msg("15")))
    _run(bot.handle_update(_cb(_button(captured, "It is income"))))
    _run(bot.handle_update(_cb(_first(captured))))
    _run(bot.handle_update(_cb(_button(captured, "It was yesterday"))))
    (t,) = _by_hand(cash)
    yesterday = date.today() - timedelta(days=1)
    assert (t.kind, t.date, t.month) == ("income", yesterday, yesterday.month)
    assert _balance(cash) == Decimal("35")


def test_most_used_first_and_valid_buttons(captured, cash):  # noqa: F811
    for _ in range(3):
        _tx(cash, category="My very long category náme with accénts")
    _run(bot.handle_update(_msg("7")))
    rows = _last(captured)[1]["inline_keyboard"]
    assert "very long category" in rows[0][0]["text"]
    assert all(len(b["callback_data"].encode()) <= 64 for row in rows for b in row)


def test_the_menu_button_cancels_other_waits(captured, cash):  # noqa: F811
    bot_money._WAITING_BALANCE["x"] = "c1"
    bot_banks._WAITING["tx"] = 1
    _run(bot.handle_update(_cb("ga:i")))
    assert "How much was it?" in _last(captured)[0]
    _run(bot.handle_update(_msg("7")))  # an expense, not the balance it was waiting for
    assert "What did you spend it on?" in _last(captured)[0]
