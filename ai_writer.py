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
    "בלי הבטחות שלא מופיעות בנתוני המוצר, בלי מרכאות מיותרות ובלי האשטגים. "
    "עונה ב-JSON בלבד."
)

INSTRUCTIONS = """נתוני המוצר:
{data}

כתוב טקסט לפוסט. החזר JSON בדיוק במבנה הזה:
{{
  "name": "שם קצר וברור למוצר, 2 עד 5 מילים",
  "hook": "שורת מחץ אחת שמושכת לקרוא, עד 60 תווים, שמתחילה באימוג'י אחד מתאים",
  "benefits": ["יתרון או פיצ'ר", "יתרון או פיצ'ר", "יתרון או פיצ'ר"],
  "description": "משפט אחד קצר שמסביר למה זה שווה או למי זה מתאים, עד 90 תווים, עם אימוג'י אחד בסוף"
}}
דגשים: בדיוק 3 יתרונות, כל אחד עד 45 תווים, בלי אימוג'י ובלי סימן בתחילתו (יתווסף אוטומטית).
דוגמה לסגנון של שורת מחץ: "🔥 המטען שכולם מדברים עליו" / "😍 הגאדג'ט שיחסוך לכם זמן במטבח"."""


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


def write(info: dict, key: str | None = None, timeout: float = 40) -> dict | None:
    """info: product fields (title, title_en, category). Returns {name, hook, benefits, description} or None."""
    key = (key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key or not info.get("title"):
        return None
    model = pick_model(key)
    if not model:
        return None
    data = "\n".join(f"{label}: {info[k]}" for k, label in
                     (("title", "כותרת (בתרגום מכונה)"), ("title_en", "כותרת באנגלית"), ("category", "קטגוריה"))
                     if info.get(k))
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": INSTRUCTIONS.format(data=data)}]}],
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
    if not result["hook"] or len(benefits) < 2:
        print(f"[ai] unusable answer: {out}", flush=True)
        return None
    return result
