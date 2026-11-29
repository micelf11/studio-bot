"""Burn Hebrew subtitles onto a video: render each text as a PNG (Pillow + bidi), overlay with FFmpeg."""
import glob
import json
import os
import re
import shutil
import subprocess

from PIL import Image, ImageDraw, ImageFont

try:
    from bidi import get_display  # python-bidi >= 0.5
except ImportError:  # pragma: no cover
    from bidi.algorithm import get_display

POSITIONS = {
    "top": "H*0.10",
    "middle": "(H-h)/2",
    "bottom": "H*0.80-h",
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_tool(name: str, configured: str = "") -> str:
    if configured and os.path.exists(configured):
        return configured
    found = shutil.which(name)
    if found:
        return found
    # winget installs FFmpeg here; PATH is only refreshed in new shells
    local = os.environ.get("LOCALAPPDATA", "")
    for pattern in (
        os.path.join(local, "Microsoft", "WinGet", "Links", f"{name}.exe"),
        os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", f"{name}.exe"),
    ):
        hits = glob.glob(pattern)
        if hits:
            return hits[0]
    raise FileNotFoundError(f"{name} לא נמצא. התקן FFmpeg או הגדר נתיב בהגדרות")


def video_duration(path: str, ffprobe: str) -> float:
    out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()
    return float(out or 0)


def video_size(path: str, ffprobe: str) -> tuple[int, int]:
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_tags=rotate:stream_side_data=rotation", "-of", "json", path],
        capture_output=True, text=True, check=True, creationflags=NO_WINDOW,
    ).stdout
    s = json.loads(out)["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    rot = s.get("tags", {}).get("rotate") or next(
        (d.get("rotation") for d in s.get("side_data_list", []) if "rotation" in d), 0)
    if abs(int(float(rot or 0))) in (90, 270):
        w, h = h, w
    return w, h


def _wrap(text: str, font, max_w: int, measure=None) -> list[str]:
    measure = measure or font.getlength
    lines = []
    for para in text.splitlines() or [""]:
        cur = ""
        for word in para.split():
            trial = f"{cur} {word}".strip()
            if cur and measure(get_display(trial)) > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        lines.append(cur)
    return [l for l in lines if l.strip()]


FONT_CANDIDATES = (
    r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansHebrew-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansHebrew-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


WIN_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
HEBREW_FONTS = (  # Windows fonts that include Hebrew letters
    ("arialbd.ttf", "Arial מודגש"), ("arial.ttf", "Arial"),
    ("ahronbd.ttf", "Aharoni (אהרוני)"), ("gishabd.ttf", "Gisha מודגש (גישה)"), ("gisha.ttf", "Gisha (גישה)"),
    ("segoeuib.ttf", "Segoe UI מודגש"), ("seguisb.ttf", "Segoe UI חצי-מודגש"),
    ("tahomabd.ttf", "Tahoma מודגש"), ("davidbd.ttf", "David מודגש (דוד)"), ("david.ttf", "David (דוד)"),
    ("frank.ttf", "Frank Ruehl (פרנק-רוהל)"), ("mriam.ttf", "Miriam (מרים)"), ("nrkis.ttf", "Narkisim (נרקיסים)"),
    ("rod.ttf", "Rod (רוד)"), ("levenimbd.ttf", "Levenim מודגש"), ("timesbd.ttf", "Times New Roman מודגש"),
)


def available_fonts() -> list[dict]:
    out = [{"path": os.path.join(WIN_FONTS, f), "label": label}
           for f, label in HEBREW_FONTS if os.path.exists(os.path.join(WIN_FONTS, f))]
    # custom fonts dropped into the tool's "fonts" folder (e.g. Heebo, Rubik from Google Fonts)
    own = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
    mine = []
    if os.path.isdir(own):
        for f in sorted(os.listdir(own), key=str.lower):
            if f.lower().endswith((".ttf", ".otf")):
                mine.append({"path": os.path.join(own, f), "label": os.path.splitext(f)[0] + " ⭐"})
    return mine + out


def resolve_font(configured: str = "") -> str:
    for path in (configured, *FONT_CANDIDATES):
        if path and os.path.exists(path):
            return path
    raise FileNotFoundError("לא נמצא גופן עם תמיכה בעברית. הגדר נתיב לגופן בהגדרות")


def shrink_to(path: str, max_bytes: int, cfg: dict) -> None:
    """Re-encode in place at a lower bitrate if the file is bigger than max_bytes."""
    if os.path.getsize(path) <= max_bytes:
        return
    ffmpeg = find_tool("ffmpeg", cfg.get("ffmpeg_path", ""))
    ffprobe = find_tool("ffprobe", cfg.get("ffprobe_path", ""))
    dur = float(subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                               capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip() or 60)
    kbps = max(400, int(max_bytes * 8 / 1000 / dur * 0.85) - 128)
    tmp = path + ".small.mp4"
    subprocess.run([ffmpeg, "-y", "-i", path, "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k",
                    "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp],
                   capture_output=True, check=True, creationflags=NO_WINDOW)
    os.replace(tmp, path)


def make_thumbnail(video_path: str, out_path: str, cfg: dict) -> None:
    ffmpeg = find_tool("ffmpeg", cfg.get("ffmpeg_path", ""))
    subprocess.run([ffmpeg, "-y", "-ss", "1", "-i", video_path, "-frames:v", "1", "-vf", "scale=240:-2",
                    "-q:v", "4", out_path], capture_output=True, creationflags=NO_WINDOW)
    if not os.path.exists(out_path):  # very short clip: take the first frame
        subprocess.run([ffmpeg, "-y", "-i", video_path, "-frames:v", "1", "-vf", "scale=240:-2", out_path],
                       capture_output=True, creationflags=NO_WINDOW)


def load_font(path: str, size: int):
    font = ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)
    try:  # variable fonts (Heebo, Rubik...) hold every weight: use bold for readable subtitles
        names = font.get_variation_names()
        for wanted in (b"Bold", b"SemiBold", b"ExtraBold"):
            if wanted in names:
                font.set_variation_by_name(wanted)
                break
    except (OSError, AttributeError):
        pass  # not a variable font
    return font


EMOJI_CHAR = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿]")
EMOJI_FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emoji", "NotoColorEmoji.ttf")
_emoji_cache: dict = {}


def _clean_emoji(text: str) -> str:
    """Simplify emoji to single characters: skin tones, joiners and variation marks need a text shaper we don't have."""
    text = re.sub("[\U0001F3FB-\U0001F3FF️︎]", "", text)   # 👇🏽 -> 👇
    text = re.sub("‍.", "", text)                                # 👨‍👩‍👧 -> 👨
    return text


def _emoji_image(ch: str, size: int):
    """A color emoji as an RGBA image `size` px tall (None if no emoji font / no glyph)."""
    key = (ch, size)
    if key not in _emoji_cache:
        img = None
        if os.path.exists(EMOJI_FONT):
            try:
                ef = ImageFont.truetype(EMOJI_FONT, 109)  # this bitmap font only exists at size 109
                canvas = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
                ImageDraw.Draw(canvas).text((10, 10), ch, font=ef, embedded_color=True)
                box = canvas.getbbox()
                if box:
                    glyph = canvas.crop(box)
                    img = glyph.resize((max(1, round(glyph.width * size / glyph.height)), size), Image.LANCZOS)
            except OSError:
                img = None
        _emoji_cache[key] = img
    return _emoji_cache[key]


def render_text_png(text: str, video_w: int, style: dict, out_path: str) -> str:
    font_size = max(18, int(video_w * float(style.get("size", 0.06))))
    font = load_font(resolve_font(style.get("font", "")), font_size)
    emoji_px = int(font_size * 0.95)
    text = _clean_emoji(text)
    # emoji we can't draw would show as empty boxes: drop them
    text = EMOJI_CHAR.sub(lambda m: m.group(0) if _emoji_image(m.group(0), emoji_px) else "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()

    def measure(s: str) -> float:
        total = 0.0
        for run in re.split(f"({EMOJI_CHAR.pattern})", s):
            if not run:
                continue
            total += _emoji_image(run, emoji_px).width + font_size * 0.08 if EMOJI_CHAR.fullmatch(run) \
                else font.getlength(run)
        return total

    max_w = int(video_w * 0.86)
    lines = _wrap(text, font, max_w, measure)
    visual = [get_display(l, base_dir="R") for l in lines]  # Hebrew subtitles: right-to-left even if they start in English
    asc, desc = font.getmetrics()
    line_h = int((asc + desc) * 1.15)
    pad_x, pad_y = int(font_size * 0.6), int(font_size * 0.35)
    text_w = int(max(measure(v) for v in visual))
    img_w, img_h = text_w + 2 * pad_x, line_h * len(visual) + 2 * pad_y

    img = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bg = style.get("bg", "#000000")
    alpha = int(255 * float(style.get("bg_opacity", 0.65)))
    if alpha > 0:
        rgb = tuple(int(bg.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        d.rounded_rectangle([0, 0, img_w - 1, img_h - 1], radius=int(font_size * 0.4), fill=(*rgb, alpha))
    color = style.get("color", "#FFFFFF")
    stroke = max(1, font_size // 14) if alpha < 80 else 0
    for i, v in enumerate(visual):
        x = (img_w - measure(v)) / 2
        y = pad_y + i * line_h
        for run in re.split(f"({EMOJI_CHAR.pattern})", v):
            if not run:
                continue
            if EMOJI_CHAR.fullmatch(run):
                em = _emoji_image(run, emoji_px)
                img.alpha_composite(em, (int(x + font_size * 0.04), int(y + (asc + desc - emoji_px) / 2)))
                x += em.width + font_size * 0.08
            else:
                d.text((x, y), run, font=font, fill=color, stroke_width=stroke, stroke_fill="#000000")
                x += font.getlength(run)
    img.save(out_path)
    return out_path


def _num(v) -> float | None:
    try:
        return float(str(v).strip()) if str(v).strip() else None
    except ValueError:
        return None


def enable_expr(start, end) -> str:
    """FFmpeg 'enable' expression for a subtitle shown from start to end (seconds, either optional)."""
    s, e = _num(start), _num(end)
    if s is not None and e is not None and e <= s:
        raise ValueError(f"זמן הסיום ({e}) חייב להיות אחרי זמן ההתחלה ({s})")
    if s and e is not None:
        return f":enable='between(t,{s},{e})'"
    if e is not None:
        return f":enable='lte(t,{e})'"
    if s:
        return f":enable='gte(t,{s})'"
    return ""


def burn_subtitles(src: str, dst: str, subtitles: list[dict], style: dict, cfg: dict) -> str:
    """subtitles: [{'text', 'position': 'top'|'middle'|'bottom', 'start': sec|'', 'end': sec|''}]"""
    ffmpeg = find_tool("ffmpeg", cfg.get("ffmpeg_path", ""))
    ffprobe = find_tool("ffprobe", cfg.get("ffprobe_path", ""))
    subs = [dict(s) for s in subtitles if s.get("text", "").strip()]
    w, _ = video_size(src, ffprobe)
    if any("%" in str(s.get(k, "")) for s in subs for k in ("start", "end")):
        dur = video_duration(src, ffprobe)
        for s in subs:  # "75%" -> seconds of this video
            for k in ("start", "end"):
                v = str(s.get(k, "")).strip()
                if v.endswith("%"):
                    s[k] = f"{dur * float(v[:-1]) / 100:.2f}"
    for s in subs:  # validate timings before the slow encode
        enable_expr(s.get("start"), s.get("end"))

    cmd = [ffmpeg, "-y", "-i", src]
    filters, last = [], "[0:v]"
    for i, s in enumerate(subs, start=1):
        png = os.path.join(os.path.dirname(dst), f"sub{i}.png")
        render_text_png(s["text"].strip(), w, style, png)
        cmd += ["-i", png]
        y = POSITIONS.get(s.get("position", "top"), POSITIONS["top"])
        out = f"[v{i}]"
        filters.append(f"{last}[{i}:v]overlay=(W-w)/2:{y}{enable_expr(s.get('start'), s.get('end'))}{out}")
        last = out
    if filters:
        cmd += ["-filter_complex", ";".join(filters), "-map", last]
    else:
        cmd += ["-map", "0:v"]
    cmd += ["-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst]
    p = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("FFmpeg נכשל:\n" + p.stderr[-1500:])
    return dst
