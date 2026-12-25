"""Data of the investments page: the same figures as /portfolio and the home page."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NetWorthSnapshot
from app.services import portfolio
from app.services.aggregation import charted_only, latest_investments

ZERO = Decimal("0")


def _pct(part: Decimal, base: Decimal) -> float | None:
    return float(part / base * 100) if base else None


def _position(p, base: Decimal, approx: set) -> dict:
    value, cost = Decimal(p.current_value or 0), Decimal(p.invested or 0)
    quantity = Decimal(p.quantity or 0)
    today = None
    if quantity and p.current_price and p.previous_price:
        today = quantity * (p.current_price - p.previous_price)
    return {
        "id": p.id, "name": p.asset or p.isin or "Unnamed", "isin": p.isin,
        "symbol": p.yahoo_symbol, "value": value, "cost": cost, "quantity": quantity,
        "gain": value - cost, "pct": _pct(value - cost, cost), "today": today,
        "weight": _pct(value, base) or 0.0,
        "price": p.current_price, "average_price": cost / quantity if quantity else None,
        "updated": p.price_updated_at, "approx": bool(p.isin and p.isin in approx),
        "monthly": p.monthly_contribution or ZERO,
    }


def view(db: Session) -> dict:
    from app.services.balances import balances
    parts = portfolio.investment_values(db)
    totals = {b.name: b.value for b in balances(db) if b.group == "investments"}
    base = sum((Decimal(i.current_value or 0) for p in parts for i in p["positions"]), ZERO)
    approx = portfolio.isins_with_sells(db)
    platforms = []
    for p in parts:
        total = totals.get(p["platform"], p["value"])
        market = p["mode"] == "market"
        gain = p["value"] - p["invested"]
        platforms.append({
            "name": p["platform"], "total": total, "value": p["value"],
            "cash": total - p["value"], "cost": p["invested"],
            "gain": gain if market else None,
            "pct": _pct(gain, p["invested"]) if market else None,
            "today": p["today"] if market else None, "confirmed": p.get("confirmed"),
            "adjustment": p["value"] - Decimal(p["base"]).quantize(Decimal("0.01")) if market else ZERO,
            "positions": sorted((_position(i, base, approx) for i in p["positions"]),
                                key=lambda x: x["value"], reverse=True)})
    platforms.sort(key=lambda p: p["total"], reverse=True)
    priced = [p for p in platforms if p["gain"] is not None]
    cost = sum((p["cost"] for p in priced), ZERO)
    gain = sum((p["gain"] for p in priced), ZERO)
    today = sum((p["today"] for p in priced), ZERO)
    value = sum((p["value"] for p in platforms), ZERO)
    counted = {i.id for p in parts for i in p["positions"]}
    snaps = db.execute(charted_only(select(NetWorthSnapshot.date, NetWorthSnapshot.investments))
                       .order_by(NetWorthSnapshot.date)).all()
    return {
        "total": sum((p["total"] for p in platforms), ZERO), "value": value,
        "cost": cost, "gain": gain, "pct": _pct(gain, cost),
        "today": today, "today_pct": _pct(today, value - today),
        "platforms": platforms,
        "updated": max((x["updated"].replace(tzinfo=None) for p in platforms for x in p["positions"]
                        if x["updated"]), default=None),
        "has_approx": any(x["approx"] for p in platforms for x in p["positions"]),
        "superseded": [i for i in latest_investments(db) if i.id not in counted],
        "returns": portfolio.returns(db),
        # The same ones /pending asks about: what the confirmed total covers is left out.
        "unclassified": len(portfolio.pending_contributions(db)) + len(portfolio.pending_tr_moves(db)),
        "history": [[d.isoformat(), float(v or 0)] for d, v in snaps],
    }
