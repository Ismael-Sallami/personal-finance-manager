"""Read amounts typed by hand, with a comma or a dot as decimal separator."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from app.config import settings

_THOUSANDS = re.compile(r"[+-]?[1-9]\d{0,2}(?:(?:,\d{3})+|(?:\.\d{3})+)")


def read_amount(text, thousands: bool = True) -> Decimal | None:
    """'1,500.50' · '1.500,50' · '1500,5' · '1,500' and '1.500' (= fifteen hundred: money
    has no third decimal). None when it is not a number: the caller decides, but a made-up
    0 is never stored. `thousands=False` for units, where '1.500' is one and a half."""
    t = str(text if text is not None else "")
    for noise in (settings.currency_symbol, "€", "\xa0", " "):
        if noise:
            t = t.replace(noise, "")
    if "," in t and "." in t:  # the last separator is the decimal one
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    elif thousands and _THOUSANDS.fullmatch(t):
        t = t.replace(".", "").replace(",", "")
    else:
        t = t.replace(",", ".")
    try:
        value = Decimal(t)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None
