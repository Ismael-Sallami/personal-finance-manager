"""Sign in to the website with a code given by the bot, and a notice of every sign-in.

The code (8 digits) is only given in the owner's private chat, lasts 5 minutes, works once and
is cancelled after 5 wrong attempts or when another one is requested. Only its hash is kept, in
memory: if the app restarts, ask for another (it needs a single worker process, the default).
"It was not me" closes every session and turns the password off.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CategoryRule

log = logging.getLogger("web_access")

LIFETIME = 300
MAX_FAILS = 5
PREFIX = "web:"  # state kept in category_rules, like iban:, adjust:...
VERSION, NO_PASSWORD = PREFIX + "version", PREFIX + "no-password"


@dataclass
class _Code:
    hash: bytes
    expires: float
    chat_id: int
    message_id: int
    fails: int = 0


_current: dict[str, _Code] = {}  # "x" -> the only live code
_lock = threading.Lock()


def _hash(code: str) -> bytes:
    return hmac.new(settings.secret_key.encode(), b"web:" + code.encode(), hashlib.sha256).digest()


def create(chat_id: int, message_id: int) -> str:
    code = f"{secrets.randbelow(10 ** 8):08d}"
    with _lock:
        _current["x"] = _Code(_hash(code), time.time() + LIFETIME, chat_id, message_id)
    return code


def use(text: str) -> tuple[str, _Code | None]:
    """("ok" | "wrong" | "cancelled", code). Getting it right or running out of attempts spends it."""
    code = "".join(c for c in text if c not in " -")
    with _lock:
        c = _current.get("x")
        if c is None or time.time() > c.expires:
            _current.clear()
            return "wrong", None
        if hmac.compare_digest(_hash(code), c.hash):
            _current.clear()
            return "ok", c
        c.fails += 1
        if c.fails >= MAX_FAILS:
            _current.clear()
            return "cancelled", c
    return "wrong", None


# --- Sessions and password ---
def _rule(db: Session, key: str) -> CategoryRule | None:
    return db.scalar(select(CategoryRule).where(CategoryRule.pattern == key))


def version(db: Session) -> str:
    """Part of every session: changing it closes them all."""
    r = _rule(db, VERSION)
    return r.category if r else ""


def password_allowed(db: Session) -> bool:
    # Without the bot there would be no other way in: there the password always works.
    return not settings.telegram_enabled or _rule(db, NO_PASSWORD) is None


def close_all(db: Session) -> None:
    with _lock:
        _current.clear()
    new, r = secrets.token_hex(16), _rule(db, VERSION)
    if r:
        r.category = new
    else:
        db.add(CategoryRule(pattern=VERSION, category=new))
    if _rule(db, NO_PASSWORD) is None:
        db.add(CategoryRule(pattern=NO_PASSWORD, category="yes"))
    db.commit()


def allow_password(db: Session) -> None:
    r = _rule(db, NO_PASSWORD)
    if r:
        db.delete(r)
        db.commit()


# --- Bot (callbacks wl:code | wl:close | wl:password) ---
ADVICE = ("🔐 <b>Protect your Telegram</b>: whoever opens it can get into your website. Turn on "
          "two-step verification (Settings → Privacy and Security) and the passcode lock.")


def _button(text: str, data: str) -> list:
    return [{"text": text, "callback_data": data}]


def answer(data: str, chat_id: int, message_id: int) -> tuple[str, dict | None]:
    from app.services import bot
    if int(chat_id) < 0:  # in a group other people would see it
        return "🔒 This only works in your private chat with the bot.", None
    db = bot.SessionLocal()
    try:
        if data == "wl:close":
            close_all(db)
            return ("🔒 <b>Done.</b> Every website session is closed and the password no longer "
                    "works: the only way in is a code from this bot.\n\n"
                    "Also check Telegram: Settings → Devices, and close whatever you do not "
                    "recognise.\n\n" + ADVICE,
                    {"inline_keyboard": [_button("🔑 Sign-in code", "wl:code"),
                                         _button("Allow the password again", "wl:password")]})
        if data == "wl:password":
            allow_password(db)
            return "✅ The password works again on the website.", None
    finally:
        db.close()
    code = create(chat_id, message_id)
    return (f"🔑 Your code to sign in to the website:\n\n<code>{code[:4]} {code[4:]}</code>\n\n"
            "It lasts 5 minutes and works once. Type it only on your own website.\n"
            "⚠ <b>Do not give it to anyone.</b> Nobody will ask you for it, not even this bot.\n\n" + ADVICE,
            {"inline_keyboard": [_button("🔄 Another code", "wl:code")]})


def _device(agent: str) -> str:
    """Fixed names only: the text comes from the browser and cannot be trusted."""
    for key, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                      ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux")):
        if key in agent:
            return name
    return "unknown device"


async def notify_sign_in(agent: str, used: _Code | None = None) -> None:
    from app.services import bot
    if not settings.telegram_enabled:
        return
    if used:
        try:
            await bot.edit_message_text(used.chat_id, used.message_id, "✅ Code used.")
        except Exception as exc:
            log.warning("used code: %s", type(exc).__name__)
    now = datetime.now(ZoneInfo(settings.timezone))
    how = "a code from the bot" if used else "the password"
    await _to_everyone(f"🔔 <b>Someone signed in to your website</b>\n{now:%d/%m at %H:%M} · {_device(agent)} · "
                   f"with {how}\n\nIf it was you, do nothing.",
                   {"inline_keyboard": [_button("🚫 It was not me: close everything", "wl:close")]})


async def notify_cancelled() -> None:
    if settings.telegram_enabled:
        await _to_everyone("⚠ I cancelled the website code: it was typed wrong 5 times. If it was not "
                       "you, someone is trying; they did not get in. Ask for another with /web.", None)


async def _to_everyone(text: str, kb: dict | None) -> None:
    from app.services import bot
    for chat_id in settings.allowed_chat_ids:
        if not chat_id.startswith("-"):  # access notices, private chats only
            await bot.send_message(chat_id, text, reply_markup=kb)
