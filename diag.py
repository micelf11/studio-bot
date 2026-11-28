"""One-off diagnostic: does the bot's own AliExpress code find the product from this server?"""
import os
import sys

import aliexpress

cfg = {"app_key": os.environ.get("ALI_APP_KEY", ""), "app_secret": os.environ.get("ALI_APP_SECRET", ""),
       "tracking_id": os.environ.get("ALI_TRACKING_ID", ""), "currency": "ILS", "language": "HE", "ship_to": "IL"}
r = aliexpress.process_url(cfg, sys.argv[1])
print("RESULT product id:", r.get("product_id"), "| title:", (r.get("title") or "")[:50], "| hook:", r.get("auto", {}).get("hook"))
