"""Keep secrets out of the logs.

Telegram's URL carries the bot token, and httpx puts it in the text of its errors; the cron
sends TASKS_TOKEN in the URL, which uvicorn logs. Both are masked when each log record is
created, tracebacks included.
"""
from __future__ import annotations

import logging
import re
import traceback

from app.config import settings

_BOT = re.compile(r"bot\d+:[\w-]{20,}")


def redact(text: str) -> str:
    for secret in (settings.telegram_bot_token, settings.tasks_token):
        if secret:
            text = text.replace(secret, "***")
    return _BOT.sub("bot***", text)


def _clean(value):
    if isinstance(value, (int, float)) or value is None:
        return value
    text = str(value)
    clean = redact(text)
    return clean if clean != text else value


def install() -> None:
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_redacts_secrets", False):
        return

    def factory(*args, **kwargs):
        r = previous(*args, **kwargs)
        r.msg = _clean(r.msg)
        if isinstance(r.args, dict):
            r.args = {k: _clean(v) for k, v in r.args.items()}
        elif r.args:
            r.args = tuple(_clean(a) for a in r.args)
        if r.exc_info and r.exc_info[0]:
            trace = "".join(traceback.format_exception(*r.exc_info)).rstrip("\n")
            r.exc_text = redact(trace)  # the Formatter uses this text when it is set
        return r

    factory._redacts_secrets = True
    logging.setLogRecordFactory(factory)
