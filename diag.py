"""One-off diagnostic: trace each redirect the bot's AliExpress code sees from this server."""
import os
import sys

import requests

import aliexpress

url = sys.argv[1]
for attempt in range(3):
    current = url
    for hop in range(8):
        try:
            r = requests.get(current, headers=aliexpress.UA, timeout=15, allow_redirects=False)
        except requests.RequestException as e:
            print(f"TRACE try{attempt} hop{hop} ERROR {e}")
            break
        loc = r.headers.get("Location", "")
        print(f"TRACE try{attempt} hop{hop} {r.status_code} -> {loc[:100] or '(none)'}")
        if not loc:
            break
        current = requests.compat.urljoin(current, loc)
# second step: ask the internal-id page directly
for iid in ("3256813371955181",):
    r = requests.get(f"https://www.aliexpress.com/item/{iid}.html", headers=aliexpress.UA, timeout=15, allow_redirects=False)
    print(f"TRACE internal {iid}: {r.status_code} -> {r.headers.get('Location', '')[:100]}")
cfg = {"app_key": os.environ.get("ALI_APP_KEY", ""), "app_secret": os.environ.get("ALI_APP_SECRET", ""),
       "tracking_id": os.environ.get("ALI_TRACKING_ID", ""), "currency": "ILS", "language": "HE", "ship_to": "IL"}
print("TRACE result:", aliexpress.extract_product_id(url))
