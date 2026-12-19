"""Обёртки над ffmpeg и ffprobe."""
import json
import re
import subprocess

_PROGRESS_LINE = re.compile(
    r"^(frame|fps|stream_\d+_\d+_q|bitrate|total_size|out_time\w*|dup_frames|drop_frames|speed|progress)="
)


def probe(path) -> dict:
    """Длительность и видеокодек файла."""
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, check=True,
        )
    except FileNotFoundError:
        raise RuntimeError("Не найден ffmpeg. Установи его (см. README) и перезапусти приложение.")
    except subprocess.CalledProcessError as e:
        raise RuntimeError("Не удалось прочитать видеофайл: " + (e.stderr or "").strip()[-200:])
    data = json.loads(res.stdout or "{}")
    streams = data.get("streams") or [{}]
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    return {"duration": duration, "vcodec": streams[0].get("codec_name")}


def run_ffmpeg(args, duration=None, on_progress=None, cwd=None) -> None:
    """Запускает ffmpeg и сообщает прогресс (0..1), если известна длительность результата."""
    cmd = ["ffmpeg", "-y", "-hide_banner", "-v", "error", "-nostats", "-progress", "pipe:1"] + list(args)
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", cwd=cwd,
        )
    except FileNotFoundError:
        raise RuntimeError("Не найден ffmpeg. Установи его (см. README) и перезапусти приложение.")
    tail = []
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        if line.startswith(("out_time_us=", "out_time_ms=")):
            # оба значения у ffmpeg в микросекундах
            try:
                us = int(line.split("=", 1)[1])
            except ValueError:
                continue
            if duration and on_progress and us > 0:
                on_progress(min(us / 1e6 / duration, 1.0))
        elif _PROGRESS_LINE.match(line):
            continue
        else:
            tail = (tail + [line])[-10:]
    code = proc.wait()
    if code != 0:
        raise RuntimeError("Ошибка ffmpeg: " + " | ".join(tail[-4:]))
