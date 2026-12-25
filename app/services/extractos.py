"""Deterministic parsers (no AI) for broker-exported statements.

Supported formats (detected by header or PDF text, not by filename):
- Trade Republic: net-worth statement (PDF) and transactions export (CSV).
- MyInvestor: fund orders (CSV `;`) and cash account movements (CSV `;`).

All amounts use Decimal. Convention for `StatementEvent.amount`: cash impact
WITHOUT fee (negative for buys, positive for sells/dividends/interest); fees go
separately (positive) in `fee` and are added to buy cost / subtracted from
sell proceeds.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

ZERO = Decimal("0")


@dataclass
class StatementPosition:
    isin: str
    name: str
    units: Decimal
    price: Decimal | None = None
    value: Decimal | None = None


@dataclass
class StatementEvent:
    date: date
    kind: str  # buy|sell|dividend|interest|tax|fee|deposit|withdrawal|other
    isin: str | None = None
    name: str | None = None
    units: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal = ZERO
    fee: Decimal = ZERO


@dataclass
class StatementResult:
    platform: str
    file_type: str
    date: date | None = None
    positions: list[StatementPosition] = field(default_factory=list)
    events: list[StatementEvent] = field(default_factory=list)
    cash: Decimal | None = None
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- utilities

def _num_es(s: str | None) -> Decimal | None:
    """'1.270,44' -> Decimal('1270.44'); accepts currency suffix ('60 EUR')."""
    if s is None:
        return None
    s = re.sub(r"[^\d,.\-+]", "", s.strip())
    if not s:
        return None
    # "13.13" or "0.9840" use a decimal dot; "1.270" is one thousand two hundred and seventy.
    if not re.fullmatch(r"[-+]?(\d+\.(\d{1,2}|\d{4,})|0\.\d+)", s):
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _num(s: str | None) -> Decimal | None:
    """Decimal-dot number (Trade Republic CSV)."""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _date_dmy(s: str) -> date:
    return datetime.strptime(s.strip(), "%d/%m/%Y").date()


def _decode(content: bytes) -> str:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return unicodedata.normalize("NFC", content.decode(enc))
        except UnicodeDecodeError:
            continue
    raise ValueError("unrecognised format")


_ISIN = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b")


# ---------------------------------------------------------------- Trade Republic PDF

_RE_POS = re.compile(r"^([\d.,]+) unidades (.+?) ([\d.,]+) ([\d.,]+)$")


def _read_tr_pdf(content: bytes, text: str | None = None) -> StatementResult:
    if text is None:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(content)) as pdf:
            text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    res = StatementResult("Trade Republic", "tr_net_worth", None)
    m = re.search(r"EXTRACTO DEL PATRIMONIO NETO\s+a (\d{2})\.(\d{2})\.(\d{4})", text)
    if m:
        res.date = date(int(m[3]), int(m[2]), int(m[1]))
    m = re.search(r"Cuenta corriente\s+([\d.,]+)\s*EUR", text)
    if m:
        res.cash = _num_es(m[1])
    pending = None
    for line in text.splitlines():
        line = line.strip()
        mp = _RE_POS.match(line)
        if mp:
            pending = StatementPosition("", mp[2].strip(), _num_es(mp[1]), _num_es(mp[3]), _num_es(mp[4]))
            continue
        mi = re.match(r"^ISIN:\s*([A-Z0-9]{12})", line)
        if mi and pending:
            pending.isin = mi[1]
            res.positions.append(pending)
            pending = None
    if pending:
        res.warnings.append(f"position without ISIN: {pending.name}")
    if not res.positions:
        res.warnings.append("no positions found")
    return res


# ---------------------------------------------------------------- Trade Republic CSV

def _read_tr_csv(text: str) -> StatementResult:
    res = StatementResult("Trade Republic", "tr_transactions", None)
    rows = list(csv.DictReader(io.StringIO(text)))
    # Chronological order including time: a same-day sell never runs before its buy.
    rows.sort(key=lambda r: (r.get("datetime") or r.get("date") or ""))
    migrations: dict[str, Decimal] = {}
    cash = ZERO
    for r in rows:
        tr_type = (r.get("type") or "").strip()
        try:
            ev_date = date.fromisoformat((r.get("date") or "")[:10])
        except ValueError:
            res.warnings.append(f"row without valid date ({tr_type})")
            continue
        amount = _num(r.get("amount")) or ZERO
        fee = abs(_num(r.get("fee")) or ZERO)
        tax = _num(r.get("tax")) or ZERO
        shares = _num(r.get("shares"))
        price = _num(r.get("price"))
        sym = (r.get("symbol") or "").strip() or None
        name = (r.get("name") or "").strip() or None
        desc = r.get("description") or ""
        if tr_type != "MIGRATION":
            cash += amount - fee + tax
        ev = None
        if tr_type in ("BUY", "SELL"):
            op_amount = amount
            if not op_amount and shares and price:
                # Shares allocated in an IPO arrive without cash amount (paid on
                # subscription). Cost = units x price.
                op_amount = (abs(shares) * price).quantize(Decimal("0.01"))
                op_amount = -op_amount if tr_type == "BUY" else op_amount
            ev = StatementEvent(
                ev_date, "buy" if tr_type == "BUY" else "sell", sym, name,
                abs(shares) if shares is not None else None, price, op_amount, fee,
            )
        elif tr_type == "DIVIDEND":
            ev = StatementEvent(ev_date, "dividend", sym, name, shares, None, amount, fee)
        elif tr_type == "INTEREST_PAYMENT":
            ev = StatementEvent(ev_date, "interest", None, None, None, None, amount, fee)
        elif tr_type == "TAX_OPTIMIZATION":
            mi = _ISIN.search(desc)
            res.events.append(StatementEvent(ev_date, "tax", mi[1] if mi else None, name, amount=tax))
            continue
        elif tr_type == "MANUAL_CASH_TRANSFER":
            kd = "tax" if "tax" in desc.lower() else ("deposit" if amount >= 0 else "withdrawal")
            ev = StatementEvent(ev_date, kd, None, None, amount=amount, fee=fee)
        elif tr_type in ("CUSTOMER_INPAYMENT", "TRANSFER_INBOUND", "TRANSFER_INSTANT_INBOUND"):
            ev = StatementEvent(ev_date, "deposit", amount=amount, fee=fee)
        elif tr_type in ("TRANSFER_OUTBOUND", "TRANSFER_INSTANT_OUTBOUND"):
            ev = StatementEvent(ev_date, "withdrawal", amount=amount, fee=fee)
        elif tr_type == "MIGRATION":
            if sym and shares is not None:
                migrations[sym] = migrations.get(sym, ZERO) + shares
            continue
        elif tr_type == "IPO_SUBSCRIPTION":
            ev = StatementEvent(ev_date, "other", sym, name, None, None, amount, fee)
            res.warnings.append(f"{ev_date}: IPO_SUBSCRIPTION {sym} amount {amount} without units")
        else:
            ev = StatementEvent(ev_date, "other", sym, name, shares, price, amount, fee)
            if tr_type != "CARD_TRANSACTION":
                res.warnings.append(f"{ev_date}: unknown type {tr_type}")
        res.events.append(ev)
        # Withheld tax on dividends/interest stored as a separate event.
        if tax and tr_type in ("DIVIDEND", "INTEREST_PAYMENT"):
            res.events.append(StatementEvent(
                ev_date, "tax", sym if tr_type == "DIVIDEND" else None, name, amount=tax,
            ))
    for sym, net in migrations.items():
        if net != 0:
            res.warnings.append(f"MIGRATION {sym} does not balance: net {net}")
    res.events.sort(key=lambda e: e.date)
    res.cash = cash
    res.positions = [
        StatementPosition(isin, d["name"] or isin, d["units"], None, None)
        for isin, d in portfolio_from_events(res.events).items() if d["units"] > Decimal("1e-9")
    ]
    if res.events:
        res.date = max(e.date for e in res.events)
    return res


# ---------------------------------------------------------------- MyInvestor orders

def _read_mi_orders(text: str) -> StatementResult:
    res = StatementResult("MyInvestor", "mi_orders", None)
    units: dict[str, Decimal] = {}
    cost: dict[str, Decimal] = {}
    for raw in csv.DictReader(io.StringIO(text), delimiter=";"):
        row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        try:
            ev_date = _date_dmy(row["Fecha de la orden"])
        except (KeyError, ValueError):
            res.warnings.append("order without valid date")
            continue
        isin = row.get("ISIN", "")
        amt = _num_es(row.get("Importe estimado"))
        qty = _num_es(row.get("Nº de participaciones"))
        status = row.get("Estado", "")
        if status.lower() != "finalizada" or qty is None or amt is None:
            res.warnings.append(f"{ev_date} {isin}: unfinished or incomplete order ({status or 'no status'}), ignored")
            continue
        res.events.append(StatementEvent(ev_date, "buy", isin, None, qty, amt / qty if qty else None, -amt))
        units[isin] = units.get(isin, ZERO) + qty
        cost[isin] = cost.get(isin, ZERO) + amt
        res.date = max(res.date, ev_date) if res.date else ev_date
    res.positions = [
        StatementPosition(i, i, u, (cost[i] / u) if u else None, cost[i]) for i, u in units.items()
    ]
    return res


# ---------------------------------------------------------------- MyInvestor movements

_RE_FUND = re.compile(
    r"(@|\b(INDEX|ETF|ETC|FUND|FONDO|ACC|STOCK|MSCI|S&P|GOLD|BITCOIN|FIDELITY|VANGUARD|INVESCO|"
    r"ISHARES|AMUNDI|BLACKROCK|MARKETS|EMERG\w*|WORLD)\b)", re.I)


def _read_mi_movements(text: str) -> StatementResult:
    res = StatementResult("MyInvestor", "mi_movements", None)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    balance = ZERO
    for ln in lines[1:]:
        parts = [x.strip() for x in ln.split(";")]
        if len(parts) < 5:
            res.warnings.append(f"unreadable row: {len(parts)} fields")
            continue
        try:
            ev_date = _date_dmy(parts[0])
        except ValueError:
            res.warnings.append("row without valid date")
            continue
        # Rows with an extra semicolon: concept = everything between value date and amount.
        concept = ";".join(parts[2:-2]).strip()
        amt = _num_es(parts[-2])
        if amt is None:
            res.warnings.append(f"{ev_date}: unreadable amount")
            continue
        balance += amt
        cu = concept.upper()
        if cu.startswith("PERIODO"):
            kind = "interest"
        elif _RE_FUND.search(concept) and not re.search(r"TRANSFER|ENVIADA|REVOLUT", cu):
            kind = "buy" if amt < 0 else "sell"
        else:
            kind = "deposit" if amt > 0 else "withdrawal"
        res.events.append(StatementEvent(ev_date, kind, None, concept, None, None, amt))
        res.date = max(res.date, ev_date) if res.date else ev_date
    res.cash = balance
    res.warnings.append("cash = sum of movements (the file has no opening balance)")
    return res


# ---------------------------------------------------------------- detection

def detect_and_read(filename: str, content: bytes) -> StatementResult:
    if content[:5] == b"%PDF-":
        try:
            import pdfplumber

            with pdfplumber.open(io.BytesIO(content)) as pdf:
                text = "\n".join((p.extract_text() or "") for p in pdf.pages)
        except Exception as exc:  # corrupt pdf
            raise ValueError("unrecognised format") from exc
        if "EXTRACTO DEL PATRIMONIO NETO" in text and "TRADE REPUBLIC" in text.upper():
            return _read_tr_pdf(content, text)
        raise ValueError("unrecognised format")
    try:
        text = _decode(content)
    except ValueError:
        raise ValueError("unrecognised format")
    header = text.lstrip().split("\n", 1)[0].lower()
    if "datetime" in header and "transaction_id" in header and "type" in header:
        return _read_tr_csv(text)
    if "fecha de la orden" in header and "isin" in header:
        return _read_mi_orders(text)
    if "fecha de operación" in header and "concepto" in header and "importe" in header:
        return _read_mi_movements(text)
    raise ValueError("unrecognised format")


# ---------------------------------------------------------------- calculations

def _compute(events):
    """Average cost. Returns (portfolio, realised_by_year)."""
    portfolio: dict[str, dict] = {}
    by_year: dict[int, Decimal] = {}
    for e in sorted(events, key=lambda x: x.date):  # stable sort
        if not e.isin:
            continue
        c = portfolio.setdefault(e.isin, {
            "name": e.name, "units": ZERO, "cost": ZERO,
            "realised": ZERO, "dividends": ZERO, "fees": ZERO,
        })
        if e.name and not c["name"]:
            c["name"] = e.name
        if e.kind == "buy" and e.units is not None:
            c["units"] += e.units
            c["cost"] += -e.amount + (e.fee or ZERO)
            c["fees"] += (e.fee or ZERO)
        elif e.kind == "sell" and e.units is not None:
            u = min(e.units, c["units"]) if c["units"] > 0 else ZERO
            avg = (c["cost"] / c["units"]) if c["units"] > 0 else ZERO
            sold_cost = avg * e.units if e.units <= c["units"] else c["cost"]
            proceeds = e.amount - (e.fee or ZERO)
            r = proceeds - sold_cost
            c["realised"] += r
            by_year[e.date.year] = by_year.get(e.date.year, ZERO) + r
            c["units"] -= u
            c["cost"] -= sold_cost
            c["fees"] += (e.fee or ZERO)
        elif e.kind == "dividend":
            c["dividends"] += e.amount
            c["fees"] += (e.fee or ZERO)
    for c in portfolio.values():
        if abs(c["units"]) < Decimal("1e-9"):
            c["units"] = ZERO
            c["cost"] = ZERO if abs(c["cost"]) < Decimal("1e-6") else c["cost"]
    return portfolio, by_year


def portfolio_from_events(events) -> dict[str, dict]:
    """isin -> {name, units, cost, realised, dividends, fees} (average cost)."""
    return _compute(events)[0]


def returns_summary(events) -> dict:
    """Totals and yearly breakdown. Signs = user impact (fees/taxes negative
    when paid, positive when refunded)."""
    _, realised_year = _compute(events)

    def empty():
        return {"dividends": ZERO, "interest": ZERO, "realised": ZERO, "fees": ZERO, "taxes": ZERO}

    total, years = empty(), {}
    for e in events:
        y = years.setdefault(e.date.year, empty())
        for d in (total, y):
            if e.kind == "dividend":
                d["dividends"] += e.amount
            elif e.kind == "interest":
                d["interest"] += e.amount
            elif e.kind == "tax":
                d["taxes"] += e.amount
            d["fees"] -= (e.fee or ZERO)
    for yr, r in realised_year.items():
        years.setdefault(yr, empty())["realised"] += r
        total["realised"] += r
    return {**total, "by_year": dict(sorted(years.items()))}
