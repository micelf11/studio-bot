"""AliExpress Affiliate (Open Platform) client.

Needs app_key, app_secret and tracking_id from https://openservice.aliexpress.com
"""
import hashlib
import hmac
import re
import time

import requests

API_URL = "https://api-sg.aliexpress.com/sync"
# Present as an Israeli shopper: from servers abroad (e.g. GitHub's, in the US) AliExpress otherwise sends
# short links to a generic US page instead of the product.
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0 Safari/537.36",
      "Accept-Language": "he-IL,he;q=0.9",
      "Cookie": "aep_usuc_f=site=isr&c_tp=ILS&region=IL&b_locale=iw_IL; intl_locale=iw_IL; "
                "xman_us_f=x_locale=iw_IL&x_l=0&x_c_chg=1&acs_rt="}


class AliExpressError(Exception):
    pass


def _sign(params: dict, secret: str) -> str:
    base = "".join(f"{k}{params[k]}" for k in sorted(params))
    return hmac.new(secret.encode(), base.encode(), hashlib.sha256).hexdigest().upper()


def _call(cfg: dict, method: str, **biz) -> dict:
    app_key, app_secret = str(cfg.get("app_key", "")).strip(), str(cfg.get("app_secret", "")).strip()
    if not (app_key and app_secret):
        raise AliExpressError("חסרים App Key / App Secret בהגדרות")
    params = {
        "app_key": app_key,
        "method": method,
        "sign_method": "sha256",
        "timestamp": str(int(time.time() * 1000)),
        **{k: str(v) for k, v in biz.items() if v not in (None, "")},
    }
    params["sign"] = _sign(params, app_secret)
    r = requests.post(API_URL, data=params, timeout=20)
    data = r.json()
    if "error_response" in data:
        err = data["error_response"]
        raise AliExpressError(f"{err.get('code')}: {err.get('msg')}")
    key = method.replace(".", "_") + "_response"
    resp = data.get(key, {}).get("resp_result", {})
    if resp.get("resp_code") is not None and str(resp["resp_code"]) != "200":
        raise AliExpressError(f"{resp.get('resp_code')}: {resp.get('resp_msg')}")
    return resp.get("result", {})


INTERNAL_OFFSET = 2 ** 51  # AliExpress internal item ids (3256...) = product id (1005...) + 2^51


def normalize_id(pid: str | None) -> str | None:
    """Turn an internal item id (served to visitors outside some countries) into the product id."""
    if pid and pid.isdigit():
        n = int(pid)
        if n > INTERNAL_OFFSET and str(n - INTERNAL_OFFSET).startswith("1005"):
            return str(n - INTERNAL_OFFSET)
    return pid


def extract_product_id(url: str) -> str | None:
    return normalize_id(_extract_product_id(url))


def _extract_product_id(url: str) -> str | None:
    """Find the product id in a link; follows short links (s.click / a.aliexpress)."""
    m = re.search(r"/item/(\d+)\.html", url) or re.search(r"[?&]productIds?=(\d+)", url)
    if m:
        return m.group(1)
    # follow short links hop by hop, reading only the redirect headers (pages are often blocked for servers)
    current, last_id = url, None
    for _ in range(10):
        try:
            r = requests.get(current, headers=UA, timeout=15, allow_redirects=False)
        except requests.RequestException as e:
            print(f"[aliexpress] redirect lookup failed: {e}", flush=True)
            break
        loc = r.headers.get("Location", "")
        # the LAST product page address wins: earlier hops can carry an internal id of the same product
        m = re.search(r"/item/(\d+)\.html", loc)
        if m:
            last_id = m.group(1)
        if not loc or r.status_code not in (301, 302, 303, 307, 308):
            break
        current = requests.compat.urljoin(current, loc)
    if last_id:
        return last_id
    try:
        r = requests.get(url, headers=UA, timeout=15, allow_redirects=True)
        for candidate in [r.url, *[h.headers.get("Location", "") for h in r.history], r.text[:200000]]:
            m = re.search(r"/item/(\d+)\.html", candidate) or re.search(r"productIds?=(\d+)", candidate)
            if m:
                return m.group(1)
    except requests.RequestException:
        pass
    return None


def generate_link(cfg: dict, url: str) -> str:
    result = _call(
        cfg,
        "aliexpress.affiliate.link.generate",
        promotion_link_type=0,
        source_values=url,
        tracking_id=str(cfg.get("tracking_id", "")).strip(),
    )
    links = (result.get("promotion_links") or {}).get("promotion_link") or []
    if not links or not links[0].get("promotion_link"):
        raise AliExpressError("אלי אקספרס לא החזיר קישור (ייתכן שהמוצר לא משתתף בתוכנית השותפים)")
    return links[0]["promotion_link"]


def product_details(cfg: dict, product_id: str) -> dict:
    result = _call(
        cfg,
        "aliexpress.affiliate.productdetail.get",
        product_ids=product_id,
        target_currency=cfg.get("currency", "ILS"),
        target_language=cfg.get("language", "HE"),
        country=cfg.get("ship_to", "IL"),
        tracking_id=cfg.get("tracking_id", ""),
    )
    products = (result.get("products") or {}).get("product") or []
    if not products:
        return {}
    p = products[0]
    price = p.get("target_sale_price") or p.get("sale_price") or ""
    currency = p.get("target_sale_price_currency") or p.get("sale_price_currency") or ""
    symbol = {"ILS": "₪", "USD": "$", "EUR": "€"}.get(currency, currency)
    return {
        "title": p.get("product_title", ""),
        "price": f"{price}{symbol}" if price else "",
        "price_value": price,
        "original_price_value": p.get("target_original_price") or p.get("original_price") or "",
        "discount": p.get("discount", ""),
        "orders": p.get("lastest_volume", 0),
        "rating": p.get("evaluate_rate", ""),
        "category": p.get("second_level_category_name", ""),
        "image": p.get("product_main_image_url", ""),
        "promotion_link": p.get("promotion_link", ""),
    }


def process_url(cfg: dict, url: str) -> dict:
    """Return {'link', 'title', 'price', ...} for a product url."""
    pid = extract_product_id(url)
    canonical = f"https://www.aliexpress.com/item/{pid}.html" if pid else url
    info = {}
    if pid:
        # the API sometimes answers empty or fails for a moment: retry, then try without ship-to/language
        variants = [cfg, cfg, {**cfg, "ship_to": ""}, {**cfg, "ship_to": "", "language": "EN"}]
        for attempt, c in enumerate(variants):
            try:
                info = product_details(c, pid)
            except (AliExpressError, requests.RequestException, ValueError) as e:
                print(f"[aliexpress] product details failed for {pid} (try {attempt + 1}): {e}", flush=True)
                info = {}
            if info.get("title"):
                break
            print(f"[aliexpress] no details for product {pid} (try {attempt + 1})", flush=True)
            time.sleep(1.5)
    else:
        print(f"[aliexpress] could not find the product id in {url[:60]}", flush=True)
    link = generate_link(cfg, canonical)
    import autotext  # local import: keeps this module usable on its own
    return {"link": link, "product_id": pid, **{k: v for k, v in info.items() if k != "promotion_link"},
            "auto": autotext.build(info) if info else {}}
