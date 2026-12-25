"""Market-valued portfolio: statements, split, pending, adjust, net worth & bot (synthetic fixtures)."""
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import BankAccount, BankLink, Investment, InvestmentEvent
from app.services import bot, portfolio
from app.services.extractos import StatementEvent, StatementPosition, StatementResult
from tests.test_bot import _run, captured  # noqa: F401

_ORIG_QUOTE = portfolio.quote

SYNTHETIC_SYMBOLS = {
    "US0000000001": "ACME.DE",
    "US0000000002": "BETA.DE",
    "IE0000000001": "FUND1.F",
    "IE0000000002": "FUND2.F",
    "IE0000000003": "FUND3.F",
}

PRICES = {
    "ACME.DE": ("100.00", "102.00"),
    "BETA.DE": ("400.00", "398.00"),
    "FUND1.F": ("20.00", "19.80"),
    "FUND2.F": ("15.00", "14.90"),
    "FUND3.F": ("25.00", "24.50"),
    "GAMMA.DE": ("200.00", "199.00"),
}


@pytest.fixture(autouse=True)
def mock_prices(monkeypatch):
    def fake_quote(sym):
        p = PRICES.get(sym)
        return (Decimal(p[0]), Decimal(p[1])) if p else None

    monkeypatch.setattr(portfolio, "quote", fake_quote)
    monkeypatch.setattr(
        portfolio,
        "symbol_for",
        lambda isin, name=None: SYNTHETIC_SYMBOLS.get(isin or "")
        or ({"gamma": "GAMMA.DE"}.get((name or "").lower())),
    )


def _tr_snapshot():
    return StatementResult(
        platform="Trade Republic",
        file_type="tr_net_worth",
        date=date.today(),
        positions=[
            StatementPosition("US0000000001", "Acme Corp.", Decimal("9"), Decimal("100"), Decimal("900")),
            StatementPosition("US0000000002", "Beta Inc.", Decimal("1"), Decimal("400"), Decimal("400")),
        ],
        events=[
            StatementEvent(date(2025, 5, 1), "buy", "US0000000001", "Acme", Decimal("9"),
                           Decimal("110"), Decimal("-990"), Decimal("1")),
            StatementEvent(date(2025, 6, 1), "buy", "US0000000002", "Beta", Decimal("1"),
                           Decimal("390"), Decimal("-390"), Decimal("1")),
            StatementEvent(date(2025, 7, 1), "dividend", "US0000000002", "Beta", None, None,
                           Decimal("1.50")),
        ],
        cash=Decimal("5.00"),
        warnings=[],
    )


def test_import_snapshot_values_and_cost_from_history(db):
    r = portfolio.import_statement(db, _tr_snapshot())
    assert r["positions"] == 2 and r["new_events"] == 3
    ac = db.scalar(select(Investment).where(Investment.isin == "US0000000001"))
    assert ac.quantity == Decimal("9") and ac.invested == Decimal("991.00")  # 990 + fee
    assert ac.current_value == Decimal("900.00") and ac.previous_price == Decimal("102")
    # re-importing does not duplicate events
    assert portfolio.import_statement(db, _tr_snapshot())["new_events"] == 0
    assert portfolio.returns(db)["dividends"] == Decimal("1.50")


def test_net_worth_uses_market_and_avoids_double_counting(db):
    from app.services.aggregation import build_dashboard
    db.add(BankAccount(name="TradeRepublic", kind="investment", balance=Decimal("3000")))
    db.add(BankAccount(name="MyInvestor", kind="investment", balance=Decimal("4000")))
    db.commit()
    portfolio.import_statement(db, _tr_snapshot())
    parts = {p["platform"]: p for p in portfolio.investment_values(db)}
    assert parts["Trade Republic"]["mode"] == "market" and parts["Trade Republic"]["value"] == Decimal("1300.00")
    assert parts["MyInvestor"]["mode"] == "capital" and "TradeRepublic" not in parts
    k = build_dashboard(db)["kpis"]
    assert k["inv_value"] == 5300.0
    assert parts["Trade Republic"]["today"] == Decimal("-16.00")  # 9*(100-102) + 1*(400-398)


def test_adjust_and_split_myinvestor(db):
    inv = portfolio.adjust_position(db, "myinvestor", "S&P 500", Decimal("1500.00"), Decimal("200.00"),
                                    isin="IE0000000001")
    assert inv.invested == Decimal("1300.00") and inv.quantity == Decimal("75.000000")
    portfolio.adjust_position(db, "myinvestor", "MSCI World", Decimal("1200.00"), Decimal("150.00"),
                              isin="IE0000000002")
    portfolio.adjust_position(db, "myinvestor", "Emerging Markets", Decimal("900.00"), Decimal("100.00"),
                              isin="IE0000000003")
    done = portfolio.set_split(db, "myinvestor", [("EM", Decimal("50")), ("SP500", Decimal("100")),
                                                  ("MSCI", Decimal("50"))])
    assert [i.isin for i, _ in done] == ["IE0000000003", "IE0000000001", "IE0000000002"]
    assert portfolio.contribution(db, "MyInvestor", Decimal("200"), date.today(), "tx1") == "split"
    db.commit()
    em = db.scalar(select(Investment).where(Investment.isin == "IE0000000003"))
    assert em.invested == Decimal("850.00")  # 800 + 50
    assert db.scalar(select(InvestmentEvent).where(InvestmentEvent.key == "split:tx1:IE0000000003"))
    portfolio.contribution(db, "MyInvestor", Decimal("200"), date.today(), "tx1")  # idempotent
    db.commit()
    assert len(db.scalars(select(InvestmentEvent).where(InvestmentEvent.key.like("split:tx1:%"))).all()) == 3


def test_pending_trade_republic_assign_and_new_stock(db):
    portfolio.import_statement(db, _tr_snapshot())
    assert portfolio.contribution(db, "Trade Republic", Decimal("300"), date.today(), "tx9") == "pending"
    db.commit()
    ev = portfolio.pending_contributions(db)[0]
    done = portfolio.assign_pending(db, ev.id, [("Acme", Decimal("100")), ("Gamma", Decimal("200"))])
    assert len(done) == 2 and portfolio.pending_contributions(db) == []
    ac = db.scalar(select(Investment).where(Investment.isin == "US0000000001"))
    assert ac.quantity == Decimal("10")
    gm = db.scalar(select(Investment).where(Investment.asset == "Gamma"))
    assert gm.yahoo_symbol == "GAMMA.DE" and gm.invested == Decimal("200.00")


def test_bot_portfolio_card_and_statement_upload(captured, monkeypatch):
    from app.config import settings
    from app.services import extractos
    S = sessionmaker(bind=captured["engine"])
    s = S()
    portfolio.import_statement(s, _tr_snapshot())
    portfolio.contribution(s, "Trade Republic", Decimal("100"), date.today(), "txA")
    s.commit()
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/portfolio"}}))
    text = captured["msgs"][-1][1]
    assert "Portfolio" in text and "Acme" in text and "<pre>" in text and "Unassigned" in text
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/pending"}}))
    kb = captured["todo"][-1][1]
    ac = next(b["callback_data"] for r in kb["inline_keyboard"] for b in r if b["text"].startswith("Acme"))
    _run(bot.handle_update({"callback_query": {"id": "x", "data": ac,
                                               "message": {"message_id": 1, "chat": {"id": 999}}}}))
    assert S().scalar(select(Investment).where(Investment.isin == "US0000000001")).quantity == Decimal("10")

    async def fake_dl(fid):
        return b"%PDF"

    monkeypatch.setattr(bot, "download_file", fake_dl)
    monkeypatch.setattr(extractos, "detect_and_read", lambda n, c: _tr_snapshot())
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "document": {"file_id": "f", "file_name": "x.pdf"}}}))
    assert "Trade Republic" in captured["msgs"][-1][1] and "positions updated" in captured["msgs"][-1][1]

    # Non-owner upload is ignored even with valid file
    _run(bot.handle_update({"message": {"chat": {"id": 111}, "document": {"file_id": "f", "file_name": "x.pdf"}}}))
    assert len(captured["msgs"]) == 4  # unchanged (portfolio, reading, imported)

    # Empty allowlist also blocks document upload
    monkeypatch.setattr(settings, "telegram_chat_id", "", raising=False)
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "document": {"file_id": "f", "file_name": "x.pdf"}}}))
    assert len(captured["msgs"]) == 4

    # Oversized or invalid extension rejected
    monkeypatch.setattr(settings, "telegram_chat_id", "999", raising=False)
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "document": {"file_id": "f", "file_name": "x.exe"}}}))
    assert "PDF or CSV" in captured["msgs"][-1][1]


def test_banksync_contribution_to_myinvestor_splits(db, monkeypatch):
    from app.config import settings
    from app.models import CategoryRule
    from app.services import bank_sync as bs
    monkeypatch.setattr(settings, "report_owner", "Jane Doe Smith", raising=False)
    monkeypatch.setattr(settings, "bank_sync_from", "2000-01-01", raising=False)
    portfolio.adjust_position(db, "myinvestor", "S&P 500", Decimal("1000"), None, isin="IE0000000001")
    portfolio.set_split(db, "myinvestor", [("SP500", Decimal("200"))])
    db.add(BankLink(bank="Revolut", session_id="s", uid="u", identification_hash="h",
                    valid_until=datetime(2030, 1, 1)))
    db.add(CategoryRule(pattern="iban:ES0000000000000000001234", category="investment:MyInvestor"))
    db.commit()

    class EB:
        def transactions(self, uid, d):
            return [{
                "transaction_amount": {"amount": "200"}, "credit_debit_indicator": "DBIT",
                "booking_date": date.today().isoformat(), "transaction_id": "m1",
                "creditor": {"name": "Jane Doe Smith"},
                "creditor_account": {"iban": "ES0000000000000000001234"},
            }]

        def balances(self, uid):
            return []

    bs.sync_all(db, client=EB())
    sp = db.scalar(select(Investment).where(Investment.isin == "IE0000000001"))
    assert sp.invested == Decimal("1200.00")


def test_adjust_with_broker_app_percentage(captured):
    S = sessionmaker(bind=captured["engine"])
    s = S()
    portfolio.import_statement(s, _tr_snapshot())
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/adjust TR Acme 900 -10%"}}))
    inv = S().scalar(select(Investment).where(Investment.isin == "US0000000001"))
    assert round((inv.current_value - inv.invested) / inv.invested * 100, 2) == Decimal("-10.00")


def test_idempotency_and_event_keys(db):
    """Reprocessing does not duplicate; two identical buys on the same day are two events."""
    inv = portfolio.adjust_position(db, "myinvestor", "S&P 500", Decimal("1000"), None, isin="IE0000000001")
    portfolio.set_split(db, "myinvestor", [("SP500", Decimal("200"))])
    for _ in range(3):
        portfolio.contribution(db, "MyInvestor", Decimal("200"), date.today(), "same-ref")
        db.commit()
    assert db.get(Investment, inv.id).invested == Decimal("1200.00")
    two = StatementResult("MyInvestor", "mi_movements", None, [], [
        StatementEvent(date(2026, 1, 5), "buy", None, "FUND", None, None, Decimal("-60")),
        StatementEvent(date(2026, 1, 5), "buy", None, "FUND", None, None, Decimal("-60")),
    ], None, [])
    assert portfolio.import_statement(db, two)["new_events"] == 2
    assert portfolio.import_statement(db, two)["new_events"] == 0


def test_partial_csv_does_not_delete_positions(db):
    portfolio.import_statement(db, _tr_snapshot())
    partial = StatementResult(
        "Trade Republic", "tr_transactions", None,
        [StatementPosition("US0000000002", "Beta", Decimal("1"), None, None)],
        [], None, [],
    )
    portfolio.import_statement(db, partial)
    assert len(portfolio.positions(db, "traderepublic")) == 2  # Acme is still there


def test_legacy_zero_unit_rows_ignored(db):
    db.add(Investment(
        broker="myinvestor", asset="Old SP500", quantity=Decimal("0"),
        invested=Decimal("1000"), current_value=Decimal("1200"), profit=Decimal("200"),
        valued_on=date.today(),
    ))
    db.commit()
    portfolio.adjust_position(db, "myinvestor", "Global S&P 500", Decimal("1500.00"), Decimal("200.00"),
                              isin="IE0000000001")
    mi = next(p for p in portfolio.investment_values(db) if p["platform"] == "MyInvestor")
    assert mi["value"] == Decimal("1500.00")  # excludes the legacy 1,200 row
    done = portfolio.set_split(db, "myinvestor", [("S&P 500", Decimal("60"))])
    assert done[0][0].isin == "IE0000000001"  # ignores the legacy row


def test_approximate_return_note_on_partial_sells(captured):
    S = sessionmaker(bind=captured["engine"])
    s = S()
    snap = _tr_snapshot()
    snap.events.append(StatementEvent(
        date(2025, 8, 1), "sell", "US0000000001", "Acme",
        Decimal("1"), Decimal("120"), Decimal("120"), Decimal("1"),
    ))
    portfolio.import_statement(s, snap)
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/portfolio"}}))
    text = captured["msgs"][-1][1]
    assert "Acme Corp.*" in text
    assert "approximate return (average cost); your broker may show a different figure; realised gains are in /returns" in text
    assert "Beta Inc.*" not in text


def test_returns_command_and_callbacks(captured, monkeypatch):
    photos = []

    async def fake_photo(chat_id, data, caption=""):
        photos.append((chat_id, len(data), caption))

    monkeypatch.setattr(bot, "send_photo", fake_photo)
    S = sessionmaker(bind=captured["engine"])
    s = S()
    snap = _tr_snapshot()
    snap.events.append(StatementEvent(
        date(2025, 8, 1), "sell", "US0000000001", "Acme",
        Decimal("1"), Decimal("120"), Decimal("120"), Decimal("1"),
    ))
    portfolio.import_statement(s, snap)
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/returns"}}))
    text = captured["msgs"][-1][1]
    assert "Investment returns" in text and "Dividends" in text and "2025" in text

    for action in ("returns", "split", "help"):
        _run(bot.handle_update({"callback_query": {
            "id": "cb1", "data": f"cv:{action}",
            "message": {"message_id": 1, "chat": {"id": 999}},
        }}))
    assert "Update in detail with a statement" in captured["msgs"][-1][1]

    _run(bot.handle_update({"callback_query": {
        "id": "cb2", "data": "cv:chart",
        "message": {"message_id": 1, "chat": {"id": 999}},
    }}))
    assert photos and photos[0][1] > 0

    _run(bot.handle_update({"callback_query": {
        "id": "cb3", "data": "cv:prices",
        "message": {"message_id": 1, "chat": {"id": 999}},
    }}))
    assert "Prices updated" in captured["msgs"][-1][1]
    assert "Portfolio" in captured["edits"][-1][2]


def test_quote_eur_conversion_and_fund_gap(monkeypatch):
    import sys
    import types
    import pandas as pd

    portfolio._FX.clear()

    class FakeTicker:
        def __init__(self, sym):
            self.sym = sym
            if sym == "EURUSD=X":
                self.fast_info = {"last_price": 1.10}
            elif sym == "USDSTK":
                self.fast_info = {"last_price": 110.0, "previous_close": 99.0, "currency": "USD"}
            elif sym == "FUNDGAP.F":
                self.fast_info = {"currency": "EUR"}
            else:
                self.fast_info = {}

        def history(self, period="10d"):
            if self.sym == "FUNDGAP.F":
                idx = pd.to_datetime(["2026-11-20", "2026-11-30"])  # >4 days gap
                return pd.DataFrame({"Close": [10.0, 11.0]}, index=idx)
            return pd.DataFrame({"Close": []})

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=FakeTicker))
    q = _ORIG_QUOTE("USDSTK")
    assert q == (Decimal("100.0000"), Decimal("90.0000"))
    q_gap = _ORIG_QUOTE("FUNDGAP.F")
    assert q_gap == (Decimal("11.0000"), None)  # gap > 4 days -> no previous close



# --- Trade Republic cash movements ---
def _raw(amount, ind="CRDT", name="Trade Republic", day=None, tid="tr1", iban=None, info=None, **kw):
    r = {"transaction_amount": {"amount": str(amount), "currency": "EUR"},
         "credit_debit_indicator": ind, "status": "BOOK",
         "booking_date": (day or date.today()).isoformat(), "transaction_id": tid,
         "remittance_information": info or [], **kw}
    side = "debtor" if ind == "CRDT" else "creditor"
    r[side] = {"name": name}
    r[f"{side}_account"] = {"iban": iban} if iban else None
    return r


def _bank(bank, uid, iban, role):
    return BankLink(bank=bank, session_id=uid, uid=uid, identification_hash=uid, iban=iban,
                    role=role, valid_until=datetime(2030, 1, 1))


class _EB:
    def __init__(self, by_uid):
        self.by_uid = by_uid

    def transactions(self, uid, d):
        return self.by_uid.get(uid, [])

    def balances(self, uid):
        return [{"balance_type": "CLBD", "balance_amount": {"amount": "1000.00"}}]


@pytest.fixture
def owner(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "report_owner", "Ann Smith Jones", raising=False)
    monkeypatch.setattr(settings, "bank_sync_from", "2020-01-01", raising=False)


def test_tr_sync_keeps_internal_moves_and_drops_your_own(db, owner):
    from datetime import timedelta

    from app.services import bank_sync as bs
    today = date.today()
    # TR goes first in the DB: the sync must still read the other bank before the mirror check.
    db.add_all([_bank("Trade Republic", "tr", "DE00000000000000000001", "investment"),
                _bank("imagin", "im", "ES1100000000000000000002", "main"),
                _bank("MyInvestor", "mi", "ES2200000000000000000003", "investment")])
    db.commit()
    eb = _EB({
        "im": [_raw("500", "DBIT", name="External savings", tid="out"),
               _raw("250", name="External income", day=today - timedelta(days=2), tid="in")],
        "mi": [_raw("99", name="Ignored", tid="mi_1")],
        "tr": [_raw("100", name="Someone", tid="iban", iban="ES1100000000000000000002"),
               _raw("200", "DBIT", name="ANN SMITH", tid="name"),
               _raw("500", name="SEPA Deposit", tid="mirror_in"),
               _raw("250", "DBIT", name="SEPA Payout", tid="mirror_out"),
               _raw("250", "DBIT", name="Far buy", day=today - timedelta(days=7), tid="far"),
               _raw("423", name="Sell trade", tid="sell"),
               _raw("150", "DBIT", name="Buy trade", tid="buy")]})
    for force in (False, True):  # the second sync does not duplicate
        bs.sync_all(db, today=today, force=force, client=eb)
        assert {m.name: m.amount for m in portfolio.pending_tr_moves(db)} == {
            "Far buy": Decimal("-250"), "Sell trade": Decimal("423"), "Buy trade": Decimal("-150")}


def test_tr_card_purchases_are_normal_expenses(db, owner):
    from app.models import Transaction
    from app.services import bank_sync as bs
    today = date.today()
    db.add(_bank("Trade Republic", "tr", "DE00000000000000000001", "investment"))
    db.add(Transaction(date=today, year=today.year, month=today.month, category="Groceries",
                       kind="expense", amount=Decimal("20"), origin="manual"))  # known as expense
    db.commit()
    card = {"bank_transaction_code": {"family_code": "CCRD", "sub_family_code": "POSD"}}
    bs.sync_all(db, today=date.today(), client=_EB({"tr": [
        _raw("14.50", "DBIT", name="CORNER SHOP", tid="unknown", merchant_category_code="5999", **card),
        _raw("32.10", "DBIT", name="LIDL", tid="described", info=["Kartenzahlung Lidl"]),
        _raw("45", "DBIT", name="MERCADONA 123", tid="merchant"),
        _raw("10", name="MERCADONA 123", tid="refund", **card),
        _raw("12.50", name="Dividend Acme", tid="div"),
        _raw("150", "DBIT", name="Buy trade", tid="buy")]}))
    got = {t.external_id.split(":")[1]: (t.kind, t.category, t.amount, t.review)
           for t in db.scalars(select(Transaction)) if t.external_id}
    assert got == {
        "unknown": ("expense", bs.UNCATEGORIZED, Decimal("14.50"), True),
        "described": ("expense", "Groceries", Decimal("32.10"), False),
        "merchant": ("expense", "Groceries", Decimal("45.00"), False),
        "refund": ("expense", "Groceries", Decimal("-10.00"), False)}
    assert {m.name for m in portfolio.pending_tr_moves(db)} == {"Dividend Acme", "Buy trade"}


def _tr_moves(s, *amounts):
    s.add_all([InvestmentEvent(broker="traderepublic", date=date(2026, 1, 10 + i), kind="tr_move",
                               amount=Decimal(a), origin="bank", key=f"trmove:{i}")
               for i, a in enumerate(amounts)])
    s.commit()


def _tap(captured, prefix):  # noqa: F811
    kb = captured["todo"][-1][1]
    data = next(b["callback_data"] for row in kb["inline_keyboard"] for b in row
                if b["text"].startswith(prefix))
    _run(bot.handle_update({"callback_query": {
        "id": "cb", "data": data, "message": {"message_id": 1, "chat": {"id": 999}}}}))


def _pending():
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "/pending"}}))


def test_tr_money_in_sale_dividend_interest_and_ignore(captured):  # noqa: F811
    S = sessionmaker(bind=captured["engine"])
    s = S()
    portfolio.import_statement(s, _tr_snapshot())  # Acme 9 units (991), Beta 1 unit (391)
    _tr_moves(s, "300", "600", "12.50", "4.20", "5")
    _pending()
    for amount, button in (("300.00", "Sale of Acme"), ("600.00", "Sale of Beta"),
                           ("12.50", "💵 Dividend"), ("4.20", "🏦 Interest"), ("5.00", "🔄")):
        assert amount in captured["todo"][-1][0]
        _tap(captured, button)
    s = S()
    assert portfolio.pending_tr_moves(s) == []
    acme = s.scalar(select(Investment).where(Investment.isin == "US0000000001"))
    assert acme.quantity == Decimal("6") and acme.invested == Decimal("660.67")  # 991 / 9 * 6
    assert s.scalar(select(Investment).where(Investment.isin == "US0000000002")) is None
    r = portfolio.returns(s)
    assert r["dividends"] == Decimal("14.00") and r["interest"] == Decimal("4.20")
    assert round(r["realised"], 2) == Decimal("178.67")  # (300 - 330.33) + (600 - 391)


def test_tr_money_out_buy_split_and_ignore(captured):  # noqa: F811
    S = sessionmaker(bind=captured["engine"])
    s = S()
    portfolio.import_statement(s, _tr_snapshot())
    _tr_moves(s, "-100", "-300", "-10")
    _pending()
    _tap(captured, "Acme")
    _tap(captured, "✏️ Split")
    _run(bot.handle_update({"message": {"chat": {"id": 999}, "text": "Acme 100 Gamma 200"}}))
    assert "10.00" in captured["todo"][-1][0]
    _tap(captured, "🔄")
    s = S()
    assert portfolio.pending_tr_moves(s) == []
    acme = s.scalar(select(Investment).where(Investment.isin == "US0000000001"))
    gamma = s.scalar(select(Investment).where(Investment.asset == "Gamma"))
    assert acme.quantity == Decimal("11") and gamma.invested == Decimal("200.00")


def test_a_sale_without_history_uses_the_cost_of_the_position(db):
    portfolio.adjust_position(db, "traderepublic", "Acme", Decimal("1000"), Decimal("210"),
                              isin="US0000000001")
    _tr_moves(db, "1000")
    ev = portfolio.pending_tr_moves(db)[0]
    portfolio.sell_position(db, ev.id, portfolio.positions(db, "traderepublic")[0].id)
    assert portfolio.positions(db, "traderepublic") == []
    assert portfolio.returns(db)["realised"] == Decimal("210.00")
