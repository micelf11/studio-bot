"""One-off diagnostic: can this server resolve an AliExpress short link and fetch product details?"""
import os
import sys

import requests

import aliexpress

url = sys.argv[1]
cfg = {"app_key": os.environ.get("ALI_APP_KEY", ""), "app_secret": os.environ.get("ALI_APP_SECRET", ""),
       "tracking_id": os.environ.get("ALI_TRACKING_ID", ""), "currency": "ILS", "language": "HE", "ship_to": "IL"}
current = url
for hop in range(8):
    try:
        r = requests.get(current, headers=aliexpress.UA, timeout=15, allow_redirects=False)
    except requests.RequestException as e:
        print("hop", hop, "ERROR", e)
        break
    loc = r.headers.get("Location", "")
    print("hop", hop, r.status_code, "->", loc[:110] or "(no redirect)", "| body:", len(r.text))
    if not loc:
        print("  page title:", (r.text.split("<title>")[1].split("</title>")[0] if "<title>" in r.text else "-")[:80])
        break
    current = requests.compat.urljoin(current, loc)
pid = aliexpress.extract_product_id(url)
print("extract_product_id:", pid)
if pid:
    try:
        d = aliexpress.product_details(cfg, pid)
        print("details:", {k: str(v)[:60] for k, v in d.items() if k in ("title", "price", "discount")} or "EMPTY")
    except Exception as e:
        print("details ERROR:", e)
