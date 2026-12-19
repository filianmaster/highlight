"""Обработка записи: скачать → подготовить звук → расшифровать → найти моменты."""
import json
import logging
import time
from pathlib import Path

from . import config, media, moments, store

log = logging.getLogger(__name__)


def _throttled(pid):
    """Колбэк прогресса, который пишет в project.json не чаще раза в секунду."""
    last = [0.0]

    def cb(frac: float):
        now = time.monotonic()
        if now - last[0] < 1.0 and frac < 0.999:
            return
        last[0] = now
        store.update(pid, progress=round(min(max(frac, 0.0), 1.0), 3))

    return cb


def _stage(pid, status, label):
    store.update(pid, status=status, stage_label=label, progress=0.0)


def run(pid: str, url: str | None = None) -> None:
    """Точка входа для фонового потока."""
    try:
        d = store.project_dir(pid)
        if url:
            src = _download(pid, url)
        else:
            src = d / store.load(pid)["source"]

        info = media.probe(src)
        if info["duration"] < 5:
            raise RuntimeError("Видео слишком короткое или не читается")
        store.update(pid, source=src.name, duration=info["duration"])

        _prepare(pid, src, info)
        segments = _transcribe(pid, d / "audio.wav", info["duration"])
        _analyze(pid, d / "audio.wav", segments, info["duration"])
    except Exception as e:  # noqa: BLE001 - любая ошибка должна дойти до интерфейса
        log.exception("Ошибка обработки проекта %s", pid)
        store.update(pid, status="error", error=str(e)[:400])


# ---------------------------------------------------------------- шаги

def _download(pid: str, url: str) -> Path:
    import yt_dlp

    d = store.project_dir(pid)
    _stage(pid, "downloading", "Скачиваю запись по ссылке")
    cb = _throttled(pid)

    def hook(h):
        if h.get("status") == "downloading":
            total = h.get("total_bytes") or h.get("total_bytes_estimate")
            if total:
                cb(h.get("downloaded_bytes", 0) / total)

    opts = {
        "outtmpl": str(d / "source.%(ext)s"),
        "format": "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "progress_hooks": [hook],
        "quiet": True,
        "no_warnings": True,
        "retries": 5,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Не удалось скачать по ссылке: {str(e)[-250:]}")

    files = [f for f in d.glob("source.*") if f.suffix not in (".part", ".ytdl")]
    if not files:
        raise RuntimeError("Скачивание завершилось, но файл не найден")
    src = max(files, key=lambda f: f.stat().st_size)
    store.update(pid, title=(info or {}).get("title") or src.stem, source=src.name)
    return src


def _prepare(pid: str, src: Path, info: dict) -> None:
    d = store.project_dir(pid)
    _stage(pid, "preparing", "Готовлю звук")
    media.run_ffmpeg(
        ["-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "audio.wav"],
        duration=info["duration"], on_progress=_throttled(pid), cwd=d,
    )

    # Браузер не умеет играть любые форматы (mkv, flv, hevc), для них делаем лёгкую копию для просмотра
    ext = src.suffix.lower()
    playable = (ext in (".mp4", ".m4v", ".mov") and info["vcodec"] == "h264") or ext == ".webm"
    if not playable and info["vcodec"]:
        _stage(pid, "preparing", "Делаю копию для просмотра в браузере")
        media.run_ffmpeg(
            ["-i", str(src), "-vf", "scale=-2:480", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
             "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "preview.mp4"],
            duration=info["duration"], on_progress=_throttled(pid), cwd=d,
        )
        store.update(pid, preview="preview.mp4")


def _transcribe(pid: str, audio: Path, duration: float) -> list:
    from faster_whisper import WhisperModel

    d = store.project_dir(pid)
    _stage(pid, "transcribing", "Загружаю модель Whisper (в первый раз это несколько минут)")
    model = WhisperModel(config.WHISPER_MODEL, device=config.WHISPER_DEVICE, compute_type=config.WHISPER_COMPUTE)
    store.update(pid, stage_label="Расшифровываю речь")
    seg_iter, info = model.transcribe(
        str(audio),
        language=config.WHISPER_LANGUAGE,
        vad_filter=True,
        word_timestamps=True,
        beam_size=1,
        condition_on_previous_text=False,  # меньше зацикливаний на длинных записях
    )
    cb = _throttled(pid)
    segments = []
    for seg in seg_iter:
        text = seg.text.strip()
        if not text:
            continue
        words = [
            {"s": round(w.start, 2), "e": round(w.end, 2), "w": w.word}
            for w in (seg.words or [])
        ]
        segments.append({"start": round(seg.start, 2), "end": round(seg.end, 2), "text": text, "words": words})
        cb(seg.end / duration)

    (d / "transcript.json").write_text(
        json.dumps({"language": getattr(info, "language", None), "segments": segments}, ensure_ascii=False),
        encoding="utf-8",
    )
    return segments


def _analyze(pid: str, audio: Path, segments: list, duration: float) -> None:
    _stage(pid, "analyzing", "Ищу смешные моменты")
    loud_db = moments.loudness_curve(audio)
    curve, loud = moments.score_curve(duration, loud_db, segments)

    mode, note = "heuristic", None
    found = None
    if config.ANTHROPIC_API_KEY:
        try:
            found = moments.claude_moments(
                segments, loud, curve, duration, config.MAX_MOMENTS, on_progress=_throttled(pid)
            )
            mode = "claude"
        except Exception as e:  # noqa: BLE001
            log.warning("Claude недоступен, использую эвристику: %s", e)
            note = f"Claude не сработал ({str(e)[:120]}), моменты найдены по громкости и словам."
    if found is None:
        found = moments.heuristic_moments(duration, curve, loud, segments, config.MAX_MOMENTS)

    # wav нужен только для анализа, он большой
    try:
        audio.unlink()
    except OSError:
        pass

    store.update(
        pid,
        moments=found,
        heat=moments.downsample(curve),
        analysis={"mode": mode, "note": note},
        status="ready",
        stage_label="Готово",
        progress=1.0,
    )
