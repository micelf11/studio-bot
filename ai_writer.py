"""Natural Hebrew post text from product data, written by an AI model on GitHub Models (free tier).

Runs in GitHub Actions with the workflow's own token (permission `models: read`); no extra account.
Any failure returns None, and the caller keeps the rule-based text from autotext.py.
"""
import json
import os
import re

import requests

ENDPOINT = "https://models.github.ai/inference/chat/completions"
MODEL = os.environ.get("AI_MODEL", "openai/gpt-4.1-mini")

SYSTEM = (
    "אתה קופירייטר ישראלי שכותב לערוץ טלגרם של דילים מאלי אקספרס. "
    "אתה כותב בעברית טבעית, קלילה ומדוברת, כמו חבר שממליץ על מוצר, ולא כמו תרגום מכונה. "
    "חוקים: בלי מחירים, בלי אחוזי הנחה, בלי מילים באנגלית אם יש מקבילה בעברית, "
    "בלי הבטחות שלא מופיעות בנתוני המוצר, בלי מרכאות מיותרות ובלי האשטגים. "
    "תמיד עונה ב-JSON בלבד."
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


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().strip('"').strip()
    return text[:limit].rstrip()


def write(info: dict, token: str | None = None, timeout: float = 40) -> dict | None:
    """info: product fields (title, title_en, category). Returns {name, hook, benefits, description} or None."""
    token = token or os.environ.get("GH_MODELS_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token or not info.get("title"):
        return None
    data = "\n".join(f"{label}: {info[key]}" for key, label in
                     (("title", "כותרת (בתרגום מכונה)"), ("title_en", "כותרת באנגלית"), ("category", "קטגוריה"))
                     if info.get(key))
    body = {
        "model": MODEL,
        "temperature": 0.8,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": INSTRUCTIONS.format(data=data)}],
    }
    raw = ""
    try:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                   "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        r = requests.post(ENDPOINT, json=body, timeout=timeout, headers=headers, allow_redirects=False)
        if r.is_redirect:  # keep it a POST (a plain redirect would turn it into a page visit)
            print(f"[ai] redirected {r.status_code} -> {r.headers.get('Location')}", flush=True)
            r = requests.post(r.headers["Location"], json=body, timeout=timeout, headers=headers)
        raw = r.text
        if r.status_code != 200:
            print(f"[ai] HTTP {r.status_code}: {raw[:300]}", flush=True)
            return None
        content = r.json()["choices"][0]["message"]["content"] or ""
        match = re.search(r"\{.*\}", content, re.S)  # tolerate ```json fences or text around the JSON
        out = json.loads(match.group(0) if match else content)
    except (requests.RequestException, KeyError, ValueError, IndexError, TypeError) as e:
        print(f"[ai] failed: {e} | raw: {raw[:300]!r}", flush=True)
        return None
    benefits = [_clean(b, 60) for b in (out.get("benefits") or []) if _clean(b, 60)]
    benefits = [re.sub(r"^[\-•✅✔️*\s]+", "", b) for b in benefits][:4]
    result = {"name": _clean(out.get("name"), 40), "hook": _clean(out.get("hook"), 80),
              "benefits": "\n".join(benefits), "description": _clean(out.get("description"), 120)}
    if not result["hook"] or len(benefits) < 2:
        print(f"[ai] unusable answer: {out}", flush=True)
        return None
    return result
