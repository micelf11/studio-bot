"""Cloud runner for GitHub Actions: the Telegram bot + the publishing scheduler, without a PC.

Each workflow run works for RUN_MINUTES (default 50), then exits; the next scheduled run takes over.
State (paired phone, Telegram offset, posts and their schedules) lives in state/state.json, committed
back to the repository. Finished videos are not stored here: the copy Telegram keeps of the preview
(its file_id) is re-used for the channel post and downloaded again for Instagram.

Secrets come from environment variables (GitHub Actions secrets); public settings from cloud_config.json.
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import autotext  # noqa: E402,F401  (used through aliexpress.process_url)
import bot  # noqa: E402
import instagram  # noqa: E402
import publish  # noqa: E402
import video  # noqa: E402

STATE_PATH = os.path.join(ROOT, "state", "state.json")
CONFIG_PATH = os.path.join(ROOT, "cloud_config.json")
OUTPUTS = tempfile.mkdtemp(prefix="studio-")  # this run's work folder (videos being made)
CHANNELS = ("instagram", "telegram", "whatsapp")
LABELS = {"instagram": "אינסטגרם", "telegram": "טלגרם", "whatsapp": "וואטסאפ"}
KEEP_DAYS = 30
_meta_lock = threading.RLock()
_dirty = threading.Event()


# ---------------------------------------------------------------- state + config
def _load_state() -> dict:
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"owner_chat_id": "", "offset": 0, "posts": {}}


STATE = _load_state()


def save_state() -> None:
    with _meta_lock:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(STATE_PATH + ".tmp", "w", encoding="utf-8") as f:
            json.dump(STATE, f, ensure_ascii=False, indent=1)
        os.replace(STATE_PATH + ".tmp", STATE_PATH)
    _dirty.set()


def env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["telegram"] = {"bot_token": env("TELEGRAM_BOT_TOKEN"), "chat_id": env("TELEGRAM_CHAT_ID"),
                       "owner_chat_id": STATE.get("owner_chat_id") or env("TELEGRAM_OWNER_ID"),
                       "pair_code": "" if STATE.get("owner_chat_id") else env("PAIR_CODE")}
    cfg["aliexpress"] = {**cfg.get("aliexpress", {}), "app_key": env("ALI_APP_KEY"),
                         "app_secret": env("ALI_APP_SECRET"), "tracking_id": env("ALI_TRACKING_ID")}
    cfg["instagram"] = {"ig_user_id": env("IG_USER_ID"), "access_token": env("IG_ACCESS_TOKEN"),
                        "graph_version": env("IG_GRAPH_VERSION") or "v24.0"}
    return cfg


def save_config(cfg: dict) -> None:
    """Only the pairing result is persisted (everything else is read-only in the cloud)."""
    owner = cfg.get("telegram", {}).get("owner_chat_id")
    if owner and owner != STATE.get("owner_chat_id"):
        STATE["owner_chat_id"] = owner
        save_state()


def make_captions(cfg: dict, form: dict) -> dict:
    values = publish.build_values({**form, "keyword": form.get("keyword") or cfg["keyword"]}, cfg["bullet"])
    return {k: publish.fill_template(t, values) for k, t in cfg["templates"].items()}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- the "app" interface used by bot.py
def list_post_ids() -> list[str]:
    return list(STATE["posts"])


def load_meta(post_id: str) -> dict:
    if post_id not in STATE["posts"]:
        raise FileNotFoundError(post_id)
    return copy.deepcopy(STATE["posts"][post_id])


def save_meta(meta: dict) -> None:
    with _meta_lock:
        STATE["posts"][meta["id"]] = copy.deepcopy(meta)
    save_state()


def delete_post(post_id: str) -> None:
    with _meta_lock:
        STATE["posts"].pop(post_id, None)
    save_state()


def post_dir(post_id: str) -> str:
    return os.path.join(OUTPUTS, post_id)


def create_post_from(save_video, ext: str, form: dict, source: str = "telegram") -> dict:
    cfg = load_config()
    post_id = f"{datetime.now(bot.TZ):%Y%m%d-%H%M%S}"
    folder = post_dir(post_id)
    os.makedirs(folder)
    src = os.path.join(folder, "original" + ext)
    subs = [{"text": form.get(f"sub{i}", ""), "position": form.get(f"sub{i}_pos", "top"),
             "start": form.get(f"sub{i}_start", ""), "end": form.get(f"sub{i}_end", "")} for i in range(1, 5)]
    save_video(src)
    final = os.path.join(folder, "final.mp4")
    video.burn_subtitles(src, final, subs, cfg["subtitle_style"], cfg)
    video.shrink_to(final, 19 * 1024 * 1024, cfg)  # the bot can only download files up to 20MB later
    meta = {"id": post_id, "created": iso(utcnow()), "form": form, "source": source,
            "captions": make_captions(cfg, form), "jobs": {}, "published": {}, "video_file_id": ""}
    save_meta(meta)
    return meta


def reburn_post(post_id: str, save_video, ext: str) -> dict:
    """Make the video again from the raw clip (after the subtitles were edited)."""
    cfg, meta = load_config(), load_meta(post_id)
    folder = post_dir(post_id)
    os.makedirs(folder, exist_ok=True)
    src, final = os.path.join(folder, "original" + ext), os.path.join(folder, "final.mp4")
    form = meta["form"]
    subs = [{"text": form.get(f"sub{i}", ""), "position": form.get(f"sub{i}_pos", "top"),
             "start": form.get(f"sub{i}_start", ""), "end": form.get(f"sub{i}_end", "")} for i in range(1, 5)]
    save_video(src)
    video.burn_subtitles(src, final, subs, cfg["subtitle_style"], cfg)
    video.shrink_to(final, 19 * 1024 * 1024, cfg)
    return meta  # the new preview's file_id is stored by on_preview_sent


def ai_available() -> bool:
    return bool(env("GEMINI_API_KEY"))


def ai_write(info: dict, video_path: str | None = None, want_subs: bool = False) -> dict | None:
    """Natural post text from an AI service (+ comment word and POV lines). None -> keep rule-based text."""
    if not ai_available():
        return None
    import ai_writer
    import aliexpress
    data = {"title": info.get("title"), "category": info.get("category")}
    if info.get("product_id"):  # the English title helps the model understand machine-translated Hebrew
        try:
            en = aliexpress.product_details({**load_config()["aliexpress"], "language": "EN"}, info["product_id"])
            data["title_en"] = en.get("title", "")
        except Exception:  # noqa: BLE001
            pass
    return ai_writer.write(data, video_path=video_path, want_subs=want_subs)


def on_preview_sent(post_id: str, sent_message: dict) -> None:
    file_id = (sent_message.get("video") or sent_message.get("document") or {}).get("file_id", "")
    with _meta_lock:
        meta = load_meta(post_id)
        meta["video_file_id"] = file_id
        save_meta(meta)


def schedule_post(post_id: str, at: datetime, channels=CHANNELS) -> dict:
    with _meta_lock:
        meta = load_meta(post_id)
        for ch in channels:
            if meta["jobs"].get(ch, {}).get("status") not in ("running", "done"):
                meta["jobs"][ch] = {"status": "scheduled", "at": iso(at)}
        save_meta(meta)
    return meta


# ---------------------------------------------------------------- publishing
def publish_channel(meta: dict, channel: str) -> str:
    cfg = load_config()
    tg, ig = cfg["telegram"], cfg["instagram"]
    file_id = meta.get("video_file_id")
    if not file_id:
        raise RuntimeError("הסרטון של הפוסט לא נמצא")
    caption = meta["captions"].get(channel, "")
    if channel == "telegram":
        return publish.telegram_send_video_id(tg["bot_token"], tg["chat_id"], file_id, caption)
    if channel == "whatsapp":
        publish.telegram_send_video_id(tg["bot_token"], tg["owner_chat_id"], file_id, caption)
        publish.telegram_message(tg["bot_token"], tg["owner_chat_id"],
                                 "⬆️ הפוסט לוואטסאפ מוכן. לחץ לחיצה ארוכה על הסרטון ← העבר ← וואטסאפ")
        return ""
    if channel == "instagram":
        path = os.path.join(tempfile.mkdtemp(), "reel.mp4")
        publish.telegram_download(tg["bot_token"], file_id, path)
        return instagram.publish_reel(ig["ig_user_id"], ig["access_token"], path, caption,
                                      ig["graph_version"]).get("permalink", "")
    raise RuntimeError(f"ערוץ לא מוכר: {channel}")


def notify(text: str) -> None:
    tg = load_config()["telegram"]
    if tg["bot_token"] and tg["owner_chat_id"]:
        try:
            publish.telegram_message(tg["bot_token"], tg["owner_chat_id"], text)
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def run_due_jobs() -> None:
    now = utcnow()
    for pid in list_post_ids():
        meta = load_meta(pid)
        for ch, job in meta["jobs"].items():
            if job.get("status") != "scheduled" or parse_iso(job["at"]) > now:
                continue
            with _meta_lock:
                m = load_meta(pid)
                m["jobs"][ch]["status"] = "running"
                save_meta(m)
            try:
                url = publish_channel(m, ch)
                result = {"status": "done", "done_at": iso(utcnow()), "url": url, "error": ""}
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                result = {"status": "error", "error": str(e), "failed_at": iso(utcnow())}
            with _meta_lock:
                m = load_meta(pid)
                m["jobs"][ch].update(result)
                save_meta(m)
            name = m["form"].get("name", pid)
            if result["status"] == "error":
                notify(f"⚠️ הפרסום ב{LABELS[ch]} נכשל\nפוסט: {name}\nשגיאה: {result['error']}")
            elif ch != "whatsapp":
                notify(f"✅ עלה ל{LABELS[ch]}: {name}" + (f"\n{url}" if url else ""))


def recover_and_prune() -> None:
    """A run killed mid-publish leaves 'running' jobs: mark them failed. Drop finished posts after KEEP_DAYS."""
    cutoff = utcnow() - timedelta(days=KEEP_DAYS)
    for pid in list_post_ids():
        meta = load_meta(pid)
        changed = False
        for job in meta["jobs"].values():
            if job.get("status") == "running":
                job.update(status="error", error="הריצה נקטעה באמצע הפרסום. שלח /posts ונסה שוב")
                changed = True
        if changed:
            save_meta(meta)
        pending = any(j.get("status") == "scheduled" for j in meta["jobs"].values())
        if not pending and parse_iso(meta["created"]) < cutoff:
            delete_post(pid)


# ---------------------------------------------------------------- git persistence
def git_commit(message: str) -> None:
    if not os.environ.get("GITHUB_ACTIONS") or not _dirty.is_set():
        return
    _dirty.clear()
    try:
        subprocess.run(["git", "add", "state/state.json"], cwd=ROOT, check=True)
        if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode == 0:
            return
        subprocess.run(["git", "-c", "user.name=studio-bot", "-c", "user.email=studio-bot@users.noreply.github.com",
                        "commit", "-q", "-m", message], cwd=ROOT, check=True)
        subprocess.run(["git", "pull", "-q", "--rebase"], cwd=ROOT, check=False)  # in case you edited the repo
        subprocess.run(["git", "push", "-q"], cwd=ROOT, check=True)
    except subprocess.CalledProcessError:
        traceback.print_exc()
        _dirty.set()


# ---------------------------------------------------------------- main loop
class CloudBot(bot.StudioBot):
    def __init__(self, app_module):
        super().__init__(app_module)
        self.offset = STATE.get("offset", 0)
        # half-finished conversations survive the switch to the next run (they live in the saved state)
        self.drafts = STATE.setdefault("drafts", {})
        self.waiting_time = STATE.setdefault("waiting_time", {})
        self.waiting_edit = STATE.setdefault("waiting_edit", {})
        self.waiting_pov = STATE.setdefault("waiting_pov", {})

    def handle(self, u: dict):
        super().handle(u)
        STATE["offset"] = self.offset  # persisted with the rest of the state


def main() -> None:
    minutes = float(os.environ.get("RUN_MINUTES", "50"))
    deadline = time.time() + minutes * 60
    app_module = sys.modules[__name__]
    recover_and_prune()
    b = CloudBot(app_module)
    b.call("deleteWebhook")
    last_commit = time.time()
    print(f"studio cloud runner: up to {minutes:.0f} min, {len(STATE['posts'])} posts in state", flush=True)
    while time.time() < deadline - 60:
        try:
            updates = b.call("getUpdates", timeout=40, data={
                "offset": b.offset, "timeout": 25, "allowed_updates": '["message","callback_query"]'})
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            time.sleep(5)
            updates = []
        for u in updates:
            b.offset = u["update_id"] + 1
            STATE["offset"] = b.offset
            save_state()
            try:
                b.handle(u)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        run_due_jobs()
        if _dirty.is_set() and (updates or time.time() - last_commit > 120):
            git_commit("bot state")
            last_commit = time.time()
    # wait for posts still being built in background threads, then save
    for t in threading.enumerate():
        if t.name == "build-post":
            t.join(timeout=300)
    git_commit("bot state (end of run)")
    shutil.rmtree(OUTPUTS, ignore_errors=True)


if __name__ == "__main__":
    main()
