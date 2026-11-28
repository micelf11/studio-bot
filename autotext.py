"""Build the caption fields (name, hook, benefits, description) from AliExpress product data.

No AI service: AliExpress titles are lists of features separated by commas/periods,
so the first part becomes the product name and the rest become the benefit lines.
Price, discount, orders and rating come straight from the API.
"""
import re

MAX_NAME_WORDS = 8
MAX_FEATURES = 4


def _num(v) -> float:
    try:
        return float(str(v).replace("%", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def fmt_price(v) -> str:
    n = _num(v)
    if not n:
        return ""
    return f"{n:.0f} ₪" if n >= 100 else f"{n:.2f} ₪".replace(".00 ", " ")


def split_title(title: str) -> list[str]:
    parts = re.split(r"[,،;|\.]+|\s[-–]\s", title or "")
    out = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip(" -–:")
        p = re.sub(r"^(ו|וגם|עם)\s", "", p) if len(p.split()) > 2 else p
        if len(p) >= 4 and p not in out:
            out.append(p)
    return out


def short_name(segment: str) -> str:
    words = segment.split()
    return " ".join(words[:MAX_NAME_WORDS])


def build(info: dict) -> dict:
    """info: fields from aliexpress.product_details. Returns {name, hook, benefits, description, price} - never a price."""
    parts = split_title(info.get("title", ""))
    if not parts:
        return {}
    name = short_name(parts[0])
    features = [p for p in parts[1:] if 2 <= len(p.split()) <= 14][:MAX_FEATURES]
    # a long first segment: its tail is a feature too ("... עם תא לטלפון")
    if len(parts[0].split()) > MAX_NAME_WORDS and len(features) < MAX_FEATURES:
        tail = " ".join(parts[0].split()[MAX_NAME_WORDS:])
        if len(tail.split()) >= 2:
            features.insert(0, tail)

    # No prices or discounts: they differ per buyer (country, coupons, account) and change often.
    orders = int(_num(info.get("orders")))
    rating = _num(info.get("rating"))

    if orders >= 500:
        hook = f"🔥 {name} – כבר {orders:,} הזמנות!"
    else:
        variants = ("🔥 {n}", "😍 {n} – חייבים לראות!", "🔥 מצאנו את זה: {n}", "✨ {n} – שווה הצצה!")
        hook = variants[sum(map(ord, name)) % len(variants)].format(n=name)

    if rating >= 90:
        features.insert(0, f"{rating:.0f}% שביעות רצון מהקונים")
    if orders >= 1000 and "הזמנות" not in hook:
        features.insert(0, f"כבר {orders:,} הזמנות")
    features = features[:MAX_FEATURES]

    # description stays empty (its line is dropped) unless you type one
    return {"name": name, "hook": hook, "benefits": "\n".join(features), "description": "", "price": ""}
