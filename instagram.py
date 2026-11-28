"""Publish Reels to an Instagram professional account linked to a Facebook Page (Graph API, Facebook Login).

Uses resumable upload, so the video goes straight from this computer - no public URL needed.
"""
import os
import time

import requests

GRAPH = "https://graph.facebook.com/{v}"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload/{v}/{cid}"


class InstagramError(Exception):
    pass


def _check(r: requests.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        raise InstagramError(f"HTTP {r.status_code}: {r.text[:300]}")
    if isinstance(data, dict) and "error" in data:
        e = data["error"]
        raise InstagramError(e.get("error_user_msg") or e.get("message") or str(e))
    if r.status_code >= 400:
        raise InstagramError(f"HTTP {r.status_code}: {r.text[:300]}")
    return data


def connect(app_id: str, app_secret: str, short_token: str, version: str, page_id: str = "") -> dict:
    """Exchange a short-lived user token for a long-lived one, then find the Page linked to Instagram.

    The Page token derived from a long-lived user token does not expire.
    """
    if not (app_id and app_secret and short_token):
        raise InstagramError("חסרים App ID, App Secret או טוקן")
    base = GRAPH.format(v=version)
    long_user = _check(requests.get(f"{base}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": app_id,
        "client_secret": app_secret, "fb_exchange_token": short_token}, timeout=20))["access_token"]
    fields = "name,access_token,instagram_business_account{id,username}"
    if page_id:
        # me/accounts can come back empty (e.g. new-style Pages); asking for the Page directly still works
        pages = [_check(requests.get(f"{base}/{page_id}", params={
            "fields": fields, "access_token": long_user}, timeout=20))]
    else:
        pages = _check(requests.get(f"{base}/me/accounts", params={
            "fields": fields, "access_token": long_user}, timeout=20)).get("data", [])
        if not pages:
            raise InstagramError("מטא לא החזירה אף דף. הזן את מזהה הדף (Page ID) בשדה המתאים ונסה שוב")
    for p in pages:
        if not p.get("access_token"):
            raise InstagramError("אין לך גישת ניהול מלאה לדף הזה, או שהדף לא אושר לאפליקציה")
        ig = p.get("instagram_business_account")
        if ig:
            return {"ig_user_id": ig["id"], "username": ig.get("username", ""),
                    "page_name": p.get("name", ""), "access_token": p["access_token"]}
    raise InstagramError("לא נמצא דף פייסבוק שמחובר לחשבון אינסטגרם עסקי. "
                         "ודא שסימנת את הדף ואת חשבון האינסטגרם כשאישרת את ההרשאות")


def publish_reel(ig_user_id: str, token: str, video_path: str, caption: str, version: str,
                 share_to_feed: bool = True, timeout_s: int = 600, poll_s: float = 5) -> dict:
    if not (ig_user_id and token):
        raise InstagramError("אינסטגרם לא מחובר. חבר אותו בלשונית ההגדרות")
    if len(caption) > 2200:
        raise InstagramError(f"הקאפשן ארוך מדי לאינסטגרם ({len(caption)} תווים, מקסימום 2200)")
    base = GRAPH.format(v=version)

    # 1. container
    cid = _check(requests.post(f"{base}/{ig_user_id}/media", data={
        "media_type": "REELS", "upload_type": "resumable", "caption": caption,
        "share_to_feed": "true" if share_to_feed else "false", "access_token": token}, timeout=30))["id"]

    # 2. upload the file
    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        up = _check(requests.post(RUPLOAD.format(v=version, cid=cid), data=f, timeout=600, headers={
            "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)}))
    if not up.get("success", True):
        raise InstagramError(f"העלאת הסרטון נכשלה: {up}")

    # 3. wait for Instagram to process it
    deadline = time.time() + timeout_s
    while True:
        st = _check(requests.get(f"{base}/{cid}", params={
            "fields": "status_code,status", "access_token": token}, timeout=20))
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise InstagramError(f"אינסטגרם דחה את הסרטון: {st.get('status', code)}")
        if time.time() > deadline:
            raise InstagramError("אינסטגרם עדיין מעבד את הסרטון. נסה שוב בעוד כמה דקות")
        time.sleep(poll_s)

    # 4. publish
    media_id = _check(requests.post(f"{base}/{ig_user_id}/media_publish", data={
        "creation_id": cid, "access_token": token}, timeout=60))["id"]
    try:
        link = _check(requests.get(f"{base}/{media_id}", params={
            "fields": "permalink", "access_token": token}, timeout=20)).get("permalink", "")
    except InstagramError:
        link = ""
    return {"media_id": media_id, "permalink": link}
