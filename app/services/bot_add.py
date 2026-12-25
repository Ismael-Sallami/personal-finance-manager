"""Add an expense or income by hand with buttons: amount -> category -> saved.

Everything travels in the button itself (nothing in memory), so a card is still valid after
the server restarts. callback_data:
  ga:i                        ask for the amount
  ga:c:<e|i>:<cents>[:a]      choose a category (a = see all)
  ga:s:<e|i>:<cents>:<hash>   save
  ga:u:<id>:<cash cents>      undo
  ga:d:<id>:<cents>:<yymmdd>  change the date
  ga:x                        cancel
"""
from __future__ import annotations

import hashlib
import html
import re
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.config import settings
from app.format import money
from app.models import BankAccount, Transaction
from app.services.amounts import read_amount

NUMBER = re.compile(r"(\d[\d.,]{0,12})\s*(?:€|eur|euros?)?", re.I)
QUICK = (2, 5, 10, 15, 20, 30, 40, 50)
FIRST = 8
_SAVED: "OrderedDict[tuple, bool]" = OrderedDict()  # double tap on the same card


def _db():
    from app.services import bot
    return bot.SessionLocal()


def _kb(rows):
    from app.services.bot import _kb as kb
    return kb(rows)


def _hash(cat: str) -> str:
    return hashlib.sha1(cat.encode()).hexdigest()[:10]


def _chunks(buttons: list, n: int = 2) -> list:
    return [buttons[j:j + n] for j in range(0, len(buttons), n)]


def bare_amount(text: str) -> Decimal | None:
    """"10", "4.60 €" -> amount. None when the message is something else."""
    m = NUMBER.fullmatch(text.replace(settings.currency_symbol, "").strip())
    value = read_amount(m[1]) if m else None
    if value is None or not 0 < value < 1_000_000 or value != value.quantize(Decimal("0.01")):
        return None
    return value


def ask_amount() -> tuple[str, dict]:
    buttons = [(f"{n} {settings.currency_symbol}", f"ga:c:e:{n * 100}") for n in QUICK]
    hint = ("\n<i>Only what you paid in cash: cards and Bizum come from the bank on their own.</i>"
            if settings.bank_sync_enabled else "")
    return ("➕ <b>How much was it?</b>\nTap or type the amount, e.g. <code>4.60</code>" + hint,
            _kb(_chunks(buttons, 4) + [[("❌ Cancel", "ga:x")]]))


def _by_use(db, kind: str) -> list[str]:
    """Your categories, first the ones you use most in the last six months."""
    from app.services.bot_banks import _categories
    use = dict(db.execute(select(Transaction.category, func.count()).where(
        Transaction.kind == kind, Transaction.date >= date.today() - timedelta(days=180))
        .group_by(Transaction.category)).all())
    return sorted(_categories(db, kind), key=lambda c: -use.get(c, 0))


def choose_category(amount: Decimal, letter: str = "e", everything: bool = False) -> tuple[str, dict]:
    from app.services.bot_banks import _icon
    cents = int(amount * 100)
    db = _db()
    try:
        cats = _by_use(db, "expense" if letter == "e" else "income")
    finally:
        db.close()
    shown = cats if everything else cats[:FIRST]
    rows = _chunks([(f"{_icon(c)} {c}", f"ga:s:{letter}:{cents}:{_hash(c)}") for c in shown])
    if len(shown) < len(cats):
        rows.append([("▾ More categories", f"ga:c:{letter}:{cents}:a")])
    other = (("💰 It is income", f"ga:c:i:{cents}") if letter == "e"
             else ("🧾 It is an expense", f"ga:c:e:{cents}"))
    rows.append([other, ("❌ Cancel", "ga:x")])
    what = "What did you spend it on?" if letter == "e" else "Where does it come from?"
    return f"<b>{money(amount)}</b> · {what}", _kb(rows)


def cash_total(db) -> Decimal:
    return db.scalar(select(func.sum(BankAccount.balance)).where(
        BankAccount.kind == "cash")) or Decimal("0")


def _save(letter: str, cents: int, h: str, card: tuple) -> tuple[str, dict | None]:
    from app.services import duplicates
    from app.services.bank_sync import move_cash
    if card in _SAVED:
        return "✅ It was already saved.", None
    kind, amount, today = ("expense" if letter == "e" else "income"), Decimal(cents) / 100, date.today()
    db = _db()
    try:
        cat = next((c for c in _by_use(db, kind) if _hash(c) == h), None)
        if cat is None:
            return "⚠ That category no longer exists. Type the amount again.", None
        tx = Transaction(date=today, year=today.year, month=today.month, category=cat, kind=kind,
                         amount=amount, note="telegram")
        db.add(tx)
        before = cash_total(db)
        wallet = move_cash(db, amount if kind == "income" else -amount)
        moved = (Decimal(wallet.balance) - before) if wallet else Decimal("0")
        tx.note = duplicates.hand_note(moved, amount)
        db.commit()
        _SAVED[card] = True
        while len(_SAVED) > 50:
            _SAVED.popitem(last=False)
        text, kb = _done(tx, int(moved * 100), wallet)
        pair = duplicates.detect(db, only=tx.id)
        return duplicates.card(db, pair[0], header=text + "\n\n") if pair else (text, kb)
    finally:
        db.close()


def _done(tx: Transaction, moved: int, wallet: BankAccount | None) -> tuple[str, dict]:
    from app.services.bot_banks import _icon
    text = f"✅ {_icon(tx.category)} {html.escape(tx.category)}: <b>{money(tx.amount)}</b>"
    text += " (income)" if tx.kind == "income" else ""
    text += f" · {tx.date:%d/%m}"
    if wallet:
        text += f"\n💶 You have {money(wallet.balance)} left in cash"
    yesterday = date.today() - timedelta(days=1)
    row = [("↩️ Undo", f"ga:u:{tx.id}:{moved}")]
    if tx.date != yesterday:
        row.append(("📅 It was yesterday", f"ga:d:{tx.id}:{moved}:{yesterday:%y%m%d}"))
    return text, _kb([row, [("➕ Add another", "ga:i")]])


def _typed(db, tx_id: str) -> Transaction | None:
    """Only what was typed in the bot: never a bank entry."""
    from app.services.duplicates import is_by_hand
    tx = db.get(Transaction, int(tx_id))
    return tx if tx is not None and is_by_hand(tx.note) and tx.origin != "bank" else None


def _undo(tx_id: str, moved: int) -> tuple[str, dict | None]:
    from app.services.bank_sync import move_cash
    db = _db()
    try:
        tx = _typed(db, tx_id)
        if tx is None:
            return "↩️ It was already undone.", None
        text = f"↩️ Undone: {html.escape(tx.category)}, {money(tx.amount)}"
        db.delete(tx)
        if moved:
            move_cash(db, -Decimal(moved) / 100)
        db.commit()
        return text, _kb([[("➕ Add another", "ga:i")]])
    finally:
        db.close()


def _set_date(tx_id: str, moved: int, day: str) -> tuple[str, dict | None]:
    d = datetime.strptime(day, "%y%m%d").date()
    db = _db()
    try:
        tx = _typed(db, tx_id)
        if tx is None:
            return "⚠ That entry is gone.", None
        tx.date, tx.year, tx.month = d, d.year, d.month
        db.commit()
        wallets = db.scalars(select(BankAccount).where(BankAccount.kind == "cash")).all()
        return _done(tx, moved, wallets[0] if len(wallets) == 1 else None)
    finally:
        db.close()


def answer(data: str, card: tuple) -> tuple[str, dict | None]:
    p = data.split(":")
    if p[1] == "i":
        return ask_amount()
    if p[1] == "c":
        return choose_category(Decimal(p[3]) / 100, p[2], everything=len(p) > 4)
    if p[1] == "s":
        return _save(p[2], int(p[3]), p[4], card)
    if p[1] == "u":
        return _undo(p[2], int(p[3]))
    if p[1] == "d":
        return _set_date(p[2], int(p[3]), p[4])
    return "❌ Cancelled, nothing saved.", None
