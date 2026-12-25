"""Bot: bank-sync and analysis commands, /pending, the bank callback and the job."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.models import BankLink, Budget, CategoryRule, Transaction
from app.services import bot, bot_banks
from tests.test_bot import _run, captured  # noqa: F401  (fixture reused)


def _tx(S, **kw):
    s = S()
    d = kw.pop("day", date.today())
    base = dict(date=d, year=d.year, month=d.month, category="Groceries", kind="expense",
                amount=Decimal("10"), origin="bank", merchant="MERCADONA")
    base.update(kw)
    t = Transaction(**base)
    s.add(t)
    s.commit()
    tid = t.id
    s.close()
    return tid


def _msg(text):
    return {"message": {"chat": {"id": 999}, "text": text}}


def _cb(data):
    return {"callback_query": {"id": "x", "data": data,
                               "message": {"message_id": 1, "chat": {"id": 999}}}}


def _last(captured):
    """(text, keyboard) of the last thing shown (new message or edited card)."""
    return captured["todo"][-1]


def _button(captured, text):
    kb = _last(captured)[1]
    return next(b["callback_data"] for row in kb["inline_keyboard"] for b in row
                if b["text"] == text)


@pytest.fixture
def bank_on(monkeypatch):
    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    monkeypatch.setattr(settings, "entry_mode", "auto", raising=False)


def test_pace_and_merchants(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, amount=Decimal("30"), merchant="BAR PEPE", category="Restaurants")
    _run(bot.handle_update(_msg("/pace")))
    assert "you have spent" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/merchants")))
    assert "BAR PEPE" in captured["msgs"][-1][1]


def test_summary_includes_pace(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, amount=Decimal("30"))
    _run(bot.handle_update(_msg("/summary")))
    assert "At this pace" in captured["msgs"][-1][1]


def test_pending_categorises_and_learns(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Restaurants", merchant="OTHER BAR")
    a = _tx(S, category="Uncategorized", review=True, merchant="NEWSSTAND PEPE 1")
    b = _tx(S, category="Uncategorized", review=True, merchant="NEWSSTAND PEPE 2")
    _run(bot.handle_update(_msg("/pending")))
    text, kb = _last(captured)
    assert "<b>2</b> left" in text
    labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
    # every category, even if it does not exist yet, with an icon; your
    # "Restaurants" replaces the base "Eating out" (alias)
    assert "🛒 Groceries" in labels and "💪 Sport" in labels
    assert "🍽 Restaurants" in labels and "🍽 Eating out" not in labels
    _run(bot.handle_update(_cb(_button(captured, "🍽 Restaurants"))))
    final = _last(captured)[0]
    assert "and 1 more" in final and "All categorised" in final
    assert "You have spent" in final and "Expenses by category" not in final
    assert len(captured["msgs"]) == 1  # everything in the same card
    s = S()
    assert {s.get(Transaction, i).category for i in (a, b)} == {"Restaurants"}
    assert s.scalar(select(CategoryRule)).pattern == "newsstand"


def test_pending_transfer_and_skip(captured):
    S = sessionmaker(bind=captured["engine"])
    a = _tx(S, category="Uncategorized", review=True, merchant="A")
    _tx(S, category="Uncategorized", review=True, merchant="B",
        day=date.today() - timedelta(days=1))
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "⏭ Skip"))))              # skips A
    _run(bot.handle_update(_cb(_button(captured, "🔄 My own transfer"))))  # B -> transfer
    s = S()
    assert s.get(Transaction, a).review is True
    assert s.scalar(select(Transaction).where(Transaction.merchant == "B")).kind == "transfer"


def test_budget_set_list_remove(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, amount=Decimal("50"))
    _run(bot.handle_update(_msg("/budget Groceries 100")))
    assert "Budget" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/budget")))
    assert "50 %" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/budget Groceries 0")))
    assert S().scalar(select(Budget)) is None


def test_bank_commands_say_it_is_off_in_manual_mode(captured, monkeypatch):
    monkeypatch.setattr(settings, "eb_app_id", "", raising=False)
    for cmd in ("/connect imagin", "/connect", "/sync", "/connections", "/disconnect"):
        _run(bot.handle_update(_msg(cmd)))
        assert "Bank sync is off" in captured["msgs"][-1][1], cmd
    assert "docs/BANK_SYNC.md" in captured["msgs"][-1][1]


def test_signed_state():
    st = bot_banks.sign_state("Revolut")
    assert bot_banks.read_state(st) == "Revolut"
    assert bot_banks.read_state(st + "x") is None


def test_sync_text_is_silent_when_nothing_to_report():
    r = {"new": 0, "transfers": 0, "accounts": 1, "errors": [], "alerts": [],
         "pending": 3}
    assert bot_banks.sync_text(r) is None
    assert "3 entries" in bot_banks.sync_text({**r, "new": 2})


# --- Bank callback and job (TestClient) ---
class FakeEB:
    def create_session(self, code):
        assert code == "abc"
        return {"session_id": "s1", "access": {"valid_until": "2027-05-01T00:00:00Z"},
                "accounts": [{"uid": "u1", "identification_hash": "Ww" * 200,
                              "account_id": {"iban": "ES0000000000000000001234"}}]}

    def transactions(self, uid, date_from):
        return [{"transaction_amount": {"amount": "4.50"}, "credit_debit_indicator": "DBIT",
                 "booking_date": date.today().isoformat(), "transaction_id": "t1",
                 "creditor": {"name": "CAFE SOL"}}]

    def balances(self, uid):
        return [{"balance_type": "CLBD", "balance_amount": {"amount": "321.00"}}]


@pytest.fixture
def app_client(captured, monkeypatch):
    from app.main import app
    from app.routers import bank_sync as route
    from app.services import bank_sync as svc
    from app.services import enablebanking
    fake = FakeEB()
    for name in ("create_session", "transactions", "balances"):
        monkeypatch.setattr(enablebanking, name, getattr(fake, name))
    # DB shared between threads: TestClient serves the request in another thread.
    Session = sessionmaker(bind=captured["engine"])
    monkeypatch.setattr(route, "SessionLocal", Session)
    monkeypatch.setattr(bot, "SessionLocal", Session)
    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    monkeypatch.setattr(settings, "entry_mode", "auto", raising=False)
    monkeypatch.setattr(settings, "telegram_bot_token", "tok", raising=False)
    monkeypatch.setattr(settings, "tasks_token", "secret", raising=False)
    monkeypatch.setattr(settings, "bank_sync_from", "2000-01-01", raising=False)
    sent = []
    monkeypatch.setattr(bot, "send_message_sync", lambda c, t: sent.append(t))
    return TestClient(app), Session, sent, svc


def test_callback_saves_session_and_syncs(app_client):
    c, Session, sent, _ = app_client
    r = c.get("/bank-sync/callback", params={"code": "abc",
                                             "state": bot_banks.sign_state("imagin")})
    assert r.status_code == 200 and "imagin connected" in r.text
    s = Session()
    assert s.scalar(select(BankLink)).uid == "u1"
    assert s.scalar(select(Transaction)).merchant == "CAFE SOL"
    assert "imagin" in sent[-1] and "1 movements" in sent[-1]


def test_callback_rejects_a_forged_state(app_client):
    c, *_ = app_client
    r = c.get("/bank-sync/callback", params={"code": "abc", "state": "made-up"})
    assert r.status_code == 400


def test_callback_is_404_when_bank_sync_is_off(app_client, monkeypatch):
    c, *_ = app_client
    monkeypatch.setattr(settings, "eb_app_id", "", raising=False)
    assert c.get("/bank-sync/callback", params={"code": "abc", "state": "x"}).status_code == 404


def test_banksync_job_and_expiry_warning(app_client, monkeypatch):
    c, Session, sent, _ = app_client
    s = Session()
    s.add(BankLink(bank="Revolut", session_id="s", uid="u1", identification_hash="h9",
                   valid_until=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=3)))
    s.commit()
    r = c.post("/tasks/banksync", headers={"X-Tasks-Token": "secret"})
    assert r.status_code == 200 and r.json()["new"] == 1
    assert any("expires" in t and "/connect revolut" in t for t in sent)
    sent.clear()
    c.post("/tasks/banksync", headers={"X-Tasks-Token": "secret"})
    assert not any("expires" in t for t in sent)  # warns only once


def test_banksync_job_fails_loudly_in_manual_mode(app_client, monkeypatch):
    c, *_ = app_client
    monkeypatch.setattr(settings, "eb_app_id", "", raising=False)
    r = c.post("/tasks/banksync", headers={"X-Tasks-Token": "secret"})
    assert r.status_code == 500 and r.json()["ok"] is False


def test_month_end_with_banks(app_client, monkeypatch):
    c, Session, sent, _ = app_client
    photos = []
    monkeypatch.setattr(bot, "send_photo_sync", lambda c, d, caption="": photos.append(len(d)))
    s = Session()
    s.add(BankLink(bank="imagin", session_id="s", uid="u1", identification_hash="h1",
                   valid_until=datetime(2030, 1, 1)))
    s.commit()
    bot.month_end_reminder()
    assert "close" in sent[-1] and photos and photos[0] > 0


def test_views_tolerate_transfers(captured):
    """Sums by kind must ignore kind="transfer"."""
    from app.services.aggregation import build_dashboard, period_totals
    S = sessionmaker(bind=captured["engine"])
    _tx(S, amount=Decimal("10"))
    _tx(S, amount=Decimal("500"), kind="transfer", category="Transfer")
    s = S()
    today = date.today()
    assert period_totals(s, today.year, today.month) == (10.0, 0.0)
    cf = build_dashboard(s, today.year, today.month)["charts"]["cashflow"]
    assert cf["expenses"][today.month - 1] == 10.0 and cf["income"][today.month - 1] == 0.0


def test_commands_are_valid_for_telegram():
    import inspect
    import re
    names = [c for c, _ in bot.COMMANDS]
    assert len(names) == len(set(names)) <= 100
    for c, d in bot.COMMANDS:
        assert re.fullmatch(r"[a-z0-9_]{1,32}", c), c
        assert 3 <= len(d) <= 256
    # every suggested command exists in the dispatcher
    source = inspect.getsource(bot.handle_update) + str(bot._BANK_CMDS) + str(bot._PORTFOLIO_CMDS)
    for c in names:
        assert f'"/{c}"' in source or f"'/{c}'" in source, c


def test_menu_shows_bank_section_only_in_bank_mode(captured, monkeypatch):
    monkeypatch.setattr(settings, "eb_app_id", "", raising=False)
    _run(bot.handle_update(_msg("/menu")))
    kb = captured["msgs"][-1][2]
    assert [b["text"] for row in kb["keyboard"] for b in row] == list(bot.SHORTCUTS)
    _run(bot.handle_update(_msg("/settings")))
    kb = captured["msgs"][-1][2]
    texts = [b["text"] for row in kb["inline_keyboard"] for b in row]
    assert "➕ Connect bank" not in texts and "🎯 Budgets" in texts

    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    monkeypatch.setattr(settings, "entry_mode", "auto", raising=False)
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Uncategorized", review=True)
    _run(bot.handle_update(_msg("/menu")))
    assert "1 to review" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/settings")))
    kb = captured["msgs"][-1][2]
    assert "➕ Connect bank" in [b["text"] for row in kb["inline_keyboard"] for b in row]

    _run(bot.handle_update(_msg("/connect")))
    kb = captured["msgs"][-1][2]
    data = [b["callback_data"] for row in kb["inline_keyboard"] for b in row]
    assert "k:imagin" in data and "k:traderepublic" in data
    monkeypatch.setattr(settings, "eb_app_id", "", raising=False)
    _run(bot.handle_update(_cb("k:imagin")))
    assert "Bank sync is off" in captured["edits"][-1][2]


def test_command_with_bot_suffix(captured):
    _run(bot.handle_update(_msg("/pace@MyFinanceBot")))
    assert "Pace" in captured["msgs"][-1][1]


def test_typed_category_creates_and_learns(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Groceries", merchant="X")
    a = _tx(S, category="Uncategorized", review=True, merchant="VET LUNA")
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "✏️ Other"))))
    assert "Type the category name" in _last(captured)[0]
    _run(bot.handle_update(_msg("Pets")))
    assert any("Pets</b> 🆕" in m[1] for m in captured["msgs"])
    s = S()
    assert s.get(Transaction, a).category == "Pets"
    assert s.scalar(select(CategoryRule)).category == "Pets"
    assert not bot_banks.waiting_for_category()


def test_typed_category_reuses_existing_spelling(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Groceries", merchant="X")
    a = _tx(S, category="Uncategorized", review=True, merchant="LIDL")
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "✏️ Other"))))
    _run(bot.handle_update(_msg("groceries")))
    assert S().get(Transaction, a).category == "Groceries"


def test_entries_while_waiting_are_not_a_category(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Uncategorized", review=True, merchant="A")
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "✏️ Other"))))
    _run(bot.handle_update(_msg("- Groceries: 12")))
    assert "Confirm?" in captured["msgs"][-1][1]  # goes through the normal entry flow
    assert not bot_banks.waiting_for_category()


def test_disconnect_with_confirmation(captured, monkeypatch, bank_on):
    from app.services import enablebanking
    revoked = []
    monkeypatch.setattr(enablebanking, "delete_session", lambda sid: revoked.append(sid))
    S = sessionmaker(bind=captured["engine"])
    s = S()
    s.add(BankLink(bank="Trade Republic", session_id="ses-tr", uid="u", identification_hash="h",
                   valid_until=datetime(2030, 1, 1)))
    s.commit()
    tx = _tx(S, merchant="SOMETHING")
    _run(bot.handle_update(_msg("/disconnect")))
    _run(bot.handle_update(_cb(_button(captured, "✂ Trade Republic"))))
    assert "Are you sure" in captured["edits"][-1][2]
    _run(bot.handle_update(_cb("dd:Trade Republic")))
    assert "disconnected" in captured["edits"][-1][2]
    s = S()
    assert s.scalar(select(BankLink)) is None and s.get(Transaction, tx) is not None
    assert revoked == ["ses-tr"]


def test_disconnect_cancel(captured):
    _run(bot.handle_update(_cb("dn")))
    assert "Cancelled" in captured["edits"][-1][2]


def test_manual_entry_of_the_month_gets_todays_date(captured):
    _run(bot.handle_update(_msg("- Groceries: 12")))
    token = captured["msgs"][-1][2]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
    _run(bot.handle_update(_cb(f"c:ok:{token}")))
    t = sessionmaker(bind=captured["engine"])().scalar(select(Transaction))
    assert t.date == date.today() and t.origin == "manual"


def test_pending_with_suggestion_and_visible_rule(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Groceries", merchant="LIDL")
    _tx(S, category="Uncategorized", review=True, merchant="Primaprix Norte Ii")
    _run(bot.handle_update(_msg("/pending")))
    text, kb = _last(captured)
    assert "“primaprix”" in text
    first = kb["inline_keyboard"][0][0]
    assert first["text"] == "⭐ Groceries"
    _run(bot.handle_update(_cb(first["callback_data"])))
    assert "Rule: “primaprix” → Groceries" in captured["edits"][-1][2]


def test_bizum_refund_subtracts_from_the_expense(captured):
    from app.services.aggregation import period_totals
    S = sessionmaker(bind=captured["engine"])
    today = date.today()
    _tx(S, category="Home", merchant="DIGI", amount=Decimal("20"))
    _tx(S, category="Salary", kind="income", merchant="ACME LTD", amount=Decimal("1000"))
    b = _tx(S, category="Uncategorized", review=True, kind="income",
            amount=Decimal("6.67"), merchant="Wifi Bizum payment from: A.B.C.",
            note="Wifi Bizum payment from: A.B.C.")
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "↩ It is a refund (subtracts from an expense)"))))
    assert "Which expense" in _last(captured)[0]
    token = next(k for k, v in bot_banks._CATEG.items() if v[2])
    idx = bot_banks._CATEG[token][1].index("Home")
    _run(bot.handle_update(_cb(f"p:{token}:{idx}")))
    assert "refund" in captured["edits"][-1][2]
    s = S()
    t = s.get(Transaction, b)
    assert (t.kind, t.category, t.amount) == ("expense", "Home", Decimal("-6.67"))
    expense, income = period_totals(s, today.year, today.month)
    assert (round(expense, 2), income) == (13.33, 1000.0)  # same net, income not inflated
    assert s.scalar(select(CategoryRule)) is None  # Bizum: no rule is learned


def test_expense_rule_on_incoming_money_is_a_refund(db):
    from app.services import bank_sync as bs
    db.add(Transaction(date=date(2026, 11, 1), year=2026, month=11, kind="expense",
                       category="Shopping", amount=Decimal("30")))
    t = Transaction(date=date(2026, 11, 2), year=2026, month=11, kind="income",
                    category="Uncategorized", amount=Decimal("12"), review=True,
                    merchant="AMAZON EU REFUND", note="", origin="bank", account="Revolut")
    db.add(t)
    db.commit()
    assert bs.reclassify_pending(db) == 1
    assert (t.kind, t.category, t.amount) == ("expense", "Shopping", Decimal("-12"))


def test_categories_lists_yours_and_the_base_ones(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Food", amount=Decimal("40"))
    _run(bot.handle_update(_msg("/categories")))
    text = captured["msgs"][-1][1]
    assert "Food" in text and "Sport" in text
    assert "Groceries" not in text  # alias of your "Food": not duplicated


def test_refund_without_headroom_never_goes_negative(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Home", merchant="DIGI", amount=Decimal("5"))  # only 5 in Home
    b = _tx(S, category="Uncategorized", review=True, kind="income",
            amount=Decimal("20"), merchant="Wifi Bizum payment from: X", note="Wifi Bizum")
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "↩ It is a refund (subtracts from an expense)"))))
    _run(bot.handle_update(_cb(_button(captured, "🏡 Home"))))
    text, kb = _last(captured)
    assert "negative" in text and kb is not None  # back to the card
    t = S().get(Transaction, b)
    assert (t.kind, t.amount, t.review) == ("income", Decimal("20"), True)
    _run(bot.handle_update(_cb(_button(captured, "💸 Bizum received"))))
    t = S().get(Transaction, b)
    assert (t.kind, t.category, t.review) == ("income", "Bizum received", False)


def test_existing_negatives_are_reopened_and_flagged(captured):
    S = sessionmaker(bind=captured["engine"])
    neg = _tx(S, category="Home", amount=Decimal("-6.67"), merchant="Wifi Bizum")
    _run(bot.handle_update(_msg("/expenses")))
    assert "Negative: Home" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/pending")))
    assert "subtracted from <b>Home</b>" in _last(captured)[0]
    t = S().get(Transaction, neg)
    assert (t.kind, t.amount, t.review) == ("income", Decimal("6.67"), True)


def test_automatic_refund_without_headroom_stays_pending(db):
    from app.services import bank_sync as bs
    d = date.today()
    db.add(Transaction(date=d, year=d.year, month=d.month, category="Home", kind="expense",
                       amount=Decimal("5"), origin="bank", merchant="DIGI"))
    tx = Transaction(date=d, year=d.year, month=d.month, category="Uncategorized",
                     kind="income", amount=Decimal("20"), origin="bank", review=True)
    db.add(tx)
    db.commit()
    assert bs.assign_category(tx, "Home", {"Home"}, db=db) is False
    assert (tx.kind, tx.review) == ("income", True)


def test_income_by_category(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Salary", kind="income", amount=Decimal("1200"), merchant="ACME")
    _tx(S, category="Interest", kind="income", amount=Decimal("3.10"), merchant="TR")
    _run(bot.handle_update(_msg("/income")))
    text = captured["msgs"][-1][1]
    assert "💼 Salary" in text and "💰 Interest" in text and "1,203.10" in text or "1.203,10" in text


def test_every_category_has_an_icon():
    cases = {"Utilities": "💡", "Suministros": "💡", "Eating out": "🍽", "Comida": "🍽",
             "Salary": "💼", "Nomina": "💼", "Investments": "📈", "Car": "🚗",
             "Coche": "🚗", "Pets": "🐾", "Mascotas": "🐾", "Groceries": "🛒",
             "Rent": "🏠", "Weird thing": "🏷"}
    for cat, icon in cases.items():
        assert bot_banks._icon(cat) == icon, cat
    assert all(bot_banks._icon(c) != "•" for c in ("Xyz", "Bizums", "Education"))


def test_move_changes_category_and_rule(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Gym", merchant="SYNERGYM")
    t = _tx(S, category="Clothes", merchant="DECATHLON NEVADA", amount=Decimal("13.99"))
    _run(bot.handle_update(_msg("/move decathlon")))
    text, kb = _last(captured)
    assert "Which one do you want to move?" in text
    _run(bot.handle_update(_cb(kb["inline_keyboard"][0][0]["callback_data"])))
    assert "Now: " in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "💪 Gym"))))
    final = _last(captured)[0]
    assert "→ 💪 <b>Gym</b>" in final and "“decathlon”" in final
    s = S()
    assert s.get(Transaction, t).category == "Gym"
    assert s.scalar(select(CategoryRule).where(CategoryRule.pattern == "decathlon")).category == "Gym"
    assert len(captured["msgs"]) == 1  # everything in the same card


def test_move_to_pending(captured):
    S = sessionmaker(bind=captured["engine"])
    a = _tx(S, category="Groceries", merchant="AAA")
    _run(bot.handle_update(_msg("/move")))
    _run(bot.handle_update(_cb(_last(captured)[1]["inline_keyboard"][0][0]["callback_data"])))
    _run(bot.handle_update(_cb(_button(captured, "❓ To pending"))))
    assert S().get(Transaction, a).review is True


def test_breakdown_menu_and_list(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Groceries", merchant="MERCADONA", amount=Decimal("12.50"))
    _tx(S, category="Groceries", merchant="LIDL", amount=Decimal("7"))
    _tx(S, category="Salary", kind="income", merchant="ACME", amount=Decimal("1000"))
    _run(bot.handle_update(_msg("/breakdown")))
    _, kb = _last(captured)
    labels = [b["text"] for f in kb["inline_keyboard"] for b in f]
    assert any(t.startswith("🛒 Groceries · ") and t.endswith("(2)") for t in labels)
    _run(bot.handle_update(_cb(_button(captured, next(t for t in labels if "Groceries" in t)))))
    listing = _last(captured)[0]
    assert "MERCADONA" in listing and "LIDL" in listing and "ACME" not in listing
    _run(bot.handle_update(_msg("/breakdown mercadona")))
    assert "MERCADONA" in captured["msgs"][-1][1] and "LIDL" not in captured["msgs"][-1][1]


def test_long_breakdown_is_split_in_chunks(captured):
    S = sessionmaker(bind=captured["engine"])
    for i in range(150):
        _tx(S, category="Groceries", merchant=f"SHOP NUMBER {i:03d}")
    today = date.today()
    chunks = bot_banks.breakdown_txt(today.year, today.month)
    assert len(chunks) > 1 and all(len(c) <= 4096 for c in chunks)
    assert "150 entries" in chunks[-1]


def test_connect_other_bank_country_search_and_link(captured, monkeypatch):
    from app.services import enablebanking
    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    monkeypatch.setattr(settings, "public_base_url", "https://example.test", raising=False)
    banks = [{"name": f"Bank {i:02d}"} for i in range(20)] + [{"name": "Openbank"}]
    monkeypatch.setattr(enablebanking, "aspsps", lambda country: banks)
    asked = []
    monkeypatch.setattr(enablebanking, "start_auth",
                        lambda b, r, s, c: asked.append((b, c)) or "https://auth.test/x")
    _run(bot.handle_update(_msg("/connect")))
    _run(bot.handle_update(_cb("k:+")))
    assert "Which country" in _last(captured)[0]
    _run(bot.handle_update(_cb("kp:PT")))
    text, kb = _last(captured)
    assert "Banks in PT" in text and "page 1/3" in text
    _run(bot.handle_update(_cb(_button(captured, "▶"))))
    assert "page 2/3" in _last(captured)[0]
    _run(bot.handle_update(_msg("open")))                       # search by typing
    _run(bot.handle_update(_cb(_button(captured, "Openbank"))))
    assert asked == [("Openbank", "PT")] and "auth.test" in _last(captured)[0]
    assert not bot_banks.waiting_for_bank()


def test_another_command_cancels_the_bank_search(captured):
    bot_banks._WAITING_BANK["country"] = "ES"
    _run(bot.handle_update(_msg("/pace")))
    assert not bot_banks.waiting_for_bank()


def test_mirror_pair_salary_moved_to_another_bank(captured):
    S = sessionmaker(bind=captured["engine"])
    today = date.today()
    out = _tx(S, category="Uncategorized", review=True, merchant="TRANSFER", account="imagin",
              amount=Decimal("850"), day=today)
    inc = _tx(S, category="Uncategorized", review=True, kind="income", merchant="From X",
              account="Revolut", amount=Decimal("850"), day=today)
    _run(bot.handle_update(_msg("/pending")))
    assert "same money" in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "✅ Yes, my own transfer"))))
    s = S()
    assert {s.get(Transaction, i).kind for i in (out, inc)} == {"transfer"}


def test_dismissed_pair_is_not_asked_again(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Uncategorized", review=True, merchant="CHARGE A", account="imagin",
        amount=Decimal("20"))
    _tx(S, category="Uncategorized", review=True, kind="income", merchant="CREDIT B", account="Revolut",
        amount=Decimal("20"))
    _run(bot.handle_update(_msg("/pending")))
    _run(bot.handle_update(_cb(_button(captured, "❌ No, they are different"))))
    from app.services.bank_sync import detect_pairs
    assert detect_pairs(S()) == []


def test_owner_with_two_words_is_a_transfer(monkeypatch):
    from app.services import bank_sync as bs
    monkeypatch.setattr(settings, "report_owner", "Ann Maria Smith Jones", raising=False)
    assert bs.text_is_transfer("From ANN SMITH", "Revolut")
    assert not bs.text_is_transfer("Ann Belle Ruiz", "Revolut")


def test_roles_from_connections(captured, bank_on):
    S = sessionmaker(bind=captured["engine"])
    s = S()
    for b in ("imagin", "Revolut"):
        s.add(BankLink(bank=b, session_id="s", uid=b, identification_hash=b,
                       valid_until=datetime(2030, 1, 1), role="secondary"))
    s.commit()
    _run(bot.handle_update(_msg("/connections")))
    _run(bot.handle_update(_cb(_button(captured, "⚙ imagin"))))
    _run(bot.handle_update(_cb(_button(captured, "⭐ Main"))))
    assert "imagin → ⭐ Main" in _last(captured)[0]
    _run(bot.handle_update(_cb("rs:main:Revolut")))
    roles = {link.bank: link.role for link in S().scalars(select(BankLink))}
    assert roles == {"imagin": "secondary", "Revolut": "main"}  # only one main


def test_invested_capital_contribution_withdrawal_and_net_worth(db):
    from app.models import BankAccount
    from app.services import bank_sync as bs
    from app.services.aggregation import build_dashboard, total_banks
    db.add(BankLink(bank="imagin", session_id="s", uid="u1", identification_hash="h1",
                    valid_until=datetime(2030, 1, 1)))
    db.add(BankAccount(name="imagin", balance=Decimal("0")))
    db.commit()

    class EB:
        def transactions(self, uid, d):
            base = {"credit_debit_indicator": "DBIT", "booking_date": date.today().isoformat(),
                    "status": "BOOK"}
            return [{**base, "transaction_amount": {"amount": "300"}, "transaction_id": "a",
                     "creditor": {"name": "MyInvestor Banco"}},
                    {**base, "transaction_amount": {"amount": "50"}, "transaction_id": "b",
                     "credit_debit_indicator": "CRDT", "debtor": {"name": "MyInvestor Banco"}}]

        def balances(self, uid):
            return [{"balance_type": "CLBD", "balance_amount": {"amount": "1000"}}]
    bs.sync_all(db, client=EB())
    cap = bs.investment_account(db, "MyInvestor")
    assert cap.balance == Decimal("250")                  # +300 contributed, -50 withdrawn
    assert total_banks(db) == 1000.0                      # the capital is not a bank balance
    k = build_dashboard(db)["kpis"]
    assert k["inv_value"] == 250.0 and k["net_worth"] == 1250.0 and k["inv_profit"] == 0


def test_invested_command_and_beta_notice(captured, monkeypatch):
    from app.services import enablebanking
    monkeypatch.setattr(settings, "eb_app_id", "app", raising=False)
    monkeypatch.setattr(settings, "eb_private_key", "key", raising=False)
    beta = {"v": True}
    monkeypatch.setattr(enablebanking, "aspsps",
                        lambda country: [{"name": "MyInvestor Banco", "beta": beta["v"]},
                                         {"name": "Trade Republic", "beta": False}])
    _run(bot.handle_update(_msg("/networth")))
    assert "How much do you have invested in <b>MyInvestor</b>?" in captured["msgs"][-1][1]
    _run(bot.handle_update(_msg("/invested MyInvestor 1.500,50")))
    t = captured["msgs"][-1][1]
    assert "MyInvestor: 1,500.50 €" in t
    assert "How much do you have invested in <b>MyInvestor" not in t
    beta["v"] = False
    bot_banks._BETA_CACHE.clear()
    _run(bot.handle_update(_msg("/banks")))
    assert "MyInvestor is no longer in beta" in captured["msgs"][-1][1]


def test_balance_new_savings_account_and_net_worth(captured):
    from app.models import BankAccount
    S = sessionmaker(bind=captured["engine"])
    s = S()
    s.add(BankAccount(name="imagin", kind="account", balance=Decimal("800")))
    s.add(BankAccount(name="Broker", kind="investment", balance=Decimal("2000")))
    s.commit()
    _run(bot.handle_update(_msg("/balance Revolut Savings 1,500.00")))
    assert "What kind of account is it?" in _last(captured)[0]
    _run(bot.handle_update(_cb(_button(captured, "🐷 Savings / interest"))))
    text = _last(captured)[0]
    assert "Revolut Savings" in text and "Net worth: 4,300.00" in text
    _run(bot.handle_update(_msg("/balance Revolut Savings 1600")))
    assert "Net worth: 4,400.00" in _last(captured)[0]
    _run(bot.handle_update(_msg("/networth")))
    p = captured["msgs"][-1][1]
    assert "🐷 Savings / interest" in p and "📈 Invested" in p and "4,400.00" in p


def test_compact_category_options(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Gym", merchant="X")  # your "Gym" replaces the base "Sport" (alias)
    _tx(S, category="Uncategorized", review=True, merchant="NEWSTAND")
    _run(bot.handle_update(_msg("/pending")))
    labels = [b["text"] for row in _last(captured)[1]["inline_keyboard"] for b in row]
    for want in ("💡 Utilities", "💇 Hairdresser", "🚗 Car", "✈️ Travel", "🎁 Gifts",
                 "🏠 Housing", "📈 Investment", "🛍 Shopping & tech", "📱 Phone", "💪 Gym"):
        assert want in labels, want
    assert "💪 Sport" not in labels
    db = bot_banks._db()
    try:
        income = bot_banks._categories(db, "income")
    finally:
        db.close()
    assert income[:7] == ["Salary", "Grants", "Ride sharing", "Refunds", "Bizum received",
                          "Interest", "Other income"]


def test_destination_card_for_unknown_iban(captured, monkeypatch):
    monkeypatch.setattr(settings, "report_owner", "Ann Garcia Lopez", raising=False)
    S = sessionmaker(bind=captured["engine"])
    t = _tx(S, category="Uncategorized", review=True, merchant="Ann Garcia Lopez",
            note="Sent from Bank To Ann Garcia Lopez", amount=Decimal("300"),
            counterparty_iban="ES9915440000000000001234", account="Bank")
    _run(bot.handle_update(_msg("/pending")))
    text = _last(captured)[0]
    assert "Transfer in your name" in text and "MyInvestor" in text
    _run(bot.handle_update(_cb(_button(captured, "📈 Investment in MyInvestor"))))
    tx = S().get(Transaction, t)
    assert (tx.kind, tx.category, tx.review) == ("expense", "Investment", False)


def test_advance_bizums_before_the_charge(captured):
    from app.services.aggregation import period_totals
    from app.services.bank_sync import detect_advances
    S = sessionmaker(bind=captured["engine"])
    today = date.today()
    before = today - timedelta(days=20)
    ids = [_tx(S, category="Refunds", kind="income", amount=Decimal(v), day=before,
               merchant=f"{k} Bizum payment from: X", note=f"{k} Bizum payment from: X")
           for k, v in (("spoty", "42"), ("spotify", "42"), ("Spoty", "84"))]
    _tx(S, category="Refunds", kind="income", amount=Decimal("6.67"), day=before,
        merchant="Wifi Bizum payment from: J", note="Wifi Bizum payment from: J")  # other key
    _tx(S, category="Subscriptions", merchant="Spotify P48FDBA77", amount=Decimal("210"),
        day=today)
    _run(bot.handle_update(_msg("/pending")))
    text = _last(captured)[0]
    assert "You were charged Spotify" in text and "168.00" in text and "42.00" in text
    _run(bot.handle_update(_cb(_button(captured, "✅ Yes, subtract them"))))
    s = S()
    for i in ids:
        t = s.get(Transaction, i)
        assert (t.kind, t.category, t.month) == ("expense", "Subscriptions", today.month)
        assert t.amount < 0 and "advance of" in t.note
    expense, _ = period_totals(s, today.year, today.month)
    assert round(expense, 2) == 42.0
    assert detect_advances(s) == []  # not asked again


def test_prepaid_family_plan_split(captured):
    from app.services import bank_sync as bs
    from app.services.aggregation import period_totals
    S = sessionmaker(bind=captured["engine"])
    today = date.today()
    start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)   # last month
    for k, v in (("spoty", "42"), ("spotify", "42"), ("Spoty", "84")):
        _tx(S, category="Refunds", kind="income", amount=Decimal(v), day=start,
            merchant=f"{k} Bizum payment from: X", note=f"{k} Bizum payment from: X")
    _tx(S, category="Subscriptions", merchant="Spotify P48FDBA77", amount=Decimal("21.99"),
        day=start + timedelta(days=7))
    _run(bot.handle_update(_msg(f"/prepaid spotify 12 {start:%m/%Y}")))
    assert "Marked 3 Bizum" in captured["msgs"][-1][1]
    s = S()
    expense, income = period_totals(s, start.year, start.month)
    assert income == 0.0 and round(expense, 2) == 7.99            # 21.99 - 168/12
    # the last Bizum arrives late and next month's charge too: it is recomputed
    _tx(S, category="Refunds", kind="income", amount=Decimal("42"), day=today,
        merchant="spotify Bizum payment from: Y", note="spotify Bizum payment from: Y")
    bs.create_prepaid_plan(S(), "spotify", 12, start, "Subscriptions")
    _tx(S, category="Subscriptions", merchant="Spotify P48FDBA77", amount=Decimal("21.99"),
        day=today)
    bs.apply_prepaid(S())
    # with the 210 the share is the same every month: 21.99 - 17.50 = 4.49
    assert round(period_totals(S(), today.year, today.month)[0], 2) == 4.49
    assert round(period_totals(S(), start.year, start.month)[0], 2) == 4.49
    _run(bot.handle_update(_msg("/prepaid")))
    assert "received 210.00" in captured["msgs"][-1][1]


def test_prepaid_previous_cycle_with_fixed_total(captured):
    from app.services.aggregation import period_totals
    S = sessionmaker(bind=captured["engine"])
    today = date.today()
    start = (date(today.year - 1, today.month, 1) + timedelta(days=32)).replace(day=1)  # 11 months ago
    _tx(S, category="Subscriptions", merchant="Spotify P48FDBA77", amount=Decimal("20.99"),
        day=today)
    _run(bot.handle_update(_msg(f"/prepaid spotify2025 12 {start:%m/%Y} Subscriptions 210")))
    assert "Marked 0 Bizum" in captured["msgs"][-1][1]
    assert round(period_totals(S(), today.year, today.month)[0], 2) == 3.49   # 20.99 - 17.50


def test_balance_command_skips_the_investment_account(captured):
    from app.models import BankAccount
    S = sessionmaker(bind=captured["engine"])
    s = S()
    s.add(BankAccount(name="Trade Republic", kind="investment", balance=Decimal("3000")))
    s.add(BankAccount(name="Trade Republic", kind="account", balance=Decimal("100")))
    s.commit()
    s.close()
    _run(bot.handle_update(_msg("/balance Trade Republic 500")))
    assert {(a.kind, a.balance) for a in S().scalars(select(BankAccount))} == {
        ("investment", Decimal("3000")), ("account", Decimal("500"))}


def test_expiry_is_marked_only_after_a_real_delivery(app_client, monkeypatch):
    c, Session, sent, _ = app_client
    s = Session()
    s.add(BankLink(bank="Revolut", session_id="s", uid="u1", identification_hash="h_exp",
                   valid_until=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=3)))
    s.commit()
    monkeypatch.setattr(bot, "send_message_sync", lambda *a: False)
    assert c.post("/tasks/banksync", headers={"X-Tasks-Token": "secret"}).status_code == 200
    assert Session().scalar(select(BankLink)).expiry_notified is False
    monkeypatch.setattr(bot, "send_message_sync", lambda cid, t, *a: sent.append(t) or True)
    assert c.post("/tasks/banksync", headers={"X-Tasks-Token": "secret"}).status_code == 200
    assert any("Revolut" in t for t in sent)
    assert Session().scalar(select(BankLink)).expiry_notified is True


def test_month_end_summary_keeps_investing_apart(captured):
    S = sessionmaker(bind=captured["engine"])
    _tx(S, category="Investment", amount=Decimal("400"))
    _tx(S, category="Groceries", amount=Decimal("100"))
    text, _ = bot_banks.month_end_summary(S(), date.today())
    assert "400.00 € invested" in text and "Expenses: 100.00" in text
