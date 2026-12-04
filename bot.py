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
POS_WORDS = {"למעלה": "top", "באמצע": "middle", "אמצע": "middle", "למטה": "bottom"}
POS_NAMES = {"top": "למעלה", "middle": "באמצע", "bottom": "למטה"}
DEFAULT_POS = ["top", "bottom", "middle", "top"]
CHANNELS_ALL = ("instagram", "telegram", "whatsapp")


def publish_escape(text: str) -> str:
    import html
    return html.escape(text or "", quote=False)


def fallback_povs(name: str) -> list[str]:
    """Top-subtitle ideas when the AI isn't available."""
    return [f"POV: מצאת את {name} 😍", "POV: הגאדג'ט שלא ידעת שאתה צריך 🤯", "POV: כולם שואלים מאיפה זה 👀",
            "POV: אתה מזמין את זה עכשיו 🛒", "POV: החיים לפני ואחרי 😅"]


def format_subs(form: dict) -> str:
    """Subtitles back in the same format they are typed in, so they can be copied, fixed and resent."""
    lines = []
    for i in range(1, 5):
        text = (form.get(f"sub{i}") or "").strip()
        if not text:
            continue
        start, end = form.get(f"sub{i}_start") or "", form.get(f"sub{i}_end") or ""
        timing = f" {start}-{end}" if (start or end) else ""
        lines.append(f"{text} | {POS_NAMES.get(form.get(f'sub{i}_pos'), 'למעלה')}{timing}")
    return "\n".join(lines)

HELP = (
    "👋 הכי פשוט: שלח הודעה עם לינק לרילס באינסטגרם, לינק למוצר באלי אקספרס ושעת פרסום.\n"
    "אני אוסיף כתובית תחתונה \"לקבלת קישור תגיבו...\" ואציע לך 5 כתוביות POV עליונות לבחירה.\n\n"
    "רוצה לכתוב כתוביות בעצמך? שלח סרטון (או לינק לרילס), ובכיתוב:\n"
    "1️⃣ הלינק למוצר באלי אקספרס\n"
    "2️⃣ כתוביות, כל אחת בשורה נפרדת (לא חובה)\n"
    "   אפשר להוסיף זמנים: <code>המוצר שכולם קונים | 0-3</code>\n"
    "   ומיקום: <code>הקישור בתגובות | למטה 2-</code>\n"
    "3️⃣ שעת פרסום (לא חובה): <code>20:30</code> או <code>מחר 09:00</code> או <code>28/11 18:00</code>\n\n"
    "אני אכין את הסרטון והטקסטים ואשלח לך תצוגה מקדימה לאישור.\n"
    "בתצוגה המקדימה אפשר לערוך הכול: טקסט טלגרם, אינסטגרם, כתוביות, לינקטרי ושעה.\n\n"
    "/posts – פוסטים שממתינים לפרסום (לחיצה = עריכה)\n/cancel – ביטול טיוטה או עריכה"
)


class BotError(Exception):
    pass


DAY_WORDS = {"היום": 0, "מחר": 1, "מחרתיים": 2}
_DATE_TIME = re.compile(r"^(?:(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s+)?(\d{1,2})[:.](\d{2})$")
_TIME_DATE = re.compile(r"^(\d{1,2})[:.](\d{2})\s+(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?$")


WEEKDAYS = {"ראשון": 6, "שני": 0, "שלישי": 1, "רביעי": 2, "חמישי": 3, "שישי": 4, "שבת": 5}  # Python weekday()


def _normalize_time_text(text: str) -> tuple[str, str]:
    """Strip filler words so 'מחר ה29.11 בשעה 09:40' -> ('מחר', '29.11 09:40'). Weekdays -> 'wd:<n>'."""
    t = (text or "").replace("⏰", " ").replace(",", " ")
    word = ""
    m = re.search(r"(?<!\w)[בהל]?-?(מחרתיים|מחר|היום)(?!\w)", t)
    if m:
        word = m.group(1)
        t = t[:m.start()] + " " + t[m.end():]
    m = re.search(r"(?<!\w)(?:ב?יום\s+|ב)?(ראשון|שני|שלישי|רביעי|חמישי|שישי|שבת)(?!\w)", t)
    if m:
        word = word or f"wd:{WEEKDAYS[m.group(1)]}"
        t = t[:m.start()] + " " + t[m.end():]
    t = re.sub(r"(?<!\w)(?:בשעה|שעה|ביום|בתאריך|תאריך|יום|ב-|ה-|ל-)(?!\w)", " ", t)
    t = re.sub(r"(?<![\w.:/])[בהל]-?(?=\d)", "", t)  # ה29.11 / ב20:30 / ל-9:00
    return word, re.sub(r"\s+", " ", t).strip()


def looks_like_time(text: str) -> bool:
    """A line that is only a date/time (even one we can't read) must never become a subtitle."""
    _, rest = _normalize_time_text(text)
    return bool(re.search(r"\d{1,2}[:.]\d{2}", rest)) and not re.search(r"[^\d\s:./]", rest)


def parse_time(text: str, now: datetime | None = None) -> datetime | None:
    word, rest = _normalize_time_text(text)
    m = _DATE_TIME.match(rest)
    if m:
        day, month, year, hh, mm = m.groups()
    else:
        m2 = _TIME_DATE.match(rest)
        if not m2:
            return None
        hh, mm, day, month, year = m2.groups()
    now = now or datetime.now(TZ)
    hh, mm = int(hh), int(mm)
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    if day:  # an explicit date wins over "מחר"/"היום"
        y = int(year) + (2000 if year and len(year) == 2 else 0) if year else now.year
        try:
            at = datetime(y, int(month), int(day), hh, mm, tzinfo=TZ)
        except ValueError:
            return None
        if not year and at < now - timedelta(days=60):  # "5.1" in December = next January; yesterday = passed
            at = at.replace(year=y + 1)
    else:
        at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if word.startswith("wd:"):  # "יום ראשון 09:40" -> the next Sunday (today if still ahead)
            ahead = (int(word[3:]) - now.weekday()) % 7
            at += timedelta(days=ahead)
            if at < now - timedelta(minutes=1):
                at += timedelta(days=7)
        elif word:
            at += timedelta(days=DAY_WORDS[word])
        elif at < now - timedelta(minutes=1):  # "20:30" that already passed today -> tomorrow
            at += timedelta(days=1)
    return at


def parse_subtitle(line: str, index: int) -> dict:
    text, _, opts = line.partition("|")
    pos, start, end = DEFAULT_POS[index], "", ""
    for word, p in POS_WORDS.items():
        if word in opts:
            pos = p
    m = re.search(r"(\d+(?:\.\d+)?%?)?\s*-\s*(\d+(?:\.\d+)?%?)?", opts)  # seconds, or % of the video
    if m:
        start, end = m.group(1) or "", m.group(2) or ""
    return {"text": text.strip(), "position": pos, "start": start, "end": end}


INSTAGRAM_RE = re.compile(r"https?://(?:www\.)?(?:instagram\.com|instagr\.am)/(?:[^/\s]+/)?(?:reels?|p|tv)/[\w-]+\S*")


def parse_message(text: str) -> dict:
    """-> {link, video_url, subs: [...], at: datetime|None}. video_url = an Instagram post/reel to download."""
    out = {"link": "", "video_url": "", "subs": [], "at": None, "bad_time": ""}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        url = URL_RE.search(line)
        if url:
            if INSTAGRAM_RE.match(url.group(0)):
                out["video_url"] = out["video_url"] or url.group(0)
            elif not out["link"]:
                out["link"] = url.group(0)
            continue
        at = parse_time(line)
        if at:
            out["at"] = at
            continue
        if looks_like_time(line):  # a date/time we couldn't read: never burn it onto the video
            out["bad_time"] = line
            continue
        if len(out["subs"]) < 4:
            out["subs"].append(parse_subtitle(line, len(out["subs"])))
    return out


def fmt_time(dt: datetime) -> str:
    local = dt.astimezone(TZ)
    today = datetime.now(TZ).date()
    day = "היום" if local.date() == today else "מחר" if local.date() == today + timedelta(days=1) \
        else local.strftime("%d/%m" if local.year == today.year else "%d/%m/%Y")
    return f"{day} ב-{local:%H:%M}"


class StudioBot:
    def __init__(self, app_module):
        self.app = app_module
        self.drafts: dict[str, dict] = {}   # chat_id -> {"video": {...}, "text": str}
        self.waiting_time: dict[str, str] = {}  # chat_id -> post_id waiting for a time
        self.waiting_edit: dict[str, dict] = {}  # chat_id -> {"pid", "channel"} waiting for new text
        self.waiting_pov: dict[str, dict] = {}  # chat_id -> post waiting for its top subtitle to be chosen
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

    def fetch_source(self, vid: dict):
        """A function that writes the raw clip to a path: from a Telegram upload or an Instagram link."""
        if vid.get("ig_url"):
            return lambda dest: self.download_instagram(vid["ig_url"], dest)
        return lambda dest: self.download(vid["file_id"], dest)

    def download_instagram(self, url: str, dest: str) -> None:
        """Download a public Instagram reel/post (best quality, with sound) to dest (.mp4)."""
        import yt_dlp
        import video
        base = os.path.splitext(dest)[0] + "_ig"
        opts = {"outtmpl": base + ".%(ext)s", "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
                "merge_output_format": "mp4", "noplaylist": True, "quiet": True, "no_warnings": True,
                "noprogress": True,
                "ffmpeg_location": os.path.dirname(video.find_tool("ffmpeg"))}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except Exception as e:  # noqa: BLE001 - yt-dlp raises many kinds
            print(f"[instagram] download failed: {e}", flush=True)
            raise BotError("instagram")
        got = base + ".mp4"
        if not os.path.exists(got):
            raise BotError("instagram")
        os.replace(got, dest)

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
            self.waiting_pov.pop(chat_id, None)
            return self.say(chat_id, "🗑️ בוטל")
        if text == "/posts":
            return self.list_scheduled(chat_id)

        if chat_id in self.waiting_time and text and not msg.get("video") and not URL_RE.search(text):
            at = parse_time(text)
            if not at:  # never let a misunderstood time silently become something else
                return self.say(chat_id, f"⚠️ לא הבנתי את השעה \"{publish_escape(text)}\".\n"
                                         "נסה למשל: <code>מחר 09:40</code>, <code>29.11 18:15</code> או <code>20:30</code>"
                                         "\n(/cancel לביטול)")
            return self.schedule(chat_id, self.waiting_time.pop(chat_id), at)

        doc = msg.get("document") or {}
        vid = msg.get("video") or (doc if str(doc.get("mime_type", "")).startswith("video/") else None)
        if chat_id in self.waiting_pov and text and not vid and not URL_RE.search(text):  # their own top subtitle
            return self.choose_pov(chat_id, text.strip())
        if chat_id in self.waiting_edit and text and not vid:
            return self.apply_edit(chat_id, msg.get("text") or msg.get("caption") or "")
        draft = self.drafts.get(chat_id) or {}
        if time.time() - draft.get("ts", 0) > 30 * 60:  # a half-finished post from long ago is forgotten
            draft = {}
        if vid or (text and INSTAGRAM_RE.search(text)):  # a new video starts a new post
            # keep an AliExpress link sent just before it, but never text that belonged to an older video
            before = draft.get("text", "") if not draft.get("video") else ""
            draft = {"video": vid, "text": (before + "\n" + text).strip()}
        elif text and (draft.get("video") or URL_RE.search(text)):
            draft = {"video": draft.get("video"), "text": (draft.get("text", "") + "\n" + text).strip()}
        elif text:  # plain chat with no post in progress: never keep it (it would become a subtitle later)
            self.drafts.pop(chat_id, None)
            return self.say(chat_id, "🤔 לא בטוח מה לעשות עם זה.\nכדי ליצור פוסט שלח לינק לרילס (או סרטון) "
                                     "+ לינק לאלי אקספרס + שעה.\nלעריכת פוסט קיים: /posts")
        else:
            return
        draft["ts"] = time.time()
        self.drafts[chat_id] = draft
        parsed = parse_message(draft["text"])
        if not draft["video"] and parsed["video_url"]:  # an Instagram link instead of the video file
            draft["video"] = {"ig_url": parsed["video_url"]}
        if not draft["video"]:
            return self.say(chat_id, "📎 שלח לי סרטון, או לינק לרילס באינסטגרם (ואפשר לכתוב את הלינק למוצר באותה הודעה)")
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
        if parsed.get("bad_time"):
            self.say(chat_id, f"⚠️ לא הבנתי את שעת הפרסום \"{parsed['bad_time']}\", אז לא תזמנתי.\n"
                              "אחרי התצוגה המקדימה לחץ ⏰ תזמן ושלח למשל <code>מחר 09:40</code>")
        cfg = self.app.load_config()
        try:
            import aliexpress
            info = aliexpress.process_url(cfg["aliexpress"], parsed["link"])
        except Exception as e:  # noqa: BLE001
            return self.say(chat_id, f"❌ לא הצלחתי ליצור קישור שותפים:\n{e}\n\nשלח שוב את הסרטון והלינק")
        ext = os.path.splitext(vid.get("file_name") or "")[1].lower() or ".mp4"
        if vid.get("ig_url"):
            self.say(chat_id, "📥 מוריד את הסרטון מאינסטגרם…")
        auto_subs = not parsed["subs"]  # no subtitles typed: bottom one is automatic, top one is chosen
        clip = None
        if hasattr(self.app, "ai_write"):  # download once so the AI can watch the clip
            import tempfile
            clip = os.path.join(tempfile.mkdtemp(), "clip" + ext)
            try:
                self.fetch_source(vid)(clip)
            except BotError as e:
                return self.download_error(chat_id, e)
        ai = None
        if hasattr(self.app, "ai_write"):  # natural Hebrew from the AI; rule-based text is the fallback
            ai = self.app.ai_write(info, video_path=clip, want_subs=auto_subs)
        if clip:
            import shutil
            shutil.rmtree(os.path.dirname(clip), ignore_errors=True)
        form = {**(info.get("auto") or {}), **{k: v for k, v in (ai or {}).items() if k != "pov"},
                "link": info["link"]}
        form.setdefault("name", (info.get("title") or "מוצר")[:60])
        product = {k: info.get(k) for k in ("product_id", "title", "category") if info.get(k)}
        if not form.get("hook"):
            self.say(chat_id, "⚠️ לא הצלחתי לכתוב טקסט לטלגרם הפעם (אלי אקספרס/ה-AI לא ענו).\n"
                              "בתצוגה המקדימה לחץ 🔄 כתוב את הטקסט מחדש, או ✏️ ערוך טלגרם")
        at = int(parsed["at"].timestamp()) if parsed.get("at") else None

        if not auto_subs:
            for i, s in enumerate(parsed["subs"], start=1):
                form.update({f"sub{i}": s["text"], f"sub{i}_pos": s["position"],
                             f"sub{i}_start": s["start"], f"sub{i}_end": s["end"]})
            return self.finish_build(chat_id, vid, form, product, ext, at)

        keyword = (form.get("keyword") or cfg.get("keyword") or "אני").strip()
        form["keyword"] = keyword  # the same word in the subtitle and in the Instagram caption
        form.update({"sub2": f'לקבלת קישור תגיבו "{keyword}"👇', "sub2_pos": "bottom",
                     "sub2_start": "75%", "sub2_end": ""})
        options = (ai or {}).get("pov") or fallback_povs(form["name"])
        self.waiting_pov[chat_id] = {"vid": vid, "form": form, "product": product, "ext": ext, "at": at,
                                     "options": options}
        lines = "\n".join(f"{n}. {publish_escape(o)}" for n, o in enumerate(options, start=1))
        buttons = [[{"text": str(n), "callback_data": f"pov:{n}"} for n in range(1, len(options) + 1)],
                   [{"text": "✏️ אכתוב בעצמי", "callback_data": "pov:own"},
                    {"text": "🚫 בלי כתובית עליונה", "callback_data": "pov:none"}]]
        self.say(chat_id, f"🎬 הכתובית התחתונה (ב-25% האחרונים):\n<b>{publish_escape(form['sub2'])}</b>\n\n"
                          f"בחר כתובית עליונה (ב-65% הראשונים):\n{lines}", buttons)

    def download_error(self, chat_id: str, e: Exception):
        if str(e) == "big":
            return self.say(chat_id, "❌ הסרטון גדול מ-20MB, והבוט לא יכול להוריד אותו.\n"
                                     "שלח אותו כסרטון רגיל (לא כקובץ), כך שטלגרם תכווץ אותו")
        if str(e) == "instagram":
            return self.say(chat_id, "❌ לא הצלחתי להוריד את הסרטון מאינסטגרם (ייתכן שהוא פרטי, נמחק, "
                                     "או שאינסטגרם חסמה זמנית).\nשלח את הסרטון עצמו עם אותו כיתוב, ואמשיך משם")
        return self.say(chat_id, f"❌ שגיאה בהורדת הסרטון: {e}")

    def choose_pov(self, chat_id: str, top: str | None):
        """The top subtitle was picked (or typed, or skipped): build the video and show the preview."""
        pending = self.waiting_pov.pop(chat_id, None)
        if not pending:
            return self.say(chat_id, "⚠️ אין פוסט שמחכה לבחירת כתובית. שלח את הלינקים מחדש")
        form = pending["form"]
        if top:
            form.update({"sub1": top, "sub1_pos": "top", "sub1_start": "", "sub1_end": "65%"})
        self.say(chat_id, "⏳ צורב כתוביות ומכין תצוגה מקדימה…")
        threading.Thread(target=self.finish_build, daemon=True, name="build-post",
                         args=(chat_id, pending["vid"], form, pending["product"], pending["ext"], pending["at"])).start()

    def finish_build(self, chat_id: str, vid: dict, form: dict, product: dict, ext: str, at: int | None):
        try:
            meta = self.app.create_post_from(self.fetch_source(vid), ext, form, source="telegram")
        except BotError as e:
            return self.download_error(chat_id, e)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self.say(chat_id, f"❌ שגיאה בהכנת הסרטון:\n{e}")
        with self.app._meta_lock:  # keep the raw clip's source: editing subtitles re-makes the video from it
            meta = self.app.load_meta(meta["id"])
            meta["source_video"] = {**{k: vid[k] for k in ("file_id", "ig_url") if vid.get(k)}, "ext": ext}
            meta["product"] = product
            if at:  # the time from the message: scheduled as soon as the preview is out (also after a re-make)
                meta["planned_at"] = datetime.fromtimestamp(at, TZ).isoformat(timespec="seconds")
            self.app.save_meta(meta)
        try:
            self.send_preview(chat_id, meta, datetime.fromtimestamp(at, TZ) if at else None)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.say(chat_id, f"❌ הפוסט נשמר, אבל שליחת התצוגה המקדימה נכשלה:\n{publish_escape(str(e))}\n\n"
                              "שלח /posts ובחר את הפוסט כדי לנסות שוב")

    def rewrite(self, chat_id: str, pid: str):
        """Ask the AI for a fresh hook/benefits/description and rebuild the texts from the templates."""
        import publish
        meta = self.app.load_meta(pid)
        if any(j.get("status") in ("running", "done") for j in meta["jobs"].values()):
            return self.say(chat_id, "⚠️ הפוסט כבר התחיל להתפרסם, אי אפשר לכתוב מחדש")
        self.say(chat_id, "✍️ כותב טקסט חדש…")
        product = dict(meta.get("product") or {})
        if not product.get("title") and product.get("product_id"):  # the lookup failed when the post was made
            try:
                import aliexpress
                details = aliexpress.product_details(self.app.load_config()["aliexpress"], product["product_id"])
                product.update({k: details[k] for k in ("title", "category") if details.get(k)})
            except Exception as e:  # noqa: BLE001
                print(f"[bot] product lookup on rewrite failed: {e}", flush=True)
        clip = None
        if not product.get("title") and meta.get("source_video"):  # no product data: let the AI watch the clip
            import tempfile
            clip = os.path.join(tempfile.mkdtemp(), "clip" + (meta["source_video"].get("ext") or ".mp4"))
            try:
                self.fetch_source(meta["source_video"])(clip)
            except Exception:  # noqa: BLE001
                clip = None
        ai = self.app.ai_write(product, video_path=clip)
        if clip:
            import shutil
            shutil.rmtree(os.path.dirname(clip), ignore_errors=True)
        if product.get("title") and product != meta.get("product"):
            with self.app._meta_lock:
                fresh_meta = self.app.load_meta(pid)
                fresh_meta["product"] = product
                self.app.save_meta(fresh_meta)
        if not ai:
            return self.say(chat_id, "⚠️ לא הצלחתי לכתוב כרגע. נסה שוב בעוד דקה, או ערוך ידנית")
        with self.app._meta_lock:
            meta = self.app.load_meta(pid)
            meta["form"].update(ai)
            fresh = self.app.make_captions(self.app.load_config(), meta["form"])
            for key in ("telegram", "whatsapp", "linktree", "dm", "instagram"):
                if key in fresh:
                    meta["captions"][key] = fresh[key]
            self.app.save_meta(meta)
        self.say(chat_id, "✅ הטקסט החדש:\n\n" + publish.to_telegram_html(meta["captions"].get("telegram", "")))
        self.send_actions(chat_id, meta)

    def rebuild_video(self, chat_id: str, pid: str):
        meta = self.app.load_meta(pid)
        src = meta.get("source_video")
        if not src:
            return self.say(chat_id, "⚠️ לפוסט הזה אין סרטון מקור שמור. מחק אותו ושלח שוב את הסרטון")
        self.say(chat_id, "⏳ צורב את הכתוביות מחדש…")
        try:
            meta = self.app.reburn_post(pid, self.fetch_source(src), src["ext"])
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self.say(chat_id, f"❌ שגיאה בצריבת הכתוביות:\n{e}")
        try:
            self.send_preview(chat_id, meta, None)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.say(chat_id, f"❌ שליחת התצוגה המקדימה נכשלה:\n{publish_escape(str(e))}\nנסה שוב דרך /posts")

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
        sent, error = None, None
        for attempt in range(3):  # uploads to Telegram sometimes time out or fail for a moment
            data = {"chat_id": chat_id, "supports_streaming": "true"}
            if attempt < 2:  # last try without the caption, in case the text is what Telegram rejects
                data.update(caption=caption, parse_mode="HTML")
            try:
                with open(path, "rb") as f:
                    sent = self.call("sendVideo", timeout=(20, 120), data=data,
                                     files={"video": ("preview.mp4", f, "video/mp4")})
                break
            except Exception as e:  # noqa: BLE001
                error = e
                print(f"[bot] preview upload failed (try {attempt + 1}): {e}", flush=True)
                time.sleep(3)
        if sent is None:
            raise BotError(f"שליחת הסרטון לטלגרם נכשלה: {error}")
        if hasattr(self.app, "on_preview_sent"):  # cloud: keep Telegram's copy of the finished video
            self.app.on_preview_sent(pid, sent)
        with self.app._meta_lock:
            fresh = self.app.load_meta(pid)
            planned = fresh.pop("planned_at", "") or ""
            if planned:
                self.app.save_meta(fresh)
        if planned and not fresh["jobs"]:  # a time came with the links: schedule it right away
            self.schedule(chat_id, pid, self.app.parse_iso(planned))
            fresh = self.app.load_meta(pid)
        self.send_actions(chat_id, fresh)

    def scheduled_at(self, meta: dict) -> datetime | None:
        ats = [j["at"] for j in meta["jobs"].values() if j.get("status") == "scheduled" and j.get("at")]
        return self.app.parse_iso(min(ats)) if ats else None

    def send_actions(self, chat_id: str, meta: dict, at: datetime | None = None):
        import publish
        sid = self.short_id(meta["id"])
        sched = self.scheduled_at(meta)
        if sched:
            buttons = [[{"text": "📤 פרסם עכשיו", "callback_data": f"now:{sid}"},
                        {"text": "⏰ שנה שעה", "callback_data": f"ask:{sid}"}],
                       [{"text": "🛑 בטל תזמון", "callback_data": f"unsch:{sid}"}]]
        else:
            buttons = [[{"text": "📤 פרסם עכשיו", "callback_data": f"now:{sid}"},
                        {"text": "⏰ תזמן", "callback_data": f"ask:{sid}"}]]
            if at:
                buttons.insert(0, [{"text": f"✅ פרסם {fmt_time(at)}",
                                    "callback_data": f"at:{sid}:{int(at.timestamp())}"}])
        if hasattr(self.app, "ai_available") and self.app.ai_available() and meta.get("product"):
            buttons.append([{"text": "🔄 כתוב את הטקסט מחדש", "callback_data": f"rew:{sid}"}])
        buttons += [[{"text": "✏️ טקסט טלגרם", "callback_data": f"edt:{sid}"},
                     {"text": "✏️ אינסטגרם", "callback_data": f"edi:{sid}"}],
                    [{"text": "✏️ כתוביות", "callback_data": f"eds:{sid}"},
                     {"text": "✏️ לינקטרי", "callback_data": f"edl:{sid}"}],
                    [{"text": "❌ בטל ומחק", "callback_data": f"del:{sid}"}]]
        esc = publish.html.escape
        status = f"⏰ מתוזמן ל{fmt_time(sched)}\n" if sched else ""
        self.say(chat_id, f"{status}👆 הסרטון והטקסט לטלגרם ולוואטסאפ.\n"
                          f"📸 אינסטגרם: <i>{esc(meta['captions'].get('instagram', ''))}</i>\n"
                          f"🌳 לינקטרי: <i>{esc(meta['captions'].get('linktree', ''))}</i>\n\nמה לעשות?", buttons)

    def apply_edit(self, chat_id: str, new_text: str):
        import publish
        req = self.waiting_edit.pop(chat_id)
        pid, channel = req["pid"], req["channel"]
        affected = {"telegram": ("telegram", "whatsapp"), "instagram": ("instagram",),
                    "subs": CHANNELS_ALL, "linktree": ()}[channel]
        with self.app._meta_lock:
            meta = self.app.load_meta(pid)
            if any(meta["jobs"].get(ch, {}).get("status") in ("running", "done") for ch in affected):
                return self.say(chat_id, "⚠️ זה כבר פורסם, אי אפשר לשנות")
            if channel == "telegram":  # one text for the channel and the WhatsApp group
                meta["captions"]["telegram"] = meta["captions"]["whatsapp"] = new_text.strip()
            elif channel == "subs":
                for i in range(1, 5):
                    for suffix in ("", "_pos", "_start", "_end"):
                        meta["form"].pop(f"sub{i}{suffix}", None)
                if new_text.strip() not in ("-", "ללא", "בלי", "אין"):
                    for i, s in enumerate(parse_message(new_text)["subs"], start=1):
                        meta["form"].update({f"sub{i}": s["text"], f"sub{i}_pos": s["position"],
                                             f"sub{i}_start": s["start"], f"sub{i}_end": s["end"]})
            else:
                meta["captions"][channel] = new_text.strip()
            self.app.save_meta(meta)
        if channel == "subs":  # the video itself has to be made again
            threading.Thread(target=self.rebuild_video, args=(chat_id, pid), daemon=True, name="build-post").start()
            return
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
        if action == "pov":  # choosing the top subtitle (the post isn't created yet)
            pending = self.waiting_pov.get(chat_id)
            if not pending:
                return self.say(chat_id, "⚠️ הבחירה הזאת כבר לא פעילה")
            if rest == "own":
                return self.say(chat_id, "✏️ שלח לי את הכתובית העליונה, למשל: <code>POV: מצאתי את המוצר הכי שווה 😍</code>")
            if rest == "none":
                return self.choose_pov(chat_id, None)
            options = pending["options"]
            return self.choose_pov(chat_id, options[int(rest) - 1] if rest.isdigit() and 0 < int(rest) <= len(options) else None)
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
        elif action == "eds":
            current = format_subs(self.app.load_meta(pid)["form"])
            self.waiting_edit[chat_id] = {"pid": pid, "channel": "subs"}
            self.call("sendMessage", data={"chat_id": chat_id, "text": current or "(אין כתוביות)"})
            self.say(chat_id, "✏️ אלה הכתוביות הנוכחיות, שורה לכל כתובית. העתק, תקן ושלח את כולן מחדש.\n"
                              "דוגמה: <code>המוצר שכולם קונים | למעלה 0-3</code>\n"
                              "לשלוח <code>ללא</code> = בלי כתוביות. /cancel לביטול")
        elif action == "edl":
            current = self.app.load_meta(pid)["captions"].get("linktree", "")
            self.waiting_edit[chat_id] = {"pid": pid, "channel": "linktree"}
            self.call("sendMessage", data={"chat_id": chat_id, "text": current or "(ריק)"})
            self.say(chat_id, "✏️ זו כותרת הלינקטרי הנוכחית. שלח את הנוסח החדש. /cancel לביטול")
        elif action == "opn":
            meta = self.app.load_meta(pid)
            if hasattr(self.app, "on_preview_sent") and not meta.get("video_file_id") and meta.get("source_video"):
                # the preview never reached Telegram, so there is no video to publish yet: make it again
                threading.Thread(target=self.rebuild_video, args=(chat_id, pid), daemon=True, name="build-post").start()
            else:
                self.send_actions(chat_id, meta)
        elif action == "rew":
            threading.Thread(target=self.rewrite, args=(chat_id, pid), daemon=True, name="build-post").start()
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
            self.waiting_time[chat_id] = pid  # keep waiting for a corrected time
            return self.say(chat_id, f"⚠️ {fmt_time(at)} כבר עבר. שלח שעה אחרת (/cancel לביטול)")
        meta = self.app.schedule_post(pid, at)
        when = "עכשיו" if at <= datetime.now(TZ) + timedelta(minutes=1) else fmt_time(at)
        import publish
        lt = publish.html.escape(meta["captions"].get("linktree", ""))
        sid = self.short_id(pid)
        self.say(chat_id, f"✅ יתפרסם {when}: אינסטגרם + טלגרם, ותקבל כאן את הפוסט לוואטסאפ.\n"
                          f"אעדכן אותך כשכל ערוץ עולה." + ("\nאפשר לערוך עד שהוא עולה (גם דרך /posts)."
                                                          if when != "עכשיו" else ""),
                 [[{"text": "✏️ עריכה", "callback_data": f"opn:{sid}"},
                   {"text": "🛑 בטל תזמון", "callback_data": f"unsch:{sid}"}]] if when != "עכשיו" else None)
        self.say(chat_id, f"🌳 ללינקטרי:\n<b>כותרת:</b> {lt}\n<b>קישור:</b> {meta['form'].get('link', '')}\n\n"
                          f"פתח את Linktree ← Add ← הדבק")

    def list_scheduled(self, chat_id: str):
        """Posts not yet published: scheduled ones and drafts waiting for a decision. Each opens its menu."""
        rows, lines = [], []
        for name in sorted(self.app.list_post_ids(), reverse=True):
            try:
                meta = self.app.load_meta(name)
            except Exception:  # noqa: BLE001
                continue
            statuses = [j.get("status") for j in meta["jobs"].values()]
            if statuses and all(s in ("done", "running") for s in statuses):
                continue  # already out
            at = self.scheduled_at(meta)
            title = meta["form"].get("name", name)[:30]
            when = fmt_time(at) if at else ("⚠️ נכשל" if "error" in statuses else "טיוטה")
            lines.append(f"• {title} – {when}")
            rows.append([{"text": f"✏️ {title} ({when})", "callback_data": f"opn:{self.short_id(name)}"}])
            if len(rows) >= 10:
                break
        if not rows:
            return self.say(chat_id, "אין פוסטים שממתינים לפרסום")
        self.say(chat_id, "📅 ממתינים לפרסום (לחץ לעריכה):\n" + "\n".join(lines), rows)
