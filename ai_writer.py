"""Natural Hebrew post text from product data, written by Google Gemini (free tier).

Needs a Gemini API key (aistudio.google.com -> Get API key). The model is picked automatically
from the models the key can use (a free "flash-lite" model first). Any failure returns None, and
the caller keeps the rule-based text from autotext.py.
"""
import json
import os
import re
import time

import requests

API = "https://generativelanguage.googleapis.com/v1beta"
_model_cache: dict[str, str] = {}

SYSTEM = (
    "אתה קופירייטר ישראלי שכותב לערוץ טלגרם של דילים מאלי אקספרס. "
    "אתה כותב בעברית טבעית, קלילה ומדוברת, כמו חבר שממליץ על מוצר, ולא כמו תרגום מכונה. "
    "חוקים: בלי מחירים, בלי אחוזי הנחה, בלי מילים באנגלית אם יש מקבילה בעברית, "
    "בלי הבטחות שלא מופיעות בנתוני המוצר, בלי מרכאות מיותרות, ובלי האשטגים חוץ משדה hashtags. "
    "עונה ב-JSON בלבד."
)

INSTRUCTIONS = """נתוני המוצר:
{data}

כתוב טקסט לפוסט. החזר JSON בדיוק במבנה הזה:
{{
  "name": "שם קצר וברור למוצר, 2 עד 5 מילים",
  "hook": "שורת מחץ אחת שמושכת לקרוא, עד 60 תווים, שמתחילה באימוג'י אחד מתאים",
  "benefits": ["יתרון או פיצ'ר", "יתרון או פיצ'ר", "יתרון או פיצ'ר"],
  "description": "משפט אחד קצר שמסביר למה זה שווה או למי זה מתאים, עד 90 תווים, עם אימוג'י אחד בסוף",
  "ig_lines": ["שורה מעניינת על המוצר", "שורה מעניינת נוספת"],
  "hashtags": ["האשטאג", "האשטאג", "האשטאג"]
}}
ig_lines: בדיוק 2 שורות קצרות לאינסטגרם (עד 70 תווים כל אחת) שמסקרנות לגבי המוצר: מה מיוחד בו או איזו בעיה הוא פותר,
כל אחת מסתיימת באימוג'י מתאים, ושונות מהיתרונות ומשורת המחץ.
hashtags: בדיוק 3 האשטגים בעברית שקשורים ישירות לסוג המוצר ונמצאים בשימוש רחב באינסטגרם
(למשל לכלי מטבח: מטבח, כלימטבח, גאדגטיםלמטבח), בלי סימן # ובלי רווחים. לא אליאקספרס.
דגשים: בדיוק 3 יתרונות, כל אחד עד 45 תווים, בלי אימוג'י ובלי סימן בתחילתו (יתווסף אוטומטית).
שורת המחץ חייבת להיות ספציפית למוצר הזה (להזכיר מה הוא עושה או את הבעיה שהוא פותר), לא משפט כללי.
לסגנון בלבד, אסור להעתיק: "🔥 המטען שכולם מדברים עליו"."""


def _clean(text, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().strip('"').strip()
    return text[:limit].rstrip()


def pick_model(key: str) -> str | None:
    """The newest free light model this key can call (names change often, so ask Google)."""
    if key in _model_cache:
        return _model_cache[key]
    try:
        r = requests.get(f"{API}/models", headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=20)
        if r.status_code != 200:
            print(f"[ai] model list HTTP {r.status_code}: {r.text[:200]}", flush=True)
            return None
        models = [m for m in r.json().get("models", [])
                  if "generateContent" in m.get("supportedGenerationMethods", [])]
    except (requests.RequestException, ValueError) as e:
        print(f"[ai] model list failed: {e}", flush=True)
        return None

    def version(name: str) -> tuple:
        nums = re.findall(r"(\d+)(?:\.(\d+))?", name.split("/")[-1])
        return tuple(int(a) * 100 + int(b or 0) for a, b in nums[:1]) or (0,)

    def usable(name: str) -> bool:  # skip previews/experiments/special-purpose models
        return not re.search(r"preview|exp|image|tts|audio|live|embedding|thinking|vision|lm|robotics", name)

    names = [m["name"] for m in models if usable(m["name"])]
    for family in ("flash-lite", "flash"):
        choices = sorted((n for n in names if family in n and (family == "flash-lite" or "lite" not in n)),
                         key=version, reverse=True)
        if choices:
            _model_cache[key] = choices[0]
            print(f"[ai] using {choices[0]}", flush=True)
            return choices[0]
    print(f"[ai] no suitable model among {names[:10]}", flush=True)
    return None


SUBS_INSTRUCTIONS = """

בנוסף, {seen}הוסף ל-JSON גם:
  "pain": "במשפט אחד: איזו בעיה, טרחה או תסכול יומיומי המוצר הזה פותר",
  "keyword": "מילה אחת בעברית שקשורה למוצר, קלה להקלדה בתגובה (למשל: שום, סלט, מטען)",
  "pov": ["POV: ...", "POV: ...", "POV: ...", "POV: ...", "POV: ..."]
חמש כתוביות POV לסרטון. קודם תבין מה המוצר ומה הכאב שהוא פותר, ורק מתוך זה תכתוב.
כל כתובית מתארת רגע אמיתי מנקודת המבט של מי שסבל מהבעיה הזו ועכשיו יש לו את המוצר
(למשל למתז שמן: "POV: גיליתי איך לא להטביע את הסלט בשמן 🥗"), או את רגע התסכול לפניו.
אסור משפטים כלליים שמתאימים לכל מוצר. כל אחת מזווית אחרת של אותו כאב.
כל אחת מתחילה ב-"POV: ", עד 40 תווים אחרי זה, בעברית מדוברת, ומסתיימת באימוג'י אחד מתאים. בלי מרכאות."""

MAX_INLINE_VIDEO = 15 * 1024 * 1024  # Gemini takes inline media up to ~20MB per request


def write(info: dict, key: str | None = None, timeout: float = 90, video_path: str | None = None,
          want_subs: bool = False) -> dict | None:
    """info: product fields (title, title_en, category).

    Returns {name, hook, benefits, description} (+ keyword and pov: [5 lines] when want_subs) or None.
    With video_path, the model also watches the clip, so the POV lines match what is on screen."""
    key = (key or os.environ.get("GEMINI_API_KEY") or "").strip()
    has_video = bool(video_path and os.path.exists(video_path))
    if not key or not (info.get("title") or info.get("title_en") or has_video):
        return None
    model = pick_model(key)
    if not model:
        return None
    data = "\n".join(f"{label}: {info[k]}" for k, label in
                     (("title", "כותרת (בתרגום מכונה)"), ("title_en", "כותרת באנגלית"), ("category", "קטגוריה"))
                     if info.get(k))
    parts = []
    with_video = bool(video_path and os.path.exists(video_path) and os.path.getsize(video_path) <= MAX_INLINE_VIDEO)
    if with_video:
        import base64
        with open(video_path, "rb") as f:
            parts.append({"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(f.read()).decode()}})
    if not data and not with_video:
        return None
    if not data:  # the product lookup failed: the clip is all we have
        data = "אין נתונים מהחנות. זהה את המוצר מתוך הסרטון המצורף וכתוב עליו."
    prompt = INSTRUCTIONS.format(data=data)
    if want_subs:
        prompt += SUBS_INSTRUCTIONS.format(seen="אחרי שצפית בסרטון המצורף, " if with_video else "")
    parts.append({"text": prompt})
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.9, "responseMimeType": "application/json"},
    }
    raw = ""
    try:
        for attempt in range(4):  # the free tier is sometimes briefly "busy" (503) or rate limited (429)
            r = requests.post(f"{API}/{model}:generateContent", json=body, timeout=timeout,
                              headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            if r.status_code not in (429, 500, 503) or attempt == 3:
                break
            print(f"[ai] busy ({r.status_code}), retrying", flush=True)
            time.sleep(3 * (attempt + 1))
        raw = r.text
        if r.status_code != 200:
            print(f"[ai] HTTP {r.status_code}: {raw[:300]}", flush=True)
            if r.status_code == 404:
                _model_cache.pop(key, None)  # model retired: pick again next time
            return None
        content = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
        match = re.search(r"\{.*\}", content, re.S)
        out = json.loads(match.group(0) if match else content)
    except (requests.RequestException, KeyError, ValueError, IndexError, TypeError) as e:
        print(f"[ai] failed: {e} | raw: {raw[:300]!r}", flush=True)
        return None
    benefits = [re.sub(r"^[\-•✅✔️*\s]+", "", _clean(b, 60)) for b in (out.get("benefits") or [])]
    benefits = [b for b in benefits if b][:4]
    result = {"name": _clean(out.get("name"), 40), "hook": _clean(out.get("hook"), 80),
              "benefits": "\n".join(benefits), "description": _clean(out.get("description"), 120)}
    lines = [_clean(x, 90) for x in (out.get("ig_lines") or []) if _clean(x, 90)]
    result["ig_text"] = "\n".join(lines[:2])
    tags = []
    for t in out.get("hashtags") or []:
        t = re.sub(r"[^\w]", "", str(t))[:30]
        if t and t not in tags and t not in ("אליאקספרס", "aliexpress", "מציאותמעליאקספרס"):
            tags.append(t)
    result["hashtags"] = " ".join("#" + t for t in tags[:3])
    if not result["hook"] or len(benefits) < 2:
        print(f"[ai] unusable answer: {out}", flush=True)
        return None
    if want_subs:
        words = str(out.get("keyword") or "").replace('"', " ").split()
        result["keyword"] = re.sub(r"[^\w-]", "", words[0])[:20] if words else ""
        povs = []
        for p in out.get("pov") or []:
            p = _clean(p, 60)
            if p and not p.upper().startswith("POV"):
                p = "POV: " + p
            if p and p not in povs:
                povs.append(p)
        result["pov"] = povs[:5]
    return result
