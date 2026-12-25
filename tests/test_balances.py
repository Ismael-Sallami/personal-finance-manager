"""«My money»: grouped balances, monthly confirmation and the Telegram screen."""
import hashlib
import hmac
import json
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db import get_session
from app.models import BankAccount, BankLink, Investment, InvestmentEvent
from app.services import balances, bot, bot_money, portfolio
from app.services.aggregation import build_dashboard
from app.services.telegram_auth import valid_user
from tests.test_bot import _run, captured  # noqa: F401
from tests.test_bot_banks import _button, _cb, _last, _msg

TOKEN = "123:test"


def _data(db):
    ago = datetime.now() - timedelta(days=40)
    db.add_all([
        BankAccount(id=1, name="Revolut", kind="account", balance=Decimal("100"), updated_at=ago),
        BankAccount(id=2, name="Revolut Savings", kind="savings", balance=Decimal("5000"), updated_at=ago),
        BankAccount(id=3, name="Myinvestor", kind="account", balance=Decimal("200"), updated_at=ago),
        BankAccount(id=4, name="MyInvestor", kind="investment", balance=Decimal("900"), updated_at=ago),
        BankLink(bank="Revolut", session_id="s", uid="u", identification_hash="h", role="main",
                 iban="ES1100000000000000000001", bank_account_id=1, valid_until=datetime(2030, 1, 1)),
        Investment(id=1, broker="myinvestor", asset="Fund", quantity=Decimal("10"),
                   invested=Decimal("800"), current_value=Decimal("1000"), current_price=Decimal("100"),
                   valued_on=date(2026, 6, 15)),
    ])
    db.commit()


def _b(db, key):
    return next(b for b in balances.balances(db) if b.key == key)


def test_overview_groups_and_matches_the_net_worth(db):
    _data(db)
    o = balances.overview(db)
    assert {g["key"]: Decimal(g["total"]) for g in o["groups"]} == {
        "banks": Decimal("100"), "savings": Decimal("5000"), "investments": Decimal("1200")}
    assert float(o["total"]) == build_dashboard(db)["kpis"]["net_worth"] == 6300.0
    assert "ES11" not in json.dumps(o)


def test_only_what_no_bank_reads_is_asked(db):
    _data(db)
    assert [b.key for b in balances.to_confirm(db)] == ["c2", "pmyinvestor"]


def test_platform_total_includes_cash_and_keeps_estimating(db):
    _data(db)
    balances.confirm(db, "pmyinvestor", Decimal("1300"))      # 200 cash + 1100 invested
    assert _b(db, "pmyinvestor").value == Decimal("1300.00")
    assert db.get(Investment, 1).quantity == Decimal("10")    # positions untouched
    db.get(Investment, 1).current_value = Decimal("1100")     # the market goes up 10 %
    db.commit()
    assert _b(db, "pmyinvestor").value == Decimal("1410.00")
    balances.confirm(db, "pmyinvestor", Decimal("1410"))      # the factor does not pile up
    assert _b(db, "pmyinvestor").value == Decimal("1410.00")


@pytest.mark.parametrize("amount", ["150", "-1", "NaN", "Infinity", "1e12"])
def test_impossible_amounts_change_nothing(db, amount):
    _data(db)
    with pytest.raises(ValueError):
        balances.confirm(db, "pmyinvestor", Decimal(amount))  # 150 < cash
    assert _b(db, "pmyinvestor").value == Decimal("1200.00")


def test_assigning_confirmed_money_does_not_add_it_twice(db, monkeypatch):
    _data(db)
    monkeypatch.setattr(portfolio, "quote", lambda s: (Decimal("100"), Decimal("100")))
    db.get(Investment, 1).yahoo_symbol = "X"
    today = date.today()
    db.add_all([InvestmentEvent(id=1, broker="myinvestor", date=today, kind="pending",
                                amount=Decimal("50"), key="a"),
                InvestmentEvent(id=2, broker="myinvestor", date=today + timedelta(days=1),
                                kind="pending", amount=Decimal("50"), key="b")])
    db.commit()
    balances.confirm(db, "pmyinvestor", Decimal("1250"))
    portfolio.assign_pending(db, 1, [("Fund", None)])
    assert _b(db, "pmyinvestor").value == Decimal("1250.00")   # already in the total
    portfolio.assign_pending(db, 2, [("Fund", None)])
    assert _b(db, "pmyinvestor").value == Decimal("1300.00")   # this one came later


def test_update_with_buttons(captured):  # noqa: F811
    db = sessionmaker(bind=captured["engine"])()
    _data(db)
    _run(bot.handle_update(_msg("/update")))
    assert "1/2" in _last(captured)[0] and "5,000.00" in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "✏️ Type another"))))
    _run(bot.handle_update(_msg("no idea")))
    assert "I do not get it" in _last(captured)[0]
    _run(bot.handle_update(_msg("5,061.37")))
    assert "✅ Revolut Savings: 5,061.37" in _last(captured)[0] and "2/2" in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "✅ Yes"))))
    assert "Balances up to date" in _last(captured)[0]
    db.expire_all()
    assert db.get(BankAccount, 2).balance == Decimal("5061.37")
    assert _b(db, "pmyinvestor").date == date.today()


def test_a_button_from_another_day_does_not_overwrite(captured):  # noqa: F811
    db = sessionmaker(bind=captured["engine"])()
    _data(db)
    _run(bot.handle_update(_cb("ac:y:c2:200101:100")))
    assert "another day" in _last(captured)[0]
    db.expire_all()
    assert db.get(BankAccount, 2).balance == Decimal("5000")


def test_entries_typed_while_waiting_for_a_balance(captured):  # noqa: F811
    db = sessionmaker(bind=captured["engine"])()
    _data(db)
    _run(bot.handle_update(_cb("ac:n:c2")))
    _run(bot.handle_update(_msg("- Groceries: 20")))
    assert "Groceries" in _last(captured)[0] and not bot_money.waiting_for_balance()


def test_short_menu_and_old_commands_still_work(captured, monkeypatch):  # noqa: F811
    from app.services import bot_month
    assert [c for c, _ in bot.COMMANDS] == ["menu", "money", "month", "pending", "settings", "web"]
    monkeypatch.setattr(settings, "public_base_url", "https://example.test/", raising=False)
    _run(bot.handle_update(_msg("/money")))
    assert _last(captured)[1]["inline_keyboard"][0][0]["web_app"] == {"url": "https://example.test/app"}
    unknown = "nonsense-command"
    _run(bot.handle_update(_msg(f"/{unknown}")))
    unknown_text = _last(captured)[0]
    for old in ("/update", "/networth", "/balance", "/banks", "/expenses", "/invested"):
        _run(bot.handle_update(_msg(old)))
        assert _last(captured)[0] != unknown_text
    for kb in (bot_month.keyboard(2026, 12), bot_money.settings_kb()):
        for b in (b for row in kb["inline_keyboard"] for b in row):
            assert len(b["callback_data"].encode()) <= 64


def test_day_1_asks_after_the_sync(captured, monkeypatch):  # noqa: F811
    from app.services import bot_banks
    db = sessionmaker(bind=captured["engine"])()
    _data(db)
    sent = []
    monkeypatch.setattr(settings, "telegram_bot_token", TOKEN, raising=False)
    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    monkeypatch.setattr(settings, "entry_mode", "auto", raising=False)
    monkeypatch.setattr(bot_banks, "run_sync", lambda db: {
        "new": 0, "transfers": 0, "accounts": [], "errors": [], "alerts": [], "pending": 0,
        "skipped": []})
    monkeypatch.setattr(bot, "send_message_sync", lambda c, t, kb=None: sent.append((t, kb)))
    monkeypatch.setattr(bot, "_today", lambda: date(2027, 1, 2))
    bot.daily_sync_notice()
    assert sent == []
    monkeypatch.setattr(bot, "_today", lambda: date(2027, 1, 1))
    bot.daily_sync_notice()
    assert len(sent) == 1 and "Monthly review" in sent[0][0] and sent[0][1]


# --- Telegram signature and screen ---
def _init(uid=999, token=TOKEN, age=0, **extra):
    d = {"auth_date": str(int(time.time()) - age), "query_id": "q",
         "user": json.dumps({"id": uid, "first_name": "Ann"}), **extra}
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    text = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    return urlencode({**d, "hash": hmac.new(key, text.encode(), hashlib.sha256).hexdigest()})


def test_telegram_signature():
    ok = {"999"}
    assert valid_user(_init(), TOKEN, ok) == "999"
    assert valid_user(_init(signature="abc"), TOKEN, ok) == "999"
    bad = [_init(uid=111), _init(token="other:token"), _init(age=3700), _init(age=-600),
           _init().replace("Ann", "Eve"), _init() + "&auth_date=1", "", "junk", "hash=ñ&auth_date=1"]
    assert [valid_user(b, TOKEN, ok) for b in bad] == [None] * len(bad)
    assert valid_user(_init(), TOKEN, set()) is None
    assert valid_user(_init(token=""), "", ok) is None


def test_the_screen_requires_a_signature(db, monkeypatch):
    from app.routers import miniapp
    _data(db)
    monkeypatch.setattr(settings, "telegram_bot_token", TOKEN, raising=False)
    monkeypatch.setattr(settings, "telegram_chat_id", "999", raising=False)
    app = FastAPI()
    app.include_router(miniapp.router)
    app.dependency_overrides[get_session] = lambda: db
    c = TestClient(app)
    page = c.get("/app")
    assert page.status_code == 200 and "6300" not in page.text
    assert c.post("/app/data").status_code == 403
    assert c.post("/app/data", headers={"X-Telegram-Init-Data": _init(uid=1)}).status_code == 403
    r = c.post("/app/data", headers={"X-Telegram-Init-Data": _init()})
    assert r.status_code == 200 and Decimal(r.json()["total"]) == Decimal("6300")
    assert r.headers["cache-control"] == "no-store"


def test_movements_already_in_the_total_are_not_asked(db):
    today = date.today()
    db.add(Investment(broker="traderepublic", asset="Acme", quantity=Decimal("10"),
                      invested=Decimal("800"), current_value=Decimal("1000"),
                      valued_on=date(2026, 6, 15)))
    for i, days in enumerate((-16, 0, 1)):
        db.add(InvestmentEvent(broker="traderepublic", date=today + timedelta(days=days),
                               kind="tr_move", amount=Decimal("-50"), name="Unknown", key=f"m{i}"))
    db.commit()
    assert len(portfolio.pending_tr_moves(db)) == 3      # no confirmed total: all are asked
    balances.confirm(db, "ptraderepublic", Decimal("1010"))
    assert [e.key for e in portfolio.pending_tr_moves(db)] == ["m2"]  # only the later one
    assert _b(db, "ptraderepublic").value == Decimal("1010.00")


def test_platform_cash_read_from_the_bank_is_shown_apart(db):
    _data(db)

    def row():
        return next(r for g in balances.overview(db)["groups"] for r in g["rows"]
                    if r["name"] == "MyInvestor")
    assert row()["detail"] is None        # cash typed by hand: nothing is assumed
    db.add(BankLink(bank="MyInvestor", session_id="s", uid="u2", identification_hash="h2",
                    role="investment", bank_account_id=3, valid_until=datetime(2030, 1, 1)))
    db.commit()
    assert "1,000.00" in row()["detail"] and "200.00" in row()["detail"]
    assert [b.key for b in balances.to_confirm(db)] == ["c2", "pmyinvestor"]  # one question
