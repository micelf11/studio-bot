"""One-off diagnostic: how can this server resolve an AliExpress short link to the real product?"""
import re
import sys

import requests

url = sys.argv[1]
DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
MOBILE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
IL_COOKIE = "aep_usuc_f=site=isr&c_tp=ILS&region=IL&b_locale=iw_IL; intl_locale=iw_IL; xman_us_f=x_locale=iw_IL&x_l=0&x_c_chg=1&acs_rt="
variants = {
    "plain": {"User-Agent": DESKTOP},
    "israel-cookie": {"User-Agent": DESKTOP, "Cookie": IL_COOKIE, "Accept-Language": "he-IL,he;q=0.9"},
    "mobile": {"User-Agent": MOBILE, "Accept-Language": "he-IL,he;q=0.9"},
    "mobile+cookie": {"User-Agent": MOBILE, "Cookie": IL_COOKIE, "Accept-Language": "he-IL,he;q=0.9"},
}
for name, headers in variants.items():
    current, ids, body = url, [], ""
    for hop in range(8):
        try:
            r = requests.get(current, headers=headers, timeout=15, allow_redirects=False)
        except requests.RequestException as e:
            print(name, "ERROR", e)
            break
        loc = r.headers.get("Location", "")
        ids += re.findall(r"/item/(\d+)\.html", loc)
        if not loc:
            body = r.text
            break
        current = requests.compat.urljoin(current, loc)
    in_body = sorted(set(re.findall(r"(1005\d{9,12})", body)))[:5]
    print(f"{name:14} redirect ids: {ids} | 1005-ids in final page: {in_body} | final: {current[:70]}")
