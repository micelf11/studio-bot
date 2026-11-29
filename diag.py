"""One-off: AI copy for a product, written on GitHub Models."""
import json, os, sys
import aliexpress, ai_writer
cfg = {"app_key": os.environ["ALI_APP_KEY"], "app_secret": os.environ["ALI_APP_SECRET"],
       "tracking_id": os.environ["ALI_TRACKING_ID"], "currency": "ILS", "language": "HE", "ship_to": "IL"}
info = aliexpress.process_url(cfg, sys.argv[1])
en = aliexpress.product_details({**cfg, "language": "EN"}, info["product_id"]).get("title", "")
print("RESULT title_he:", info.get("title", "")[:70]); print("RESULT title_en:", en[:70])
for i in range(3):
    out = ai_writer.write({"title": info.get("title"), "title_en": en, "category": info.get("category")})
    print("RESULT", i, json.dumps(out, ensure_ascii=False))
