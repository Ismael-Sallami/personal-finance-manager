"""Bot: /money, /update, /settings and /web (month card in bot_month.py)."""
from __future__ import annotations

import html
from datetime import date
from decimal import Decimal

from app.config import settings
from app.format import money

_WAITING_BALANCE: dict[str, str] = {}  # "x" -> key the user is about to type


def _db():
    from app.services import bot
    return bot.SessionLocal()


def _https_base() -> str | None:
    base = settings.public_base_url.strip().rstrip("/")
    return base if base.startswith("https://") else None


def screen_url() -> str | None:
    """URL of the Mini App. Telegram only accepts https."""
    return f"{_https_base()}/app" if _https_base() else None


def web_txt() -> tuple[str, dict | None]:
    """The website and how to turn it into a phone icon."""
    base = _https_base()
    if not base:
        return "🌐 The website has no public address configured (PUBLIC_BASE_URL).", None
    text = (
        "🌐 <b>Your website</b>\n"
        "Charts of the year, net worth over time, entries, Excel and PDF.\n\n"
        f"<code>{html.escape(base)}</code>\n<i>Tap the address to copy it.</i>\n\n"
        "<b>Use it as an app</b>\n"
        "1. iPhone: open <b>Safari</b> and paste the address (Telegram's browser cannot add it). "
        "Android: open Chrome.\n"
        "2. Share → “Add to Home Screen”.\n"
        "3. Open it from the icon and sign in with the code from the button below.\n\n"
        "It remembers you for 30 days since your last visit.")
    return text, {"inline_keyboard": [
        [{"text": "🔑 Sign-in code", "callback_data": "wl:code"}],
        [{"text": "🌐 Open the website", "url": base + "/"}]]}


def money_kb() -> dict:
    rows = []
    if screen_url():
        rows.append([{"text": "📱 Open full screen", "web_app": {"url": screen_url()}}])
    rows.append([{"text": "🔄 Update balances", "callback_data": "di:update"},
                 {"text": "📈 Investment detail", "callback_data": "m:portfolio"}])
    rows.append([{"text": "🌐 Website with charts, and phone icon", "callback_data": "m:web"}])
    return {"inline_keyboard": rows}


def money_txt() -> str:
    from app.services.balances import overview
    from app.services.bank_sync import norm
    db = _db()
    try:
        o = overview(db)
    finally:
        db.close()
    if not o["groups"]:
        return ("💰 No accounts yet. Add one with <code>/balance Savings 1500</code>"
                + (" or connect a bank with /connect." if settings.bank_sync_enabled else "."))
    lines = [f"💰 <b>My money: {money(o['total'])}</b>"]
    for g in o["groups"]:
        lines.append(f"\n{g['title']}: <b>{money(g['total'])}</b>")
        for r in g["rows"]:
            # With a single account the title already has the amount: do not repeat it.
            several = len(g["rows"]) > 1
            if several or norm(r["name"]) not in norm(g["title"]):
                lines.append(f"   {html.escape(r['name'])}"
                             + (f": {money(r['value'])}" if several else ""))
            for extra in (r["detail"], r["note"]):
                if extra:
                    lines.append(f"   <i>{extra}</i>")
    return "\n".join(lines)


def settings_kb() -> dict:
    from app.services.bot import _kb
    rows = [[("🎯 Budgets", "m:budget"), ("🔁 Subscriptions", "m:subs")],
            [("✏️ Fix a category", "m:move"), ("🗂 Categories", "m:categories")]]
    if settings.bank_sync_enabled:
        rows += [[("🔗 Connected banks", "m:connections"), ("➕ Connect bank", "m:connect")],
                 [("🔄 Fetch movements", "m:sync"), ("🧮 Contribution split", "m:split")]]
    else:
        rows.append([("🧮 Contribution split", "m:split")])
    rows += [[("📋 Detailed PDF", "m:detailed"), ("🌐 Website on the phone", "m:web")],
             [("❓ Help", "m:help")]]
    return _kb(rows)


# --- /update: one card per balance ---
def card(after: str | None = None, previous: str = "") -> tuple[str, dict | None]:
    """Card of the first balance, or of the one after `after`. The button carries the date
    and the amount shown: "Yes" confirms exactly what you read."""
    from app.services.balances import breakdown, to_confirm
    from app.services.bot import _kb
    db = _db()
    try:
        items = to_confirm(db)
    finally:
        db.close()
    head = previous + "\n\n" if previous else ""
    if not items:
        return head + "👌 No balances to confirm: everything is read from the bank.", None
    i = 0
    if after:
        i = next((n + 1 for n, b in enumerate(items) if b.key == after), len(items))
    if i >= len(items):
        return head + "👌 Balances up to date. See them in /money.", None
    b = items[i]
    is_inv = b.group == "investments"
    note = "\n<i>The total its app shows, cash included.</i>" if is_inv else ""
    text = (f"{head}<b>{i + 1}/{len(items)}</b> · {'Total in' if is_inv else 'Balance of'} "
            f"<b>{html.escape(b.name)}</b>\n"
            f"My figure is <b>{money(b.value)}</b>. Is it right?{note}")
    if breakdown(b):
        text += f"\n<i>Now: {breakdown(b)} (the cash is read from the bank).</i>"
    stamp = f"{date.today():%y%m%d}:{int((b.value * 100).to_integral_value())}"
    return text, _kb([[("✅ Yes", f"ac:y:{b.key}:{stamp}"), ("✏️ Type another", f"ac:n:{b.key}")],
                      [("⏭ Leave it", f"ac:l:{b.key}")]])


def answer(data: str) -> tuple[str, dict | None]:
    _WAITING_BALANCE.clear()
    parts = data.split(":")
    action, key = parts[1], parts[2]
    if action == "l":
        return card(key)
    if action == "n":
        _WAITING_BALANCE["x"] = key
        return "✏️ Type the amount its app shows, e.g. <code>1500.50</code>", None
    if len(parts) != 5 or parts[3] != f"{date.today():%y%m%d}":
        return card(previous="⚠ That question was from another day.")
    return _save(key, Decimal(parts[4]) / 100)


def waiting_for_balance() -> bool:
    return "x" in _WAITING_BALANCE


def typed_balance(text: str) -> tuple[str, dict | None]:
    from app.services.amounts import read_amount
    amount = read_amount(text)
    if amount is None:
        return "⚠ I do not get it. Type only the amount, e.g. <code>1500.50</code>", None
    return _save(_WAITING_BALANCE.pop("x"), amount)


def _save(key: str, amount: Decimal) -> tuple[str, dict | None]:
    from app.services.balances import confirm
    db = _db()
    try:
        b = confirm(db, key, amount)
    except ValueError as exc:
        db.rollback()
        return f"⚠ {exc} Try /update.", None
    finally:
        db.close()
    return card(key, previous=f"✅ {html.escape(b.name)}: {money(b.value)}")
