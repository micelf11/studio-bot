"""Telegram bot: send a video + AliExpress link from the phone, get a preview, publish now or schedule.

Only the paired owner can use it (Settings shows a 6-digit pairing code to send to the bot once).

Message format (video caption, or a text message right after the video):
    https://he.aliexpress.com/item/....html        <- the product link (required)
    המוצר שכולם קונים | 0-3                          <- a subtitle; optional "| from-to" seconds
    הקישור בתגובות | למטה 2-                         <- optional position word: למעלה / באמצע / למטה
    מחר 20:30                                        <- optional publish time (or "20:30", "28/11 09:00")
"""
import os
import re
import threading
import time
import traceback
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("Asia/Jerusalem")
API = "https://api.telegram.org/bot{token}/{method}"
FILE_URL = "https://api.telegram.org/file/bot{token}/{path}"
MAX_DOWNLOAD = 20 * 1024 * 1024  # Bot API download limit
URL_RE = re.compile(r"https?://\S+")
TIME_RE = re.compile(  # "20:30", "מחר 9:00", "28/11 18:15", "28.11 בשעה 18:15", "היום ב-20:30", "⏰ 20:30"
    r"^\s*(?:⏰\s*)?(?:(היום|מחר)\s*)?(?:(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s*)?(?:בשעה\s*|ב-?\s*)?"
    r"(\d{1,2})[:.](\d{2})\s*$")
POS_WORDS = {"למעלה": "top", "באמצע": "middle", "אמצע": "middle", "למטה": "bottom"}
DEFAULT_POS = ["top", "bottom", "middle", "top"]

HELP = (
    "👋 שלח לי סרטון, ובכיתוב שלו (או בהודעה מיד אחריו):\n\n"
    "1️⃣ הלינק למוצר באלי אקספרס\n"
    "2️⃣ כתוביות, כל אחת בשורה נפרדת (לא חובה)\n"
    "   אפשר להוסיף זמנים: <code>המוצר שכולם קונים | 0-3</code>\n"
    "   ומיקום: <code>הקישור בתגובות | למטה 2-</code>\n"
    "3️⃣ שעת פרסום (לא חובה): <code>20:30</code> או <code>מחר 09:00</code> או <code>28/11 18:00</code>\n\n"
    "אני אכין את הסרטון והטקסטים ואשלח לך תצוגה מקדימה לאישור.\n"
    "/posts – פוסטים מתוזמנים   /cancel – ביטול טיוטה"
)


class BotError(Exception):
    pass


def parse_time(text: str, now: datetime | None = None) -> datetime | None:
    m = TIME_RE.match(text or "")
    if not m:
        return None
    word, day, month, year, hh, mm = m.groups()
    now = now or datetime.now(TZ)
    hh, mm = int(hh), int(mm)
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    if day:
        y = int(year) + (2000 if year and len(year) == 2 else 0) if year else now.year
        at = datetime(y, int(month), int(day), hh, mm, tzinfo=TZ)
        if not year and at < now - timedelta(minutes=1):
            at = at.replace(year=y + 1)
    else:
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if word == "מחר":
            at += timedelta(days=1)
        elif at < now - timedelta(minutes=1):  # "20:30" that already passed today -> tomorrow
            at += timedelta(days=1)
    return at


def parse_subtitle(line: str, index: int) -> dict:
    text, _, opts = line.partition("|")
    pos, start, end = DEFAULT_POS[index], "", ""
    for word, p in POS_WORDS.items():
        if word in opts:
            pos = p
    m = re.search(r"(\d+(?:\.\d+)?)?\s*-\s*(\d+(?:\.\d+)?)?", opts)
    if m:
        start, end = m.group(1) or "", m.group(2) or ""
    return {"text": text.strip(), "position": pos, "start": start, "end": end}


def parse_message(text: str) -> dict:
    """-> {link, subs: [...], at: datetime|None}"""
    out = {"link": "", "subs": [], "at": None}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        url = URL_RE.search(line)
        if url and not out["link"]:
            out["link"] = url.group(0)
            continue
        at = parse_time(line)
        if at:
            out["at"] = at
            continue
        if len(out["subs"]) < 4:
            out["subs"].append(parse_subtitle(line, len(out["subs"])))
    return out


def fmt_time(dt: datetime) -> str:
    local = dt.astimezone(TZ)
    today = datetime.now(TZ).date()
    day = "היום" if local.date() == today else "מחר" if local.date() == today + timedelta(days=1) \
        else local.strftime("%d/%m")
    return f"{day} ב-{local:%H:%M}"


class StudioBot:
    def __init__(self, app_module):
        self.app = app_module
        self.drafts: dict[str, dict] = {}   # chat_id -> {"video": {...}, "text": str}
        self.waiting_time: dict[str, str] = {}  # chat_id -> post_id waiting for a time
        self.waiting_edit: dict[str, dict] = {}  # chat_id -> {"pid", "channel"} waiting for new text
        self.offset = 0
        self.running = False

    # ------------------------------------------------------------ telegram helpers
    @property
    def token(self) -> str:
        return self.app.load_config()["telegram"].get("bot_token", "")

    def call(self, method: str, timeout: float = 40, **params):
        r = requests.post(API.format(token=self.token, method=method), timeout=timeout, **params).json()
        if not r.get("ok"):
            raise BotError(r.get("description", method))
        return r["result"]

    def say(self, chat_id, text: str, buttons=None):
        data = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if buttons:
            import json
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        try:
            return self.call("sendMessage", data=data)
        except BotError:
            traceback.print_exc()

    def download(self, file_id: str, dest: str) -> None:
        info = self.call("getFile", data={"file_id": file_id})
        if info.get("file_size", 0) > MAX_DOWNLOAD:
            raise BotError("big")
        with requests.get(FILE_URL.format(token=self.token, path=info["file_path"]), stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)

    # ------------------------------------------------------------ loop
    def run_forever(self):
        self.running = True
        while self.running:
            if not self.token:
                time.sleep(15)
                continue
            try:
                updates = self.call("getUpdates", timeout=40, data={
                    "offset": self.offset, "timeout": 30,
                    "allowed_updates": '["message","callback_query"]'})
            except (BotError, requests.RequestException) as e:
                if "Conflict" in str(e) or "webhook" in str(e).lower():
                    try:
                        self.call("deleteWebhook")
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(5)
                continue
            for u in updates:
                self.offset = u["update_id"] + 1
                try:
                    self.handle(u)
                except Exception:  # noqa: BLE001 - one bad update must not stop the bot
                    traceback.print_exc()

    # ------------------------------------------------------------ dispatch
    def owner(self) -> str:
        return str(self.app.load_config()["telegram"].get("owner_chat_id") or "")

    def handle(self, u: dict):
        if "callback_query" in u:
            return self.on_button(u["callback_query"])
        msg = u.get("message") or {}
        chat = msg.get("chat", {})
        if chat.get("type") != "private":
            return
        chat_id = str(chat["id"])
        text = (msg.get("text") or msg.get("caption") or "").strip()

        if chat_id != self.owner():
            return self.try_pair(chat_id, text)
        if text in ("/start", "/help"):
            return self.say(chat_id, HELP)
        if text == "/cancel":
            self.drafts.pop(chat_id, None)
            self.waiting_time.pop(chat_id, None)
            self.waiting_edit.pop(chat_id, None)
            return self.say(chat_id, "🗑️ בוטל")
        if text == "/posts":
            return self.list_scheduled(chat_id)

        if chat_id in self.waiting_time and parse_time(text):
            return self.schedule(chat_id, self.waiting_time.pop(chat_id), parse_time(text))

        vid = msg.get("video")
        if chat_id in self.waiting_edit and text and not vid:
            return self.apply_edit(chat_id, msg.get("text") or msg.get("caption") or "") or (msg.get("document") if str((msg.get("document") or {}).get("mime_type", "")).startswith("video/") else None)
        draft = self.drafts.setdefault(chat_id, {"video": None, "text": ""})
        if vid:
            draft["video"] = vid
            draft["text"] = text
        elif text:
            draft["text"] = (draft["text"] + "\n" + text).strip()
        else:
            return
        parsed = parse_message(draft["text"])
        if not draft["video"]:
            return self.say(chat_id, "📎 שלח לי קודם את הסרטון (ואפשר לכתוב את הלינק בכיתוב שלו)")
        if not parsed["link"]:
            return self.say(chat_id, "🎬 קיבלתי את הסרטון. עכשיו שלח את הלינק למוצר באלי אקספרס")
        self.drafts.pop(chat_id, None)
        threading.Thread(target=self.build_post, args=(chat_id, draft["video"], parsed), daemon=True, name="build-post").start()

    def try_pair(self, chat_id: str, text: str):
        cfg = self.app.load_config()
        code = cfg["telegram"].get("pair_code", "")
        if code and text.strip() == code:
            cfg["telegram"]["owner_chat_id"] = chat_id
            cfg["telegram"]["pair_code"] = ""
            self.app.save_config(cfg)
            self.say(chat_id, "✅ הטלפון חובר לסטודיו!\n\n" + HELP)
        # strangers get no reply at all

    # ------------------------------------------------------------ build + preview
    def build_post(self, chat_id: str, vid: dict, parsed: dict):
        self.say(chat_id, "⏳ מכין את הפוסט: יוצר קישור, כותב טקסטים וצורב כתוביות…")
        cfg = self.app.load_config()
        try:
            import aliexpress
            info = aliexpress.process_url(cfg["aliexpress"], parsed["link"])
        except Exception as e:  # noqa: BLE001
            return self.say(chat_id, f"❌ לא הצלחתי ליצור קישור שותפים:\n{e}\n\nשלח שוב את הסרטון והלינק")
        form = {**(info.get("auto") or {}), "link": info["link"]}
        form.setdefault("name", (info.get("title") or "מוצר")[:60])
        for i, s in enumerate(parsed["subs"], start=1):
            form.update({f"sub{i}": s["text"], f"sub{i}_pos": s["position"],
                         f"sub{i}_start": s["start"], f"sub{i}_end": s["end"]})
        ext = os.path.splitext(vid.get("file_name") or "")[1].lower() or ".mp4"
        try:
            meta = self.app.create_post_from(lambda p: self.download(vid["file_id"], p), ext, form, source="telegram")
        except BotError as e:
            if str(e) == "big":
                return self.say(chat_id, "❌ הסרטון גדול מ-20MB, והבוט לא יכול להוריד אותו.\n"
                                         "שלח אותו כסרטון רגיל (לא כקובץ), כך שטלגרם תכווץ אותו")
            return self.say(chat_id, f"❌ שגיאה בהורדת הסרטון: {e}")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self.say(chat_id, f"❌ שגיאה בהכנת הסרטון:\n{e}")
        self.send_preview(chat_id, meta, parsed["at"])

    def short_id(self, pid: str) -> str:
        """Telegram button data is limited to 64 bytes; the timestamp part of the id is unique enough."""
        return pid[:15]

    def resolve(self, short: str) -> str:
        for name in self.app.list_post_ids():
            if name.startswith(short):
                return name
        raise FileNotFoundError(short)

    def send_preview(self, chat_id: str, meta: dict, at: datetime | None):
        import publish
        pid = meta["id"]
        sid = self.short_id(pid)
        path = os.path.join(self.app.post_dir(pid), "final.mp4")
        caption = publish.to_telegram_html(meta["captions"].get("telegram", ""))[:1000]
        with open(path, "rb") as f:
            sent = self.call("sendVideo", timeout=300, data={"chat_id": chat_id, "caption": caption,
                                                            "parse_mode": "HTML", "supports_streaming": "true"},
                             files={"video": ("preview.mp4", f, "video/mp4")})
        if hasattr(self.app, "on_preview_sent"):  # cloud: keep Telegram's copy of the finished video
            self.app.on_preview_sent(pid, sent)
        self.send_actions(chat_id, meta, at)

    def send_actions(self, chat_id: str, meta: dict, at: datetime | None = None):
        import publish
        sid = self.short_id(meta["id"])
        buttons = [[{"text": "📤 פרסם עכשיו", "callback_data": f"now:{sid}"},
                    {"text": "⏰ תזמן", "callback_data": f"ask:{sid}"}],
                   [{"text": "✏️ ערוך טקסט טלגרם", "callback_data": f"edt:{sid}"},
                    {"text": "✏️ ערוך אינסטגרם", "callback_data": f"edi:{sid}"}],
                   [{"text": "❌ בטל ומחק", "callback_data": f"del:{sid}"}]]
        if at:
            buttons.insert(0, [{"text": f"✅ פרסם {fmt_time(at)}", "callback_data": f"at:{sid}:{int(at.timestamp())}"}])
        ig = meta["captions"].get("instagram", "")
        self.say(chat_id, f"👆 זה הטקסט לטלגרם ולוואטסאפ.\n📸 באינסטגרם: <i>{publish.html.escape(ig)}</i>\n\n"
                          "מה לעשות?", buttons)

    def apply_edit(self, chat_id: str, new_text: str):
        import publish
        req = self.waiting_edit.pop(chat_id)
        pid, channel = req["pid"], req["channel"]
        with self.app._meta_lock:
            meta = self.app.load_meta(pid)
            if any(meta["jobs"].get(ch, {}).get("status") in ("running", "done") for ch in
                   (("telegram", "whatsapp") if channel == "telegram" else ("instagram",))):
                return self.say(chat_id, "⚠️ הטקסט הזה כבר פורסם, אי אפשר לשנות אותו")
            if channel == "telegram":  # one text for the channel and the WhatsApp group
                meta["captions"]["telegram"] = meta["captions"]["whatsapp"] = new_text.strip()
            else:
                meta["captions"]["instagram"] = new_text.strip()
            self.app.save_meta(meta)
        shown = publish.to_telegram_html(new_text.strip()) if channel == "telegram" else publish.html.escape(new_text)
        self.say(chat_id, "✅ עודכן. כך זה ייראה:\n\n" + shown)
        self.send_actions(chat_id, meta)

    # ------------------------------------------------------------ buttons
    def on_button(self, q: dict):
        chat_id = str(q["message"]["chat"]["id"])
        try:
            self.call("answerCallbackQuery", data={"callback_query_id": q["id"]})
        except BotError:
            pass
        if chat_id != self.owner():
            return
        action, _, rest = (q.get("data") or "").partition(":")
        sid, _, extra = rest.partition(":")
        try:
            pid = self.resolve(sid)
            self.app.load_meta(pid)
        except Exception:  # noqa: BLE001
            return self.say(chat_id, "⚠️ הפוסט הזה כבר לא קיים")
        if action == "now":
            self.schedule(chat_id, pid, datetime.now(TZ))
        elif action == "at":
            self.schedule(chat_id, pid, datetime.fromtimestamp(int(extra), TZ))
        elif action in ("edt", "edi"):
            channel = "telegram" if action == "edt" else "instagram"
            current = self.app.load_meta(pid)["captions"].get(channel, "")
            self.waiting_edit[chat_id] = {"pid": pid, "channel": channel}
            # the current text as a plain message: long-press -> copy, change, send back
            self.call("sendMessage", data={"chat_id": chat_id, "text": current or "(ריק)"})
            hint = " כוכביות *כך* = הדגשה." if channel == "telegram" else ""
            self.say(chat_id, f"✏️ זה הטקסט הנוכחי. העתק אותו, תקן ושלח לי את הנוסח החדש.{hint}\n/cancel לביטול")
        elif action == "ask":
            self.waiting_time[chat_id] = pid
            self.say(chat_id, "⏰ מתי לפרסם? שלח שעה, למשל <code>20:30</code> או <code>מחר 09:00</code>")
        elif action == "unsch":
            with self.app._meta_lock:
                meta = self.app.load_meta(pid)
                for ch in list(meta["jobs"]):
                    if meta["jobs"][ch].get("status") == "scheduled":
                        meta["jobs"].pop(ch)
                self.app.save_meta(meta)
            self.say(chat_id, "🛑 התזמון בוטל.")
            self.send_actions(chat_id, self.app.load_meta(pid))
        elif action == "del":
            meta = self.app.load_meta(pid)
            if any(j.get("status") in ("running", "done") for j in meta["jobs"].values()):
                return self.say(chat_id, "⚠️ הפוסט כבר פורסם או מתפרסם, לא מחקתי")
            self.app.delete_post(pid)
            self.say(chat_id, "🗑️ נמחק")

    def schedule(self, chat_id: str, pid: str, at: datetime):
        if at < datetime.now(TZ) - timedelta(minutes=1):
            return self.say(chat_id, "⚠️ הזמן הזה כבר עבר. שלח שעה אחרת")
        meta = self.app.schedule_post(pid, at)
        when = "עכשיו" if at <= datetime.now(TZ) + timedelta(minutes=1) else fmt_time(at)
        import publish
        lt = publish.html.escape(meta["captions"].get("linktree", ""))
        self.say(chat_id, f"✅ יתפרסם {when}: אינסטגרם + טלגרם, ותקבל כאן את הפוסט לוואטסאפ.\n"
                          f"אעדכן אותך כשכל ערוץ עולה.",
                 [[{"text": "🛑 בטל תזמון", "callback_data": f"unsch:{self.short_id(pid)}"}]] if when != "עכשיו" else None)
        self.say(chat_id, f"🌳 ללינקטרי:\n<b>כותרת:</b> {lt}\n<b>קישור:</b> {meta['form'].get('link', '')}\n\n"
                          f"פתח את Linktree ← Add ← הדבק")

    def list_scheduled(self, chat_id: str):
        lines = []
        for name in sorted(self.app.list_post_ids()):
            try:
                meta = self.app.load_meta(name)
            except Exception:  # noqa: BLE001
                continue
            ats = [j["at"] for j in meta["jobs"].values() if j.get("status") == "scheduled" and j.get("at")]
            if ats:
                at = self.app.parse_iso(min(ats))
                lines.append(f"• {meta['form'].get('name', name)[:40]} – {fmt_time(at)}")
        self.say(chat_id, "📅 מתוזמנים:\n" + "\n".join(lines) if lines else "אין פוסטים מתוזמנים")
