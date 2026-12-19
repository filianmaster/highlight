"""Сборка шортса: вертикальный кадр 1080x1920 + субтитры."""
import shutil
import time
from pathlib import Path

from . import config, media

FONT_FILE = Path(__file__).parent / "fonts" / "DejaVuSans-Bold.ttf"

ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},76,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,60,60,380,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ass_time(t: float) -> str:
    cs = int(round(max(t, 0) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _words_of(seg: dict) -> list:
    """Слова сегмента с таймкодами. Если их нет, равномерно распределяем по сегменту."""
    if seg.get("words"):
        return seg["words"]
    words = seg["text"].split()
    if not words:
        return []
    step = (seg["end"] - seg["start"]) / len(words)
    return [
        {"s": seg["start"] + i * step, "e": seg["start"] + (i + 1) * step, "w": w}
        for i, w in enumerate(words)
    ]


def caption_events(segments, start, end, max_words=4, max_chars=26):
    """Короткие подписи по 2-4 слова, как привычно в шортсах. Времена относительно начала фрагмента."""
    words = []
    for seg in segments:
        if seg["end"] < start or seg["start"] > end:
            continue
        for w in _words_of(seg):
            if w["e"] <= start or w["s"] >= end:
                continue
            text = w["w"].strip()
            if text:
                words.append((max(w["s"], start), min(w["e"], end), text))

    chunks, cur = [], []
    for w in words:
        if cur:
            too_long = sum(len(x[2]) + 1 for x in cur) + len(w[2]) > max_chars
            if len(cur) >= max_words or w[0] - cur[-1][1] > 0.7 or too_long:
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)

    events = []
    for i, ch in enumerate(chunks):
        a, b = ch[0][0], ch[-1][1] + 0.15
        if i + 1 < len(chunks) and chunks[i + 1][0][0] - ch[-1][1] < 0.4:
            b = chunks[i + 1][0][0]  # без мигания между близкими подписями
        text = " ".join(x[2] for x in ch).replace("\\", "").replace("{", "(").replace("}", ")")
        events.append((a - start, min(b, end) - start, text))
    return events


def write_ass(path: Path, events) -> None:
    lines = [ASS_HEAD.format(font=config.SUBTITLE_FONT)]
    for a, b, text in events:
        lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Default,,0,0,0,,{text}\n")
    path.write_text("".join(lines), encoding="utf-8")


def render_short(project_dir, source, segments, start, end, mode="blur", crop_x=0.5,
                 subtitles=True, on_progress=None) -> str:
    """Режет фрагмент и собирает вертикальный MP4. Возвращает имя файла в папке exports."""
    exp = Path(project_dir) / "exports"
    exp.mkdir(exist_ok=True)
    stamp = str(int(time.time() * 1000))
    out_name = f"short_{stamp}.mp4"
    dur = end - start

    sub = None
    if subtitles:
        events = caption_events(segments, start, end)
        if events:
            ass_name = f"short_{stamp}.ass"
            write_ass(exp / ass_name, events)
            sub = f"subtitles={ass_name}"  # относительный путь: ffmpeg запускается внутри exports
            if FONT_FILE.exists():
                # свой шрифт рядом: так кириллица рисуется одинаково на Windows, Mac и Linux
                (exp / "_fonts").mkdir(exist_ok=True)
                if not (exp / "_fonts" / FONT_FILE.name).exists():
                    shutil.copyfile(FONT_FILE, exp / "_fonts" / FONT_FILE.name)
                sub += ":fontsdir=_fonts"

    if mode == "crop":
        graph = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
            f"crop=1080:1920:(in_w-1080)*{crop_x:.3f}:(in_h-1920)/2,setsar=1"
        )
    else:  # blur: оригинал по центру, размытая копия на фоне
        graph = (
            "[0:v]split=2[a][b];"
            "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            "boxblur=40:8,eq=brightness=-0.1[bg];"
            "[b]scale=1080:-2[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    graph += (f",{sub}" if sub else "") + "[vout]"

    try:
        media.run_ffmpeg(
            [
                "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(source),
                "-filter_complex", graph, "-map", "[vout]", "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out_name,
            ],
            duration=dur, on_progress=on_progress, cwd=exp,
        )
    finally:
        if sub:
            (exp / ass_name).unlink(missing_ok=True)
    return out_name
