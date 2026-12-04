"""Publishing targets + caption templates."""
import html
import os
import re

import requests

PLACEHOLDER = re.compile(r"\{(\w+)\}")
BOLD = re.compile(r"\*([^*\n]+)\*")


def to_telegram_html(text: str) -> str:
    """WhatsApp-style *bold* -> Telegram HTML <b>bold</b>; everything else escaped."""
    return BOLD.sub(r"<b>\1</b>", html.escape(text, quote=False))


def visible_length(text: str) -> int:
    return len(BOLD.sub(r"\1", text))


def fill_template(template: str, values: dict) -> str:
    """Fill {placeholders}. A line whose placeholders are all empty is dropped."""
    out = []
    for line in template.splitlines():
        keys = PLACEHOLDER.findall(line)
        if keys and all(not str(values.get(k, "")).strip() for k in keys):
            continue
        out.append(PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")), line))
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def build_values(form: dict, bullet: str) -> dict:
    benefits = [b.strip(" -•\t") for b in form.get("benefits", "").splitlines() if b.strip()]
    custom = {k: str(v).strip() for k, v in form.items() if isinstance(v, (str, int, float))}
    return {
        **custom,  # any extra {placeholder} the user defined in a template
        "name": form.get("name", "").strip(),
        "hook": form.get("hook", "").strip(),
        # the hook without its leading emoji (for titles that end with their own icon, e.g. Linktree)
        "hook_plain": re.sub(r"^[^\w\"'(]+", "", form.get("hook", "").strip()).strip(),
        "description": form.get("description", "").strip(),
        "benefits": "\n".join(f"{bullet} {b}" for b in benefits),
        "price": form.get("price", "").strip(),
        "link": form.get("link", "").strip(),
        "keyword": form.get("keyword", "").strip(),
        # Instagram: two lines about the product + product hashtags (from the AI; simple fallbacks otherwise)
        "ig_text": form.get("ig_text", "").strip() or form.get("description", "").strip(),
        "hashtags": form.get("hashtags", "").strip() or (
            f"#{form['keyword'].strip()}" if form.get("keyword", "").strip() not in ("", "אני") else "#דילים"),
    }


class TelegramError(Exception):
    pass


def telegram_find_channels(token: str) -> list[dict]:
    """Channels where the bot recently saw a post (the user posts anything in the channel first)."""
    if not token:
        raise TelegramError("חסר טוקן בוט")
    base = f"https://api.telegram.org/bot{token}"
    me = requests.get(f"{base}/getMe", timeout=20).json()
    if not me.get("ok"):
        raise TelegramError("הטוקן לא תקין. העתק אותו שוב מ-BotFather, בלי רווחים")
    bot = "@" + me["result"].get("username", "")
    requests.post(f"{base}/deleteWebhook", timeout=20)  # getUpdates is blocked while a webhook is set
    r = requests.get(f"{base}/getUpdates", params={
        "allowed_updates": '["message","channel_post","my_chat_member","edited_channel_post"]'},
        timeout=20).json()
    if not r.get("ok"):
        raise TelegramError(r.get("description", "שגיאה בקריאת עדכונים"))
    found = {}
    for u in r.get("result", []):
        for key in ("channel_post", "edited_channel_post", "my_chat_member", "message"):
            chat = (u.get(key) or {}).get("chat", {})
            if chat.get("type") in ("channel", "group", "supergroup"):
                found[chat["id"]] = {"id": str(chat["id"]), "title": chat.get("title", ""),
                                     "username": chat.get("username", ""),
                                     "kind": "ערוץ" if chat["type"] == "channel" else "קבוצה"}
    if not found:
        raise TelegramError(
            f"הבוט {bot} עוד לא ראה אף ערוץ. ודא שהוספת בדיוק את {bot} כמנהל בערוץ, "
            "ואז כתוב בערוץ הודעה חדשה (אחרי שהבוט נוסף) ולחץ שוב")
    return list(found.values())


def telegram_message(token: str, chat_id: str, text: str) -> None:
    if not token or not chat_id:
        raise TelegramError("חסרים טוקן בוט / מזהה צ'אט")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat_id, "text": text}, timeout=30).json()
    if not r.get("ok"):
        raise TelegramError(r.get("description", "שגיאה בשליחת הודעה"))


def telegram_find_private_chats(token: str) -> list[dict]:
    """People who recently wrote to the bot privately (the owner sends /start first)."""
    if not token:
        raise TelegramError("חסר טוקן בוט")
    base = f"https://api.telegram.org/bot{token}"
    requests.post(f"{base}/deleteWebhook", timeout=20)
    r = requests.get(f"{base}/getUpdates", params={"allowed_updates": '["message"]'}, timeout=20).json()
    if not r.get("ok"):
        raise TelegramError(r.get("description", "טוקן לא תקין"))
    found = {}
    for u in r.get("result", []):
        chat = (u.get("message") or {}).get("chat", {})
        if chat.get("type") == "private":
            name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            found[chat["id"]] = {"id": str(chat["id"]), "name": name, "username": chat.get("username", "")}
    if not found:
        raise TelegramError("לא נמצאה הודעה פרטית לבוט. פתח את הבוט בטלגרם, שלח לו /start ונסה שוב")
    return list(found.values())


def telegram_test(token: str, chat_id: str) -> str:
    if not token or not chat_id:
        raise TelegramError("חסרים טוקן בוט / מזהה ערוץ")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat_id, "text": "✅ סטודיו הפוסטים מחובר לערוץ"}, timeout=20).json()
    if not r.get("ok"):
        desc = r.get("description", "")
        if "not found" in desc:
            desc = "הערוץ לא נמצא. בדוק את המזהה, וודא שהבוט נוסף כמנהל בערוץ"
        elif "not enough rights" in desc or "administrator" in desc:
            desc = "לבוט אין הרשאה לפרסם. הוסף אותו כמנהל עם הרשאת פרסום הודעות"
        raise TelegramError(desc)
    return r["result"]["chat"].get("title", "")


def telegram_send_video_id(token: str, chat_id: str, file_id: str, caption: str) -> str:
    """Re-send a video Telegram already stores (by file_id) - no upload needed."""
    base = f"https://api.telegram.org/bot{token}"
    short = visible_length(caption) <= 1024
    r = requests.post(f"{base}/sendVideo", data={
        "chat_id": chat_id, "video": file_id, "caption": to_telegram_html(caption) if short else "",
        "parse_mode": "HTML", "supports_streaming": "true"}, timeout=60).json()
    if not r.get("ok"):
        raise TelegramError(r.get("description", "שגיאה לא ידועה"))
    if not short:
        r2 = requests.post(f"{base}/sendMessage", data={
            "chat_id": chat_id, "text": to_telegram_html(caption), "parse_mode": "HTML",
            "reply_to_message_id": r["result"]["message_id"]}, timeout=30).json()
        if not r2.get("ok"):
            raise TelegramError(r2.get("description", "שגיאה בשליחת הטקסט"))
    chat = r["result"]["chat"]
    return f"https://t.me/{chat['username']}/{r['result']['message_id']}" if chat.get("username") else ""


def telegram_download(token: str, file_id: str, dest: str) -> None:
    info = requests.post(f"https://api.telegram.org/bot{token}/getFile", data={"file_id": file_id}, timeout=30).json()
    if not info.get("ok"):
        raise TelegramError(info.get("description", "getFile failed"))
    url = f"https://api.telegram.org/file/bot{token}/{info['result']['file_path']}"
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)


def telegram_send_video(token: str, chat_id: str, video_path: str, caption: str) -> str:
    if not token or not chat_id:
        raise TelegramError("חסרים טוקן בוט / מזהה ערוץ בהגדרות")
    base = f"https://api.telegram.org/bot{token}"
    if os.path.getsize(video_path) > 49 * 1024 * 1024:
        raise TelegramError("הסרטון גדול מ-50MB (מגבלת בוט טלגרם)")
    short = visible_length(caption) <= 1024
    caption = to_telegram_html(caption)
    with open(video_path, "rb") as f:
        r = requests.post(
            f"{base}/sendVideo",
            data={"chat_id": chat_id, "caption": caption if short else "", "supports_streaming": "true",
                  "parse_mode": "HTML"},
            files={"video": (os.path.basename(video_path), f, "video/mp4")},
            timeout=300,
        ).json()
    if not r.get("ok"):
        raise TelegramError(r.get("description", "שגיאה לא ידועה"))
    if not short:  # captions over 1024 chars go as a reply message
        r2 = requests.post(f"{base}/sendMessage", data={
            "chat_id": chat_id, "text": caption, "parse_mode": "HTML",
            "reply_to_message_id": r["result"]["message_id"]}, timeout=30).json()
        if not r2.get("ok"):
            raise TelegramError(r2.get("description", "שגיאה בשליחת הטקסט"))
    chat = r["result"]["chat"]
    if chat.get("username"):
        return f"https://t.me/{chat['username']}/{r['result']['message_id']}"
    return ""
