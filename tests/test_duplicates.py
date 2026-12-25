"""The same thing by hand and from the bank; plus the /month screens and fixed buttons."""
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import BankAccount, Transaction
from app.services import bot, bot_add, bot_banks, duplicates
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _cb, _last, _msg, _tx

TODAY = date.today()


def _button(captured, text):  # noqa: F811
    return next(b["callback_data"] for row in _last(captured)[1]["inline_keyboard"] for b in row
                if text in b["text"])


def _first(captured):  # noqa: F811
    return _last(captured)[1]["inline_keyboard"][0][0]["callback_data"]


def _hand(S, **kw):
    return _tx(S, **{"origin": "manual", "note": "telegram", "merchant": None,
                     "category": "Haircut", "amount": D("20"), **kw})


@pytest.fixture
def S(captured):  # noqa: F811
    bot_add._SAVED.clear()
    S = sessionmaker(bind=captured["engine"])
    s = S()
    s.add(BankAccount(name="Cash", kind="cash", balance=D("30"), updated_at=datetime(2020, 1, 1)))
    s.commit()
    return S


def _cash(S):
    return S().scalar(select(BankAccount.balance).where(BankAccount.kind == "cash"))


def _spent(S):
    return sum(t.amount for t in S().scalars(select(Transaction).where(Transaction.kind == "expense")))


def test_the_same_counts_once_and_gives_the_cash_back(captured, S):  # noqa: F811
    m = _hand(S)
    b = _tx(S, amount=D("20"), day=TODAY - timedelta(days=2), category="Uncategorized",
            review=True, merchant="BARBER")
    _run(bot.handle_update(_msg("/pending")))
    assert "Is it the same one?" in _last(captured)[0] and "BARBER" in _last(captured)[0]
    yes = _button(captured, "Yes, the same")
    _run(bot.handle_update(_cb(yes)))
    s = S()
    assert s.get(Transaction, m) is None and _spent(S) == D("20") and _cash(S) == D("50")
    assert (s.get(Transaction, b).category, s.get(Transaction, b).review) == ("Haircut", False)
    assert "back in your cash" in _last(captured)[0] and "All categorised" in _last(captured)[0]
    _run(bot.handle_update(_cb(yes)))  # second tap: nothing
    assert _cash(S) == D("50") and "already settled" in _last(captured)[0]


def test_different_ones_both_count_and_are_not_asked_again(captured, S):  # noqa: F811
    _hand(S)
    _tx(S, amount=D("20"))
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "different"))))
    assert _spent(S) == D("40") and _cash(S) == D("30") and duplicates.detect(S()) == []


@pytest.mark.parametrize("bank", [
    {"amount": D("20.01")}, {"day": TODAY - timedelta(days=4)}, {"kind": "income"},
    {"kind": "transfer"}, {"pair_reviewed": True}, {"origin": "manual"}])
def test_what_is_not_a_duplicate(S, bank):
    _hand(S)
    _tx(S, **{"amount": D("20"), **bank})
    assert duplicates.detect(S()) == []


def test_a_bank_entry_matches_only_one(S):
    _hand(S)
    _hand(S, category="Groceries")
    b = _tx(S, amount=D("20"), category="Groceries")
    pairs = duplicates.detect(S())
    assert len(pairs) == 1 and pairs[0][1] == b
    duplicates.resolve(S(), *pairs[0], same=True)
    assert duplicates.detect(S()) == [] and _spent(S) == D("40")


def test_no_cash_back_if_you_confirmed_your_cash_later(S):
    m = _hand(S)
    s = S()
    s.query(BankAccount).update({"updated_at": datetime.now() + timedelta(days=1)})
    s.commit()
    duplicates.resolve(S(), m, _tx(S, amount=D("20")), same=True)
    assert _cash(S) == D("30")


def test_nothing_is_deleted_if_the_button_data_does_not_match(S):
    m, other = _hand(S), _tx(S, amount=D("99"))
    assert "settled" in duplicates.resolve(S(), m, other, same=True)
    assert "settled" in duplicates.resolve(S(), other, m, same=True)
    assert S().get(Transaction, m) and S().get(Transaction, other)


def test_it_asks_right_when_you_type_it(captured, S):  # noqa: F811
    _tx(S, amount=D("12.50"), merchant="BAR PEPE")
    _run(bot.handle_update(_msg("12.50")))
    _run(bot.handle_update(_cb(_first(captured))))
    assert "Is it the same one?" in _last(captured)[0] and _cash(S) == D("17.50")
    _run(bot.handle_update(_cb(_button(captured, "Yes, the same"))))
    assert _cash(S) == D("30") and _spent(S) == D("12.50")


def test_the_sync_reports_duplicates(S, monkeypatch):
    from app.services import bank_sync
    _hand(S)
    _tx(S, amount=D("20"))
    monkeypatch.setattr(bank_sync, "sync_all", lambda *a, **k: bank_sync.SyncResult())
    assert any("typed by hand" in a for a in bot_banks.run_sync(S())["alerts"])


def test_month_card_browses_and_shows_the_month_tapped(captured, S, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot, "_today", lambda: date(2027, 1, 10))
    _tx(S, day=date(2026, 12, 5), amount=D("33"), category="Clothes")
    _tx(S, day=date(2026, 12, 5), amount=D("50"), category="Investment")
    _run(bot.handle_update(_msg("📊 This month")))
    text, kb = _last(captured)
    assert "January 2027" in text and "February" not in str(kb)
    _run(bot.handle_update(_cb(_button(captured, "◀ December"))))
    text, kb = _last(captured)
    assert "December 2026" in text and "Spent: 33.00" in text and "Clothes: 33.00" in text
    assert "January ▶" in str(kb)
    for view, expected in (("All expenses", "Clothes"), ("Income", "December"),
                           ("Merchants", "December"), ("Entries", "Breakdown · December 2026")):
        _run(bot.handle_update(_cb(_button(captured, view))))
        assert expected in _last(captured)[0]
        _run(bot.handle_update(_cb(_button(captured, "Back to December"))))
    _run(bot.handle_update(_cb(_button(captured, "PDF"))))
    assert "December_2026" in captured["docs"][-1][1]


def test_fixed_buttons_open_their_screen(captured, S):  # noqa: F811
    for button, expected in (("💰 My money", "My money:"), ("🏷 Pending", "All categorised"),
                             ("➕ Add expense", "How much was it?"), ("⚙️ Settings", "Settings"),
                             ("🔄 Update balances", "Cash")):
        _run(bot.handle_update(_msg(button)))
        assert expected in _last(captured)[0]


@pytest.mark.parametrize("bank_mode", [False, True])
def test_every_settings_button_answers(captured, S, monkeypatch, bank_mode):  # noqa: F811
    from app.config import settings
    from app.services import bot_money
    monkeypatch.setattr(settings, "eb_app_id", "app" if bank_mode else "", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key" if bank_mode else "", raising=False)
    monkeypatch.setattr(settings, "entry_mode", "auto", raising=False)
    buttons = [b for row in bot_money.settings_kb()["inline_keyboard"] for b in row]
    assert any(b["callback_data"] == "m:connect" for b in buttons) is bank_mode
    for b in buttons:
        if b["callback_data"] in ("m:sync", "m:detailed"):
            continue
        before = len(captured["todo"])
        _run(bot.handle_update(_cb(b["callback_data"])))
        assert len(captured["todo"]) > before, b["text"]
        if b["callback_data"] != "m:help":
            assert _last(captured)[0] != bot.HELP, b["text"]


def test_only_the_cash_that_moved_comes_back(captured, S):  # noqa: F811
    _run(bot.handle_update(_msg("40")))  # there are only 30: it goes down to 0
    _run(bot.handle_update(_cb(_first(captured))))
    assert _cash(S) == D("0")
    m = S().scalar(select(Transaction.id))
    duplicates.resolve(S(), m, _tx(S, amount=D("40")), same=True)
    assert _cash(S) == D("30")


@pytest.mark.parametrize("text", ["- Groceries: 12", "January 2020\n- Groceries: 12"])
def test_pasted_entries_give_back_what_they_moved(captured, S, text):  # noqa: F811
    _run(bot.handle_update(_msg(text)))
    _run(bot.handle_update(_cb(_button(captured, "Confirm"))))
    t = S().scalar(select(Transaction))
    if "2020" in text:
        assert t.year == 2020 and t.note == "telegram:0" and _cash(S) == D("30")
    else:
        assert t.note == "telegram" and _cash(S) == D("18")
    duplicates.resolve(S(), t.id, _tx(S, amount=D("12"), day=t.date), same=True)
    assert _cash(S) == D("30")
