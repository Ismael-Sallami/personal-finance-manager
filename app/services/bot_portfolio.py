"""Bot: investment portfolio (/portfolio, /returns, /split, /adjust, statements).

Messages use Telegram HTML. Tables are wrapped in <pre> so columns align.
"""
from __future__ import annotations

import html
import secrets
from collections import OrderedDict
from decimal import Decimal

from app.format import money

_PEND: "OrderedDict[str, tuple[int, list[int]]]" = OrderedDict()   # token -> (event_id, [position_ids])
_TR_MOVES: "OrderedDict[str, tuple[int, list[int]]]" = OrderedDict()  # token -> (tr_move id, [position_ids])
_WAITING_SPLIT: dict[str, int] = {}                               # "ev" -> pending event id


def _db():
    from app.services import bot
    return bot.SessionLocal()


def _sign(x: Decimal) -> str:
    return "🟢" if x > 0 else "🔴" if x < 0 else "⚪"


def _pct(a: Decimal, b: Decimal) -> str:
    return f"{(a / b * 100):+.1f}%" if b else "—"


def _num(x: Decimal, dec: int = 2) -> str:
    """1234.5 -> '1,234.50' (no currency symbol), for aligned <pre> tables."""
    s = f"{abs(x):,.{dec}f}"
    return ("-" if x < 0 else "") + s


def _table(ps, approx: set | frozenset = frozenset()) -> str:
    rows = []
    for p in sorted(ps, key=lambda i: Decimal(i.current_value or 0), reverse=True):
        value, cost = Decimal(p.current_value or 0), Decimal(p.invested or 0)
        today = (Decimal(p.quantity) * (p.current_price - p.previous_price)
                 if p.quantity and p.current_price and p.previous_price else None)
        mark = "*" if p.isin in approx else ""
        name = html.escape(((p.asset or p.isin or "?")[:14 - len(mark)]) + mark)
        ret = f"{((value - cost) / cost * 100):+.1f}%" if cost else "  —  "
        today_s = f"{_num(today)}" if today is not None else "—"
        rows.append(f"{_sign(value - cost)} {name:<14} {_num(value):>9} {ret:>7} {today_s:>7}")
    return "<pre>   asset             value  return   today\n" + "\n".join(rows) + "</pre>"


def portfolio_txt() -> tuple[str, dict | None]:
    from app.services import portfolio
    from app.services.bot import _kb
    db = _db()
    try:
        parts = portfolio.investment_values(db)
        approx = portfolio.isins_with_sells(db)
        if not parts:
            return (
                "📈 No investments yet. Send me your broker statement (PDF/CSV) "
                "or use <code>/adjust MyInvestor \"Global Index\" 1500 200</code>.",
                None,
            )
        total = sum(p["value"] for p in parts)
        invested = sum(p["invested"] for p in parts)
        today = sum(p["today"] for p in parts)
        last = max(
            (i.price_updated_at.replace(tzinfo=None) for p in parts for i in p["positions"]
             if i.price_updated_at),
            default=None,
        )
        lines = [
            f"📈 <b>Portfolio · {money(total)}</b>",
            f"Invested {money(invested)} · {_sign(total - invested)} "
            f"<b>{'+' if total >= invested else ''}{money(total - invested)}</b> ({_pct(total - invested, invested)})",
            f"Today {_sign(today)} {'+' if today >= 0 else ''}{money(today)}",
        ]
        for p in parts:
            g = p["value"] - p["invested"]
            if p["mode"] == "market":
                lines.append(
                    f"\n<b>{html.escape(p['platform'])}</b> · {money(p['value'])} "
                    f"({_pct(g, p['invested'])}, today {'+' if p['today'] >= 0 else ''}{money(p['today'])})"
                )
                lines.append(_table(p["positions"], approx))
            else:
                lines.append(
                    f"\n<b>{html.escape(p['platform'])}</b> · {money(p['value'])} "
                    "<i>(invested capital: no market price; set with /adjust)</i>"
                )
        pend = portfolio.pending_contributions(db)
        if pend:
            lines.append(
                "\n💤 Unassigned: " + ", ".join(
                    f"{money(e.amount)} on {portfolio.BROKER_NAMES.get(e.broker, e.broker)}"
                    for e in pend
                ) + " → /pending"
            )
        if any(i.isin in approx for p in parts for i in p["positions"]):
            lines.append(
                "\n<i>* Partial sells on record: approximate return (average cost); "
                "your broker may show a different figure; realised gains are in /returns.</i>"
            )
        lines.append(
            f"\n<i>Prices {last:%d/%m %H:%M} (funds: NAV lags 1-2 days)</i>"
            if last else "\n<i>No prices yet: tap 🔄 Refresh prices</i>"
        )
    finally:
        db.close()
    kb = _kb([
        [("💰 Returns", "cv:returns"), ("📊 Chart", "cv:chart")],
        [("🔄 Refresh prices", "cv:prices"), ("🧮 Split", "cv:split")],
        [("📥 How to update", "cv:help")],
    ])
    return "\n".join(lines), kb


def returns_txt() -> str:
    from app.services import portfolio
    db = _db()
    try:
        r = portfolio.returns(db)
        from sqlalchemy import select
        from app.models import InvestmentEvent
        from app.services.extractos import StatementEvent, portfolio_from_events
        sales = []
        for broker in portfolio.BROKERS.values():
            evs = [
                StatementEvent(
                    date=e.date, kind=e.kind, isin=e.isin, name=e.name,
                    units=e.units, price=e.price, amount=e.amount, fee=e.fee,
                )
                for e in db.scalars(
                    select(InvestmentEvent).where(
                        InvestmentEvent.broker == broker,
                        InvestmentEvent.kind.notin_(portfolio.NOT_HISTORY),
                    ).order_by(InvestmentEvent.date, InvestmentEvent.id)
                ).all()
            ]
            for isin, d in portfolio_from_events(evs).items():
                if d.get("realised"):
                    sales.append((d.get("name") or isin, Decimal(d["realised"])))
    finally:
        db.close()
    if not r:
        return "💰 No investment history yet. Send me your Trade Republic transactions CSV."
    net = r["dividends"] + r["interest"] + r["realised"] + r["fees"] + r["taxes"]
    lines = [
        "💰 <b>Investment returns</b>",
        f"Dividends: {money(r['dividends'])}",
        f"Interest: {money(r['interest'])}",
        f"Realised gains: {_sign(r['realised'])} {money(r['realised'])}",
        f"Fees: {money(r['fees'])} · Taxes: {money(r['taxes'])}",
        f"<b>Net: {_sign(net)} {money(net)}</b>",
    ]
    if r.get("by_year"):
        lines.append("\n<pre>year     divid.  interest    sales")
        for y, d in r["by_year"].items():
            lines.append(f"{y} {_num(d['dividends']):>9} {_num(d['interest']):>9} {_num(d['realised']):>8}")
        lines[-1] += "</pre>"
    if sales:
        lines.append("\n<b>Realised gains by asset</b>")
        lines += [
            f"{_sign(v)} {html.escape(n[:28])}: {money(v)}"
            for n, v in sorted(sales, key=lambda x: x[1], reverse=True)
        ]
    return "\n".join(lines)


def chart() -> bytes | None:
    from app.services import portfolio
    from app.services.reports.charts import donut
    db = _db()
    try:
        ps = [i for p in portfolio.investment_values(db) for i in p["positions"]]
    finally:
        db.close()
    if not ps:
        return None
    ps.sort(key=lambda i: Decimal(i.current_value or 0), reverse=True)
    return donut([i.asset[:18] for i in ps], [float(i.current_value or 0) for i in ps], "Your portfolio")


def refresh_prices_txt() -> str:
    from app.services import portfolio
    db = _db()
    try:
        r = portfolio.value_all(db)
    finally:
        db.close()
    missing = f" · no price: {html.escape(', '.join(r['no_price']))}" if r["no_price"] else ""
    return f"🔄 Prices updated ({r['valued']} positions){missing}."


# --- /split ---
def split_txt(arg: str) -> str:
    from app.services import portfolio
    parts = (arg or "").split()
    db = _db()
    try:
        if len(parts) >= 3:
            broker = portfolio.broker_of(parts[0])
            if not broker:
                return "Usage: <code>/split MyInvestor EM 50 SP500 100 MSCI 50</code>"
            from app.services.bot_banks import _parse_amount
            pairs, rest = [], parts[1:]
            while rest:
                idx = next((i for i, t in enumerate(rest) if _parse_amount(t) is not None), None)
                if not idx:
                    return "Usage: <code>/split MyInvestor EM 50 SP500 100 MSCI 50</code>"
                pairs.append((" ".join(rest[:idx]), _parse_amount(rest[idx])))
                rest = rest[idx + 1:]
            try:
                done = portfolio.set_split(db, broker, pairs)
            except ValueError as e:
                return f"⚠ {html.escape(str(e))}"
            total = sum(i for _, i in done)
            return (
                f"🧮 <b>{portfolio.BROKER_NAMES[broker]} split</b> ({money(total)}/month)\n"
                + "\n".join(f"• {html.escape(inv.asset)}: {money(i)} ({i / total * 100:.0f}%)" for inv, i in done)
                + "\n\nEvery bank contribution I detect will be split this way at that day's price."
            )
        lines = ["🧮 <b>Contribution splits</b>"]
        for broker, name in portfolio.BROKER_NAMES.items():
            rep = portfolio.get_split(db, broker)
            if rep:
                by_key = {(i.isin or i.asset): i.asset for i in portfolio.positions(db, broker)}
                lines.append(f"\n<b>{name}</b>: " + ", ".join(
                    f"{html.escape(by_key.get(k, k))} {money(v)}" for k, v in rep))
            else:
                lines.append(f"\n<b>{name}</b>: no split set (I will ask what you bought)")
        lines.append("\nChange: <code>/split MyInvestor EM 50 SP500 100 MSCI 50</code>")
        return "\n".join(lines)
    finally:
        db.close()


# --- /adjust ---
def adjust_txt(arg: str) -> str:
    """/adjust <platform> <asset...> <value> [gain | gain%]"""
    from app.services import portfolio
    from app.services.bot_banks import _parse_amount
    toks = (arg or "").split()
    if len(toks) < 3 or not portfolio.broker_of(toks[0]):
        return (
            "Usage: <code>/adjust MyInvestor MSCI 1500 200</code>\n"
            "(platform, asset, today's value and optional gain in € or %: "
            "<code>/adjust TR Gold 500 -5%</code>)"
        )
    pct = None
    if toks and toks[-1].endswith("%") and _parse_amount(toks[-1].rstrip("%")) is not None:
        pct = _parse_amount(toks.pop().rstrip("%"))  # return shown by the broker app
    nums = []
    while toks and _parse_amount(toks[-1]) is not None and len(nums) < (1 if pct is not None else 2):
        nums.insert(0, _parse_amount(toks.pop()))
    asset = " ".join(toks[1:]).strip('"')
    if not nums or not asset:
        return "Usage: <code>/adjust MyInvestor MSCI 1500 200</code>"
    if pct is not None:  # gain = value - value / (1 + pct/100)
        if pct <= -100:
            return "⚠ Return percentage must be greater than -100%"
        nums.append(nums[0] - nums[0] / (1 + pct / 100))
    db = _db()
    try:
        inv = portfolio.adjust_position(
            db, portfolio.broker_of(toks[0]), asset, nums[0],
            nums[1] if len(nums) > 1 else None,
        )
        from app.services.aggregation import snapshot_today
        snapshot_today(db)
        return (
            f"✅ <b>{html.escape(inv.asset)}</b>: {inv.quantity} units × "
            f"{money(inv.current_price)} = {money(inv.current_value)} · invested {money(inv.invested)} "
            f"({_pct(inv.current_value - inv.invested, inv.invested)})"
        )
    except ValueError as e:
        return f"⚠ {html.escape(str(e))}"
    finally:
        db.close()


# --- Trade Republic cash movements (waiting for an answer) ---
def tr_move_card(header: str = "") -> tuple[str, dict] | None:
    from app.services import portfolio
    from app.services.bot import _kb
    db = _db()
    try:
        moves = portfolio.pending_tr_moves(db)
        if not moves:
            return None
        ev = moves[0]
        ps = sorted(portfolio.positions(db, ev.broker), key=lambda i: i.asset)
        token = secrets.token_urlsafe(6)
        _TR_MOVES[token] = (ev.id, [p.id for p in ps])
        while len(_TR_MOVES) > 30:
            _TR_MOVES.popitem(last=False)
        detail = f"\n<i>{html.escape(ev.name)}</i>" if ev.name else ""
        incoming = Decimal(ev.amount) > 0
        if incoming:
            text = (header + f"💰 {money(ev.amount)} came into Trade Republic. What is it?\n"
                    f"📅 {ev.date:%d/%m}{detail}")
        else:
            text = (header + f"🛒 {money(abs(ev.amount))} left your Trade Republic cash. "
                    f"What did you buy?\n📅 {ev.date:%d/%m}{detail}\n"
                    "I work out the units at today's price.")
        buttons = [(("Sale of " if incoming else "") + html.unescape(p.asset[:20]),
                    f"tr:{token}:{'s' if incoming else 'b'}:{i}") for i, p in enumerate(ps)]
        rows = [buttons[j:j + 2] for j in range(0, len(buttons), 2)]
        if incoming:
            rows.append([("💵 Dividend", f"tr:{token}:div"), ("🏦 Interest", f"tr:{token}:int")])
        else:
            rows.append([("✏️ Split or add another", f"tr:{token}:r")])
        rows.append([("🔄 Something else (ignore)", f"tr:{token}:ign")])
    finally:
        db.close()
    return text, _kb(rows)


def answer_tr_move(data: str) -> tuple[str, dict | None, bool]:
    """-> (text, keyboard, continue_to_next)"""
    from app.models import Investment
    from app.services import portfolio
    _, token, action = (data.split(":", 2) + ["", ""])[:3]
    saved = _TR_MOVES.pop(token, None)
    if not saved:
        return "⚠ Expired. Run /pending again.", None, False
    ev_id, ids = saved
    if action == "r":
        _WAITING_SPLIT["ev"] = ev_id
        return SPLIT_HELP, None, False
    db = _db()
    try:
        if action == "ign":
            portfolio.classify_tr_move(db, ev_id, "ignored")
            return "🔄 Ignored (your portfolio does not change).", None, True
        if action in ("div", "int"):
            kind = "dividend" if action == "div" else "interest"
            amount = portfolio.classify_tr_move(db, ev_id, kind)
            icon = "💵 Dividend" if action == "div" else "🏦 Interest"
            return f"{icon} of {money(amount)} saved in /returns.", None, True
        side, _, idx = action.partition(":")
        inv_id = ids[int(idx)]
        if side == "s":
            return f"✅ {html.escape(portfolio.sell_position(db, ev_id, inv_id))}", None, True
        inv = db.get(Investment, inv_id)
        if inv is None:
            raise ValueError("That asset is no longer in your portfolio; run /pending again")
        done = portfolio.assign_pending(db, ev_id, [(inv.isin or inv.asset, None)])
        return "✅ " + "\n".join(html.escape(h) for h in done), None, True
    except (ValueError, IndexError) as e:
        db.rollback()
        return f"⚠ {html.escape(str(e))}", None, False
    finally:
        db.close()


SPLIT_HELP = ("✏️ Type what and how much, e.g.:\n<code>Acme 200 BetaCorp 100</code>\n"
              "For a new stock, type its name (e.g. <code>Gamma 150</code>).")


# --- Pending contribution assignment (Trade Republic) ---
def pending_card(header: str = "") -> tuple[str, dict] | None:
    from app.services import portfolio
    from app.services.bot import _kb
    db = _db()
    try:
        pend = portfolio.pending_contributions(db)
        if not pend:
            return None
        ev = pend[0]
        ps = sorted(portfolio.positions(db, ev.broker), key=lambda i: i.asset)
        token = secrets.token_urlsafe(6)
        _PEND[token] = (ev.id, [p.id for p in ps])
        while len(_PEND) > 30:
            _PEND.popitem(last=False)
        text = (
            header + f"📈 <b>You sent {money(ev.amount)} to "
            f"{portfolio.BROKER_NAMES.get(ev.broker, ev.broker)}</b> ({ev.date:%d/%m})\n"
            "What did you buy? I will calculate units at today's price."
        )
        buttons = [(html.unescape(p.asset[:20]), f"cp:{token}:{i}") for i, p in enumerate(ps)]
        rows = [buttons[j:j + 2] for j in range(0, len(buttons), 2)]
        rows.append([("✏️ Split or add another", f"cp:{token}:r")])
        rows.append([("💤 Still uninvested", f"cp:{token}:s")])
    finally:
        db.close()
    return text, _kb(rows)


def answer_pending(data: str) -> tuple[str, dict | None, bool]:
    """-> (text, keyboard, continue_to_next)"""
    from app.services import portfolio
    _, token, choice = (data.split(":", 2) + ["", ""])[:3]
    saved = _PEND.pop(token, None)
    if not saved:
        return "⚠ Expired. Run /pending again.", None, False
    ev_id, ids = saved
    if choice == "s":
        return "💤 Leaving it pending; I will ask you again later.", None, False
    if choice == "r":
        _WAITING_SPLIT["ev"] = ev_id
        return SPLIT_HELP, None, False
    db = _db()
    try:
        from app.models import Investment
        inv = db.get(Investment, ids[int(choice)])
        if inv is None:
            raise ValueError("That asset is no longer in your portfolio; run /pending again")
        done = portfolio.assign_pending(db, ev_id, [(inv.isin or inv.asset, None)])
    except (ValueError, IndexError) as e:
        db.rollback()
        return f"⚠ {html.escape(str(e))}", None, False
    finally:
        db.close()
    return "✅ " + "\n".join(html.escape(h) for h in done), None, True


def waiting_for_split() -> bool:
    return "ev" in _WAITING_SPLIT


def split_typed(text: str) -> str:
    from app.services import portfolio
    from app.services.bot_banks import _parse_amount
    ev_id = _WAITING_SPLIT.pop("ev", None)
    toks, parts = text.split(), []
    while toks:
        i = next((k for k, w in enumerate(toks) if _parse_amount(w) is not None), None)
        if i is None or i == 0:
            return "⚠ Format: <code>Acme 200 BetaCorp 100</code>"
        parts.append((" ".join(toks[:i]), _parse_amount(toks[i])))
        toks = toks[i + 1:]
    db = _db()
    try:
        done = portfolio.assign_pending(db, ev_id, parts)
    except ValueError as e:
        db.rollback()
        _WAITING_SPLIT["ev"] = ev_id
        return f"⚠ {html.escape(str(e))}. Try again."
    finally:
        db.close()
    return "✅ " + "\n".join(html.escape(h) for h in done)


# --- Statements sent to the bot ---
def import_file(filename: str, content: bytes, db=None) -> str:
    from app.services import portfolio
    from app.services.extractos import detect_and_read
    try:
        res = detect_and_read(filename, content)
    except ValueError:
        return (
            "⚠ Unrecognised file. Supported: <b>Trade Republic</b> net-worth statement (PDF) "
            "or transactions export (CSV); <b>MyInvestor</b> orders or movements (CSV)."
        )
    own = db is None
    db = db or _db()
    try:
        r = portfolio.import_statement(db, res)
    finally:
        if own:
            db.close()
    names = {
        "tr_net_worth": "net-worth statement",
        "tr_transactions": "transactions history",
        "mi_orders": "orders",
        "mi_movements": "account movements",
    }
    lines = [
        f"📥 <b>{html.escape(r['platform'])}</b> · {names.get(r['type'], r['type'])}",
        f"{r['new_events']} new events saved to history",
    ]
    if r["positions"]:
        lines.append(f"{r['positions']} positions updated in detail")
    lines += [f"<i>{html.escape(w)}</i>" for w in r["warnings"][:4]]
    lines.append("\nView in /portfolio")
    return "\n".join(lines)


HELP_STATEMENT = (
    "📥 <b>Update in detail with a statement</b>\n"
    "Send it here as a document:\n"
    "• <b>Trade Republic</b>: Profile → Documents → Net worth statement (PDF) for "
    "exact units, or Settings → Export transactions (CSV) for cost basis, sells, "
    "dividends and interest.\n"
    "• <b>MyInvestor</b>: orders or movements CSVs are saved to history; "
    "units are calibrated with <code>/adjust MyInvestor MSCI 1500 200</code>."
)
