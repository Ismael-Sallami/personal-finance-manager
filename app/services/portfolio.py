"""Market-valued investment portfolio (Trade Republic, MyInvestor...).

Pieces:
  - quote(): current price and previous close IN EUR (converts USD/GBP...).
  - import_statement(): applies a StatementResult (PDF/CSV) -> exact positions
    + event history (InvestmentEvent: buys, sells, dividends, interest...).
  - contribution(): bank-detected deposit into a platform: split automatically
    via /split (MyInvestor) or stored as 'pending' for the user to assign
    (Trade Republic).
  - investment_values(): what counts towards net worth: market value when
    holdings exist; otherwise invested capital (/invested).

Positions = Investment rows of the latest valuation date per broker.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import BankAccount, CategoryRule, Investment, InvestmentEvent

log = logging.getLogger("portfolio")

BROKERS = {"Trade Republic": "traderepublic", "MyInvestor": "myinvestor"}
BROKER_NAMES = {v: k for k, v in BROKERS.items()}
SPLIT_PREFIX = "split:"
ADJUST_PREFIX = "adjust:"  # pattern "adjust:<platform>" -> "factor|yyyy-mm-dd"
# Kinds of InvestmentEvent that are not part of the history of the portfolio: waiting for
# an answer (pending, tr_move) or already dealt with and kept only so the sync does not
# import them again (ignored, resolved).
NOT_HISTORY = ("pending", "tr_move", "ignored", "resolved")

# ISIN -> Yahoo Finance symbol overrides (quoted in EUR when available). Kept empty
# in the public repo: symbols are resolved via ISIN search (symbol_lookup) and
# cached on each position.
SYMBOLS: dict[str, str] = {}

# Shorthand aliases typed in /split -> substring of the fund/asset name.
ALIASES = {
    "em": "emerging", "emerging": "emerging", "sp500": "s p 500", "sp": "s p 500",
    "s&p500": "s p 500", "msci": "msci world", "world": "msci world", "gold": "gold",
}

_FX: dict[str, Decimal] = {}


def _norm(t: str | None) -> str:
    from app.services.bank_sync import norm
    return re.sub(r"[^a-z0-9 ]", " ", norm(t)).strip()


def _q(x, d="0.01") -> Decimal:
    return Decimal(str(x)).quantize(Decimal(d))


def broker_of(platform: str | None) -> str | None:
    n = _norm(platform).replace(" ", "")
    n = {"tr": "traderepublic", "mi": "myinvestor", "trade": "traderepublic"}.get(n, n)
    return next((v for k, v in BROKERS.items() if k.lower().replace(" ", "") == n
                 or v == n), None)


# --- Prices ---
def _fx_eur(currency: str) -> Decimal | None:
    """Units of `currency` per 1 EUR (EURUSD=X -> 1.08)."""
    raw = currency or "EUR"
    if raw in ("GBp", "GBX"):
        r = _fx_eur("GBP")
        return r * 100 if r else None
    currency = raw.upper()
    if currency == "EUR":
        return Decimal("1")
    if currency not in _FX:
        try:
            import yfinance as yf
            r = yf.Ticker(f"EUR{currency}=X").fast_info["last_price"]
            if not (r and math.isfinite(r) and r > 0):
                return None
            _FX[currency] = Decimal(str(r))
        except Exception as exc:
            log.info("fx %s: %s", currency, exc)
            return None
    return _FX[currency]


def quote(symbol: str) -> tuple[Decimal, Decimal | None] | None:
    """(price, previous_close) in EUR. None if unavailable. Funds omit some
    fast_info fields, so we fall back to the 10-day close history."""
    if not symbol:
        return None
    try:
        import yfinance as yf
        tk = yf.Ticker(symbol)
    except Exception as exc:
        log.info("quote %s: %s", symbol, exc)
        return None

    def field(name):
        try:
            return tk.fast_info[name]
        except Exception:
            return None

    price, previous, currency = field("last_price"), field("previous_close"), field("currency")
    if not price or not previous:
        try:
            closes = tk.history(period="10d")["Close"].dropna()
            if len(closes):
                price = price or float(closes.iloc[-1])
                # Previous close only when from a nearby trading day (funds sometimes
                # have week-long gaps where a "today change" would be misleading).
                if not previous and len(closes) > 1 and \
                        (closes.index[-1] - closes.index[-2]).days <= 4:
                    previous = float(closes.iloc[-2])
        except Exception as exc:
            log.info("history %s: %s", symbol, exc)
    valid = lambda x: x is not None and isinstance(x, (int, float)) and math.isfinite(x) and x > 0
    if not valid(price):
        return None
    if not valid(previous):
        previous = None
    raw_cur = currency or "EUR"
    fx = _fx_eur(raw_cur)
    if not fx:
        return None
    p = Decimal(str(price)) / fx
    prev = Decimal(str(previous)) / fx if previous else None
    return _q(p, "0.0001"), (_q(prev, "0.0001") if prev else None)


def symbol_for(isin: str | None, name: str | None = None) -> str | None:
    if isin and isin in SYMBOLS:
        return SYMBOLS[isin]
    try:
        from app.services.symbol_lookup import isin_to_yahoo
        if isin and len(isin) == 12:
            s = isin_to_yahoo(isin)
            if s:
                return s
    except Exception as exc:
        log.info("symbol %s: %s", isin, exc)
    if name:  # new manually added asset: search by name
        try:
            import yfinance as yf
            q = yf.Search(name, max_results=5).quotes or []
            eur = [x for x in q if (x.get("exchange") or "") in ("GER", "FRA", "MIL", "AMS", "PAR")]
            return ((eur or q)[0]).get("symbol") if q else None
        except Exception as exc:
            log.info("search %s: %s", name, exc)
    return None


# --- Positions ---
def positions(db: Session, broker: str | None = None) -> list[Investment]:
    from app.services.aggregation import latest_investments
    return [i for i in latest_investments(db)
            if i.broker in BROKERS.values() and (broker is None or i.broker == broker)
            and i.quantity is not None and i.quantity > 0]


def value_all(db: Session) -> dict:
    """Update price, previous close, value and profit of all active holdings."""
    _FX.clear()
    ok, errors = 0, []
    for inv in positions(db):
        try:
            sym = inv.yahoo_symbol or symbol_for(inv.isin, inv.asset)
            q = quote(sym) if sym else None
        except Exception as exc:  # one weird holding must not stop the job
            log.info("value %s: %s", inv.asset, exc)
            q = None
        if not q:
            errors.append(inv.asset)
            continue
        inv.yahoo_symbol, (inv.current_price, inv.previous_price) = sym, q
        inv.currency = "EUR"
        inv.current_value = _q(Decimal(inv.quantity) * inv.current_price)
        inv.profit = _q(inv.current_value - (inv.invested or 0))
        inv.price_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        ok += 1
    db.commit()
    return {"valued": ok, "no_price": errors}


def _save_positions(db: Session, broker: str, rows: list[dict]) -> None:
    """Replace the broker's position snapshot (preserving symbols and prices)."""
    prev_map = {(i.isin or i.asset): i for i in db.scalars(
        select(Investment).where(Investment.broker == broker)).all()}
    db.execute(delete(Investment).where(Investment.broker == broker))
    today = date.today()
    for row in rows:
        if not row["units"] or row["units"] <= 0:
            continue
        prev = prev_map.get(row.get("isin") or row["name"])
        price = row.get("price") or (prev.current_price if prev else None)
        value = _q(row["units"] * price) if price else (row.get("value") or Decimal("0"))
        cost = row.get("cost")
        if cost is None:
            cost = prev.invested if prev and prev.quantity else value
        db.add(Investment(
            broker=broker, asset=row["name"], isin=row.get("isin"), quantity=row["units"],
            invested=_q(cost), current_value=value, profit=_q(value - _q(cost)),
            valued_on=today, currency="EUR", current_price=price,
            previous_price=prev.previous_price if prev else None,
            yahoo_symbol=(prev.yahoo_symbol if prev and prev.yahoo_symbol else None)
            or SYMBOLS.get(row.get("isin") or ""),
            auto_value=True,
        ))
    db.flush()


def _event_key(broker: str, ev, n: int = 0) -> str:
    """Stable dedup: same data + nth repetition in the file (two identical buys
    on the same day are two buys, not one)."""
    num = lambda x: "" if x is None else str(Decimal(x).normalize())
    base = (f"{broker}|{ev.date}|{ev.kind}|{ev.isin}|{_norm(ev.name)}|{num(ev.amount)}|"
            f"{num(ev.units)}|{num(ev.price)}|{n}")
    return f"{broker}:{hashlib.sha1(base.encode()).hexdigest()[:24]}"


def import_statement(db: Session, res) -> dict:
    """Apply a StatementResult (app.services.extractos). Returns a summary."""
    from app.services.extractos import StatementEvent, portfolio_from_events
    broker = broker_of(res.platform)
    if not broker:
        raise ValueError(f"unknown platform: {res.platform}")
    new_count = 0
    keys = set(db.scalars(select(InvestmentEvent.key).where(InvestmentEvent.broker == broker)).all())
    seen: dict[str, int] = {}
    for ev in res.events:
        base = _event_key(broker, ev)
        n = seen.get(base, 0)
        seen[base] = n + 1
        k = _event_key(broker, ev, n)
        if k in keys:
            continue
        keys.add(k)
        if res.file_type == "mi_orders":  # stored earlier with a misread amount (13.13 -> 1313)
            wrong = db.scalar(select(InvestmentEvent).where(
                InvestmentEvent.broker == broker, InvestmentEvent.date == ev.date,
                InvestmentEvent.kind == ev.kind, InvestmentEvent.isin == ev.isin,
                InvestmentEvent.units == ev.units, InvestmentEvent.amount == ev.amount * 100))
            if wrong:
                wrong.amount, wrong.price, wrong.key = ev.amount, ev.price, k
                continue
        db.add(InvestmentEvent(
            broker=broker, date=ev.date, kind=ev.kind, isin=ev.isin,
            name=ev.name, units=ev.units, price=ev.price,
            amount=ev.amount, fee=ev.fee or 0, origin="statement", key=k,
        ))
        new_count += 1
    db.flush()

    # Cost basis per ISIN from ALL stored statement history (weighted average).
    history = [
        StatementEvent(date=e.date, kind=e.kind, isin=e.isin, name=e.name,
                       units=e.units, price=e.price, amount=e.amount, fee=e.fee)
        for e in db.scalars(select(InvestmentEvent).where(
            InvestmentEvent.broker == broker, InvestmentEvent.kind != "pending",
            InvestmentEvent.origin == "statement",
        ).order_by(InvestmentEvent.date, InvestmentEvent.id)).all()
    ]
    costs = {isin: d for isin, d in portfolio_from_events(history).items()}

    updated = 0
    # MyInvestor CSVs omit fund-to-fund transfers: kept as history, while current
    # units are set via /adjust (or /split). Only a full snapshot (net-worth PDF)
    # replaces holdings: a transactions CSV may cover a partial period and would
    # erase existing holdings.
    sets_positions = res.file_type == "tr_net_worth"
    if not sets_positions and res.file_type == "tr_transactions" and costs:
        # Without a full snapshot, the CSV only recalculates cost for existing holdings.
        for inv in positions(db, broker):
            c = costs.get(inv.isin)
            if c and c.get("cost") and abs(Decimal(c["units"]) - Decimal(inv.quantity)) < Decimal("0.0001"):
                inv.invested = _q(c["cost"])
                inv.profit = _q(Decimal(inv.current_value or 0) - inv.invested)
    if res.positions and sets_positions:
        rows = []
        for p in res.positions:
            c = costs.get(p.isin, {})
            rows.append({
                "isin": p.isin, "name": p.name, "units": p.units,
                "price": p.price, "value": p.value,
                "cost": c.get("cost") if c.get("cost") is not None else None,
            })
        _save_positions(db, broker, rows)
        clear_adjustment(db, broker)
        updated = len(rows)
        # Pending items and estimated buys are now superseded by the snapshot.
        db.execute(delete(InvestmentEvent).where(
            InvestmentEvent.broker == broker,
            (InvestmentEvent.kind.in_(("pending", "tr_move")))
            | ((InvestmentEvent.kind == "buy") & InvestmentEvent.origin.in_(("bank", "manual"))
               & ~InvestmentEvent.key.like("base:%")),
        ))
    elif res.file_type == "tr_transactions":
        if res.events:  # the CSV has the exact returns: drop those deduced from the bank
            db.execute(delete(InvestmentEvent).where(
                InvestmentEvent.broker == broker, InvestmentEvent.origin == "bank",
                InvestmentEvent.kind.in_(("dividend", "interest")),
                InvestmentEvent.date <= max(ev.date for ev in res.events)))
        bought = {ev.isin for ev in res.events if ev.kind == "buy" and ev.isin}
        if bought:
            db.execute(delete(InvestmentEvent).where(
                InvestmentEvent.broker == broker, InvestmentEvent.isin.in_(bought),
                InvestmentEvent.key.like("base:%")))
    db.commit()
    try:
        value_all(db)
    except Exception as exc:  # offline: nightly job will revalue
        log.info("value after import: %s", exc)
    from app.services.aggregation import snapshot_today
    snapshot_today(db)
    warnings = list(res.warnings or [])
    if not sets_positions:
        warnings.append(
            "Saved to history (cost, sells, dividends). Units are updated from the "
            "net-worth PDF statement or with /adjust."
        )
    return {
        "platform": res.platform, "type": res.file_type,
        "new_events": new_count, "positions": updated, "warnings": warnings,
    }


def _cash_account(db: Session, platform: str, amount: Decimal) -> None:
    """Uninvested cash on the platform (account of kind 'account' with its name)."""
    from app.services.aggregation import INVESTMENT_KIND
    key = _norm(platform).replace(" ", "")
    acc = next((a for a in db.scalars(select(BankAccount).where(
        BankAccount.kind != INVESTMENT_KIND)).all()
        if _norm(a.name).replace(" ", "") == key), None)
    if acc is None:
        acc = BankAccount(name=platform, kind="account", balance=Decimal("0"))
        db.add(acc)
    acc.balance = amount
    acc.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)


# --- Total confirmed by the user (a single amount per platform) ---
def _adjust_rule(db: Session, platform: str) -> CategoryRule | None:
    return db.scalar(select(CategoryRule).where(
        CategoryRule.pattern == ADJUST_PREFIX + _norm(platform).replace(" ", "")))


def adjustment(db: Session, platform: str) -> tuple[Decimal, date | None]:
    """(factor, confirmation date): real value = estimate x factor."""
    r = _adjust_rule(db, platform)
    if r is None:
        return Decimal("1"), None
    factor, day = r.category.split("|")
    return Decimal(factor), date.fromisoformat(day)


def set_total(db: Session, platform: str, total: Decimal, day: date) -> None:
    """The real invested value in `platform` on `day`. Does not commit."""
    base = next((p["base"] for p in investment_values(db) if p["platform"] == platform
                 and p["mode"] == "market"), Decimal("0"))
    if base <= 0:
        raise ValueError("I have no prices for that platform yet, so I cannot estimate from there.")
    value = f"{total / base:.12f}|{day.isoformat()}"
    r = _adjust_rule(db, platform)
    if r:
        r.category = value
    else:
        db.add(CategoryRule(pattern=ADJUST_PREFIX + _norm(platform).replace(" ", ""),
                            category=value))
    db.flush()


def clear_adjustment(db: Session, broker: str) -> None:
    """Exact positions arrived: the previous factor no longer applies."""
    r = _adjust_rule(db, BROKER_NAMES.get(broker, broker))
    if r:
        db.delete(r)
        db.flush()


@contextmanager
def _keeping_total(db: Session, broker: str, on_date: date):
    """Assigning money that was already inside the confirmed total (date <= confirmation)
    must not add it again: it changes the split, not the total."""
    name = BROKER_NAMES.get(broker, broker)
    _, day = adjustment(db, name)
    if day is None or on_date > day:
        yield
        return
    before = sum((p["value"] for p in investment_values(db) if p["platform"] == name),
                 Decimal("0"))
    yield
    db.flush()
    set_total(db, name, before, day)


# --- Contribution split (e.g. MyInvestor: 80 EM / 60 SP500 / 60 MSCI) ---
def get_split(db: Session, broker: str) -> list[tuple[str, Decimal]]:
    r = db.scalar(select(CategoryRule).where(CategoryRule.pattern == SPLIT_PREFIX + broker))
    if not r or not r.category:
        return []
    out = []
    for part in r.category.split(";"):
        isin, amt = part.split("=")
        out.append((isin, Decimal(amt)))
    return out


def resolve_asset(db: Session, broker: str, text: str) -> Investment | None:
    """'EM', 'sp500', 'msci', 'acme'... -> matching position for that broker."""
    t = ALIASES.get(_norm(text).replace(" ", ""), _norm(text))
    compact = t.replace(" ", "")
    for inv in positions(db, broker):
        name = _norm(inv.asset)
        if t in name or compact in name.replace(" ", "") or (inv.isin or "").lower() == t:
            return inv
    return None


def set_split(db: Session, broker: str, pairs: list[tuple[str, Decimal]]) -> list[tuple[Investment, Decimal]]:
    """pairs: [(asset query, amount)]. Raises ValueError if any fails to match."""
    resolved = []
    for text, amt in pairs:
        if amt is None or amt <= 0:
            raise ValueError(f"Amount for \"{text}\" must be greater than 0")
        inv = resolve_asset(db, broker, text)
        if inv is None:
            raise ValueError(f"Cannot find \"{text}\" among your {BROKER_NAMES[broker]} holdings")
        resolved.append((inv, amt))
    value = ";".join(f"{inv.isin or inv.asset}={amt}" for inv, amt in resolved)
    pattern = SPLIT_PREFIX + broker
    r = db.scalar(select(CategoryRule).where(CategoryRule.pattern == pattern))
    if r:
        r.category = value
    else:
        db.add(CategoryRule(pattern=pattern, category=value))
    db.commit()
    return resolved


def _buy(db: Session, broker: str, inv: Investment, amount: Decimal, on_date: date,
         key: str, origin: str) -> Decimal:
    """Add units bought by `amount` today to a position (idempotent per `key`)."""
    if len(key) > 150:
        key = key[:100] + ":" + hashlib.sha1(key.encode()).hexdigest()[:24]
    if db.scalar(select(InvestmentEvent.id).where(InvestmentEvent.key == key)):
        return Decimal("-1")  # already processed
    price = inv.current_price
    if inv.yahoo_symbol:
        q = quote(inv.yahoo_symbol)
        if q:
            price = q[0]
    if not price:
        return Decimal("0")
    units = (amount / price).quantize(Decimal("0.000001"))
    inv.quantity = Decimal(inv.quantity or 0) + units
    inv.invested = _q(Decimal(inv.invested or 0) + amount)
    inv.current_price = price
    inv.current_value = _q(inv.quantity * price)
    inv.profit = _q(inv.current_value - inv.invested)
    db.add(InvestmentEvent(
        broker=broker, date=on_date, kind="buy", isin=inv.isin,
        name=inv.asset, units=units, price=price,
        amount=-amount, origin=origin, key=key,
    ))
    db.flush()
    return units


def contribution(db: Session, platform: str, amount: Decimal, on_date: date, ref: str) -> str:
    """Money sent to a platform from a bank account. Returns what happened:
    'split' | 'pending' | 'no_portfolio'. Does not commit."""
    broker = broker_of(platform)
    if not broker or amount <= 0 or not positions(db, broker):
        return "no_portfolio"
    split = get_split(db, broker)
    if split:
        total = sum(p for _, p in split)
        by_key = {(i.isin or i.asset): i for i in positions(db, broker)}
        unassigned = Decimal("0")
        for key, weight in split:
            share = _q(amount * weight / total)
            inv = by_key.get(key)
            with _keeping_total(db, broker, on_date):
                u = _buy(db, broker, inv, share, on_date, f"split:{ref}:{key}", "bank") \
                    if inv is not None else Decimal("0")
            if u == 0:  # no price today or holding no longer owned: keep it pending
                unassigned += share
        if unassigned <= 0:
            return "split"
        amount = unassigned
    k = f"pend:{ref}"
    if not db.scalar(select(InvestmentEvent.id).where(InvestmentEvent.key == k)):
        db.add(InvestmentEvent(
            broker=broker, date=on_date, kind="pending", amount=amount,
            origin="bank", key=k,
        ))
    return "pending"


def pending_contributions(db: Session) -> list[InvestmentEvent]:
    return db.scalars(select(InvestmentEvent).where(InvestmentEvent.kind == "pending")
                      .order_by(InvestmentEvent.date)).all()


def pending_tr_moves(db: Session) -> list[InvestmentEvent]:
    """Trade Republic cash movements to clarify. Those already inside the total the user
    confirmed (date <= confirmation) are not asked about."""
    q = select(InvestmentEvent).where(InvestmentEvent.kind == "tr_move")
    _, day = adjustment(db, BROKER_NAMES["traderepublic"])
    if day:
        q = q.where(InvestmentEvent.date > day)
    return db.scalars(q.order_by(InvestmentEvent.date, InvestmentEvent.id)).all()


def assign_pending(db: Session, ev_id: int, parts: list[tuple[str, Decimal | None]]) -> list[str]:
    """Assign a pending contribution, or cash that left Trade Republic.
    parts: [(asset query, amount|None=all)].
    A name that does not match an existing holding is searched on Yahoo and created."""
    ev = db.get(InvestmentEvent, ev_id)
    is_move = ev is not None and ev.kind == "tr_move"
    if ev is None or not (ev.kind == "pending" or (is_move and Decimal(ev.amount) < 0)):
        raise ValueError("That contribution is no longer pending.")
    total = abs(Decimal(ev.amount))
    remaining, done = total, []
    for text, amt in parts:
        amt = remaining if amt is None else amt
        if amt <= 0 or amt > remaining + Decimal("0.01"):
            raise ValueError(f"Amounts do not match {total} €")
        inv = resolve_asset(db, ev.broker, text)
        if inv is None:
            sym = symbol_for(None, text)
            if not sym:
                raise ValueError(f"Cannot find \"{text}\" in the market")
            q = quote(sym)
            inv = Investment(
                broker=ev.broker, asset=text.strip().title(), isin=None,
                quantity=Decimal("0"), invested=Decimal("0"), current_value=Decimal("0"),
                profit=Decimal("0"), valued_on=_broker_date(db, ev.broker),
                currency="EUR", yahoo_symbol=sym, auto_value=True,
                current_price=q[0] if q else None,
            )
            db.add(inv)
            db.flush()
        with _keeping_total(db, ev.broker, ev.date):
            u = _buy(db, ev.broker, inv, amt, ev.date, f"asig:{ev.id}:{inv.id}", "manual")
        if u == 0:  # taking it as done would lose that money
            raise ValueError(f"No price for {inv.asset} right now; try again later")
        done.append(f"{inv.asset}: {amt} € → {u} units")
        remaining -= amt
    if remaining > Decimal("0.01"):
        ev.amount = -remaining if is_move else remaining  # the remainder stays pending
    elif is_move:  # keep the row (and its key) so the sync does not import it again
        ev.kind, ev.amount = "resolved", Decimal("0")
    else:
        db.delete(ev)
    db.commit()
    return done


def sell_position(db: Session, ev_id: int, inv_id: int) -> str:
    """Apply a sale from money that came into Trade Republic ('tr_move'). Units at
    today's price; quantity and cost go down (average cost), the position is removed when it
    reaches ~0, and a 'sell' event is recorded for /returns."""
    from app.services.extractos import StatementEvent, portfolio_from_events
    ev = db.get(InvestmentEvent, ev_id)
    if ev is None or ev.kind != "tr_move" or Decimal(ev.amount) <= 0:
        raise ValueError("That movement is no longer pending.")
    inv = db.get(Investment, inv_id)
    if inv is None or inv.broker != ev.broker:
        raise ValueError("That asset is no longer in your portfolio.")
    held = Decimal(inv.quantity or 0)
    if held <= 0:
        raise ValueError(f"You have no units of {inv.asset} to sell.")
    sym = inv.yahoo_symbol or symbol_for(inv.isin, inv.asset)
    q = quote(sym) if sym else None
    price = q[0] if q else inv.current_price
    if not price or price <= 0:
        raise ValueError(f"No price for {inv.asset} right now; try again later")
    if q:
        inv.yahoo_symbol, inv.previous_price = sym, q[1]

    amount = Decimal(ev.amount)
    units = min((amount / price).quantize(Decimal("0.000001")), held)
    closed = held - units <= Decimal("0.000001")
    if closed:
        units = held

    isin = inv.isin or (inv.yahoo_symbol or inv.asset)[:20]
    history = portfolio_from_events([
        StatementEvent(date=e.date, kind=e.kind, isin=e.isin, name=e.name,
                       units=e.units, price=e.price, amount=e.amount, fee=e.fee)
        for e in db.scalars(select(InvestmentEvent).where(
            InvestmentEvent.broker == ev.broker, InvestmentEvent.kind.notin_(NOT_HISTORY))
            .order_by(InvestmentEvent.date, InvestmentEvent.id)).all()])
    if history.get(isin, {}).get("units", Decimal("0")) <= Decimal("0.000001"):
        # No buys on record: store the cost so the gain of the sale can be worked out.
        cost = _q(Decimal(inv.invested or 0))
        key = f"base:{ev.id}:{inv.id}"
        if not db.scalar(select(InvestmentEvent.id).where(InvestmentEvent.key == key)):
            db.add(InvestmentEvent(
                broker=ev.broker, date=min(inv.valued_on or ev.date, ev.date), kind="buy",
                isin=isin, name=inv.asset, units=held,
                price=(cost / held).quantize(Decimal("0.0001")), amount=-cost,
                fee=Decimal("0"), origin="manual", key=key))
            db.flush()

    name = inv.asset
    if closed:
        db.delete(inv)
    else:
        cost = Decimal(inv.invested or 0)
        inv.quantity = held - units
        inv.invested = max(Decimal("0"), _q(cost - _q(cost * units / held)))
        inv.current_price = price
        inv.current_value = _q(inv.quantity * price)
        inv.profit = _q(inv.current_value - inv.invested)
        inv.price_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    key = f"sell:{ev.id}:{inv_id}"
    if not db.scalar(select(InvestmentEvent.id).where(InvestmentEvent.key == key)):
        db.add(InvestmentEvent(
            broker=ev.broker, date=ev.date, kind="sell", isin=isin, name=name, units=units,
            price=price, amount=amount, fee=Decimal("0"), origin="manual", key=key))
    ev.kind, ev.amount = "resolved", Decimal("0")
    db.commit()
    return (f"Sale of {name}: {units.normalize():f} units at {price:.2f} €"
            + (" (position closed)" if closed else ""))


def classify_tr_move(db: Session, ev_id: int, kind: str) -> Decimal:
    """Settle a 'tr_move' as dividend, interest or ignored. Returns its amount."""
    ev = db.get(InvestmentEvent, ev_id)
    if ev is None or ev.kind != "tr_move":
        raise ValueError("That movement is no longer pending.")
    amount = abs(Decimal(ev.amount))
    if kind in ("dividend", "interest"):
        if Decimal(ev.amount) <= 0:
            raise ValueError("Only incoming money can be a dividend or interest.")
        ev.kind, ev.origin = kind, "manual"
    elif kind == "ignored":
        ev.kind, ev.amount = "ignored", Decimal("0")
    else:
        raise ValueError(f"Unknown kind: {kind}")
    db.commit()
    return amount


def _broker_date(db: Session, broker: str) -> date:
    return db.scalar(select(func.max(Investment.valued_on)).where(
        Investment.broker == broker)) or date.today()


# --- What counts towards net worth ---
def investment_values(db: Session) -> list[dict]:
    """Per platform: {platform, value, invested, today, mode: market|capital, positions}.
    In market mode also `base` (the estimate before your adjustment) and `confirmed`
    (date of the last total you gave, or None)."""
    from app.services.aggregation import invested_capital, latest_investments
    all_latest = latest_investments(db)
    out, with_positions = [], set()
    for broker, name in BROKER_NAMES.items():
        ps = [i for i in all_latest if i.broker == broker]
        if not ps:
            continue
        # When real holdings (units > 0) exist, legacy zero-unit rows entered
        # manually earlier are superseded and excluded.
        real = [i for i in ps if i.quantity and i.quantity > 0]
        ps = real or ps
        with_positions.add(_norm(name).replace(" ", ""))
        value = sum((Decimal(p.current_value or 0) for p in ps), Decimal("0"))
        invested = sum((Decimal(p.invested or 0) for p in ps), Decimal("0"))
        today = sum((Decimal(p.quantity) * (p.current_price - p.previous_price)
                     for p in ps if p.quantity and p.current_price and p.previous_price), Decimal("0"))
        factor, confirmed = adjustment(db, name)
        out.append({
            "platform": name, "value": _q(value * factor), "base": value,
            "invested": _q(invested), "today": _q(today * factor), "mode": "market",
            "positions": ps, "confirmed": confirmed,
        })
    others = [i for i in all_latest if i.broker not in BROKERS.values()]
    for broker in sorted({i.broker for i in others}):  # e.g. Kraken: valued as before
        ps = [i for i in others if i.broker == broker]
        base = sum((Decimal(i.current_value or 0) for i in ps), Decimal("0"))
        factor, confirmed = adjustment(db, broker.title())
        out.append({
            "platform": broker.title(), "confirmed": confirmed,
            "value": _q(base * factor), "base": base,
            "invested": _q(sum((Decimal(i.invested or 0) for i in ps), Decimal("0"))),
            "today": Decimal("0"), "mode": "market", "positions": ps,
        })
    for c in invested_capital(db):
        b = broker_of(c.name)
        if b and _norm(BROKER_NAMES[b]).replace(" ", "") in with_positions:
            continue  # "TR", "TradeRepublic"... already market-valued
        if _norm(c.name).replace(" ", "") not in with_positions:
            out.append({
                "platform": c.name, "value": _q(c.balance), "invested": _q(c.balance),
                "today": Decimal("0"), "mode": "capital", "positions": [],
            })
    return out


def counted_positions(db: Session) -> list[Investment]:
    """The positions that really add up: the same ones investment_values uses."""
    return [i for p in investment_values(db) for i in p["positions"]]


# --- Returns: dividends, interest, realised gains ---
def returns(db: Session) -> dict:
    from app.services.extractos import StatementEvent, returns_summary
    evs = [
        StatementEvent(date=e.date, kind=e.kind, isin=e.isin, name=e.name,
                       units=e.units, price=e.price, amount=e.amount, fee=e.fee)
        for e in db.scalars(select(InvestmentEvent).where(
            InvestmentEvent.kind.notin_(NOT_HISTORY))
                            .order_by(InvestmentEvent.date, InvestmentEvent.id)).all()
    ]
    return returns_summary(evs) if evs else {}


# --- Manual position adjustment (/adjust) ---
def adjust_position(db: Session, broker: str, text: str, value: Decimal,
                    gain: Decimal | None = None, isin: str | None = None) -> Investment:
    """Set a position from today's value (and optional gain shown by the broker app):
    units = value / price; cost = value - gain. Creates the position if missing
    by resolving its symbol on Yahoo."""
    inv = resolve_asset(db, broker, text) if not isin else next(
        (i for i in positions(db, broker) if i.isin == isin), None)
    if inv is None:
        sym = symbol_for(isin, text)
        if not sym:
            raise ValueError(f"Cannot find \"{text}\" in the market")
        inv = Investment(
            broker=broker, asset=text.strip(), isin=isin, quantity=Decimal("0"),
            invested=Decimal("0"), current_value=Decimal("0"), profit=Decimal("0"),
            valued_on=_broker_date(db, broker), currency="EUR",
            yahoo_symbol=sym, auto_value=True,
        )
        db.add(inv)
        db.flush()
    sym = inv.yahoo_symbol or symbol_for(inv.isin, inv.asset)
    q = quote(sym) if sym else None
    if not q:
        raise ValueError(f"No price available for {inv.asset} right now; try again later")
    if value <= 0:
        raise ValueError("Value must be greater than 0")
    inv.yahoo_symbol, (inv.current_price, inv.previous_price) = sym, q
    inv.quantity = (value / inv.current_price).quantize(Decimal("0.000001"))
    inv.current_value = _q(value)
    if gain is not None:
        inv.invested = _q(value - gain)
    elif not inv.invested:
        inv.invested = _q(value)
    inv.profit = _q(inv.current_value - inv.invested)
    inv.price_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    clear_adjustment(db, broker)
    db.commit()
    return inv


def isins_with_sells(db: Session) -> set[str]:
    """Assets with sells in the event history: average-cost return may differ
    from the broker's display, which allocates realised P&L differently."""
    return {
        i for i in db.scalars(
            select(InvestmentEvent.isin).where(
                InvestmentEvent.kind == "sell", InvestmentEvent.isin.is_not(None)
            ).distinct()
        ).all()
    }
