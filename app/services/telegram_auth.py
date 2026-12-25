"""Validation of the `initData` of a Telegram Mini App.

https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

MAX_AGE = 3600        # seconds since the screen was opened
MAX_LENGTH = 8192


def valid_user(init_data: str, token: str, allowed: set[str],
               now: float | None = None) -> str | None:
    """User id when the signature is Telegram's, it is recent and the user is allowed."""
    if not init_data or len(init_data) > MAX_LENGTH or not token or not allowed:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        data = dict(pairs)
        if len(data) != len(pairs):
            return None  # repeated keys
        signature = data.pop("hash")
        text = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        expected = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), signature.encode()):
            return None
        age = (time.time() if now is None else now) - int(data["auth_date"])
        if not -60 <= age <= MAX_AGE:
            return None
        uid = str(json.loads(data["user"])["id"])
    except (KeyError, ValueError, TypeError):
        return None
    return uid if uid in allowed else None
