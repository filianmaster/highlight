"""Запуск Хайлайта как обычной программы.

Это точка входа для Highlight.exe. Работает и без сборки: `python launcher.py`.
Ключ --selftest нужен сборке на GitHub, чтобы проверить exe до того, как ты его скачаешь.
"""
import multiprocessing
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path


def _utf8_console() -> None:
    # В консоли Windows и в логах сборки русский текст иначе ломается
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _free_port(start: int = 8000, tries: int = 20) -> int:
    for port in range(start, start + tries):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("Не нашёл свободный порт. Закрой другие копии Хайлайта и запусти заново.")


def _open_browser_when_ready(port: int) -> None:
    url = f"http://127.0.0.1:{port}/"
    for _ in range(120):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.5)
    else:
        return
    if not os.getenv("HIGHLIGHT_NO_BROWSER"):
        webbrowser.open(url)


def selftest(with_whisper: bool) -> None:
    """Проверка собранной программы: все библиотеки на месте, ffmpeg и субтитры работают."""
    import importlib
    import tempfile

    for name in ("numpy", "fastapi", "uvicorn", "yt_dlp", "anthropic", "av", "onnxruntime", "ctranslate2", "faster_whisper"):
        importlib.import_module(name)
        print("ok: импорт", name, flush=True)

    from app import config, export, media  # noqa: F401  (config задаёт HF_HOME до загрузки моделей)

    import faster_whisper

    models = list((Path(faster_whisper.__file__).parent / "assets").glob("*.onnx"))
    if not models:
        raise RuntimeError("Нет файла модели VAD внутри faster_whisper/assets")
    print("ok: VAD-модель", models[0].name, flush=True)

    work = Path(tempfile.mkdtemp())
    src = work / "test.mp4"
    media.run_ffmpeg([
        "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src),
    ])
    segments = [{
        "start": 0.5, "end": 4.0, "text": "Проверка субтитров",
        "words": [{"s": 0.5, "e": 2.0, "w": " Проверка"}, {"s": 2.0, "e": 4.0, "w": " субтитров"}],
    }]
    for mode in ("blur", "crop"):
        name = export.render_short(work, src, segments, 0.0, 5.0, mode=mode, subtitles=True)
        info = media.probe(work / "exports" / name)
        if info["duration"] < 4:
            raise RuntimeError(f"Шортс в режиме {mode} получился слишком коротким")
        print("ok: шортс", mode, flush=True)

    if with_whisper:
        import numpy as np
        from faster_whisper import WhisperModel

        model = WhisperModel("tiny", device="cpu", compute_type="int8")
        audio = (np.random.RandomState(0).randn(16000 * 5) * 0.05).astype("float32")
        list(model.transcribe(audio, vad_filter=False, beam_size=1)[0])
        print("ok: расшифровка (декодер)", flush=True)
        list(model.transcribe(audio, vad_filter=True, beam_size=1)[0])
        print("ok: расшифровка (VAD)", flush=True)
    print("SELFTEST OK", flush=True)


def main() -> None:
    multiprocessing.freeze_support()
    _utf8_console()

    # ffmpeg лежит рядом с программой (в папке ffmpeg), добавляем её в PATH
    ffmpeg_dir = _app_dir() / "ffmpeg"
    if ffmpeg_dir.exists():
        os.environ["PATH"] = str(ffmpeg_dir) + os.pathsep + os.environ.get("PATH", "")

    if "--selftest" in sys.argv:
        selftest(with_whisper="--with-whisper" in sys.argv)
        return

    import uvicorn

    from app.main import app

    port = _free_port()
    print("=" * 60)
    print(f" Хайлайт запущен: http://127.0.0.1:{port}")
    print(" Браузер откроется сам. Это окно не закрывай, пока работаешь.")
    print(" Чтобы выйти, закрой это окно.")
    print("=" * 60, flush=True)
    threading.Thread(target=_open_browser_when_ready, args=(port,), daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        if sys.stdin and sys.stdin.isatty():
            input("\nПроизошла ошибка. Нажми Enter, чтобы закрыть окно...")
        sys.exit(1)
