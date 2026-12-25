"""Shared Jinja2 instance with the template filters used across the app."""
from datetime import date
from decimal import Decimal

from fastapi.templating import Jinja2Templates

from app.config import APP_ROOT, settings
from app.format import money, pct

templates = Jinja2Templates(directory=str(APP_ROOT / "app" / "templates"))

MONTHS = [
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def month_name(m: int) -> str:
    return MONTHS[m] if 1 <= int(m) <= 12 else str(m)


def period(year: int | None, month: int | None) -> tuple[int, int]:
    """Year and month asked for in the URL, or today's when missing or impossible."""
    today = date.today()
    return (year if year and 2000 <= year <= 2100 else today.year,
            month if month and 1 <= month <= 12 else today.month)


def signed(value, suffix: str | None = None) -> str:
    """+1,234.56 € / −1,234.56 €: always with its sign, for gains and changes."""
    if value is None:
        return "—"
    d = Decimal(str(value)).quantize(Decimal("0.01"))
    suffix = f" {settings.currency_symbol}" if suffix is None else suffix
    return f"{'+' if d > 0 else '−' if d < 0 else ''}{abs(d):,.2f}{suffix}"


def units(value) -> str:
    """Units without padding zeros: 11.046161."""
    return f"{Decimal(str(value or 0)):.6f}".rstrip("0").rstrip(".")


templates.env.filters["money"] = money
templates.env.filters["signed"] = signed
templates.env.filters["units"] = units
templates.env.filters["month"] = month_name
templates.env.filters["pct"] = pct
templates.env.globals["MONTHS"] = MONTHS
templates.env.globals["CURRENCY"] = settings.currency_symbol


# --- TemplateResponse signature shim ---
# Starlette >=1.0 wants TemplateResponse(request, name, context). The views here
# use the older TemplateResponse(name, {"request": request, ...}). This accepts
# both so the call sites stay readable.
_orig_template_response = templates.TemplateResponse


def _template_response_compat(*args, **kwargs):
    if args and isinstance(args[0], str):
        name = args[0]
        context = args[1] if len(args) > 1 else kwargs.pop("context", {}) or {}
        request = context.get("request")
        return _orig_template_response(request, name, context, *args[2:], **kwargs)
    return _orig_template_response(*args, **kwargs)


templates.TemplateResponse = _template_response_compat
