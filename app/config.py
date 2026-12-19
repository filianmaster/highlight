"""Настройки приложения.

Всё меняется через переменные окружения или файл .env рядом с README.
"""
import os
import sys
from pathlib import Path

# Внутри exe BASE_DIR - папка, где лежит Highlight.exe: рядом с ней настройки и данные
FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    # settings.env удобнее на Windows (его можно создать в Блокноте), .env привычнее программистам
    for name in ("settings.env", ".env"):
        env = BASE_DIR / name
        if not env.exists():
            continue
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

# Где хранятся проекты, видео и готовые шортсы
DATA_DIR = Path(os.getenv("DATA_DIR") or (BASE_DIR / "data")).resolve()
PROJECTS_DIR = DATA_DIR / "projects"

# Модели Whisper кладём рядом с проектами, чтобы всё лежало в одной папке
os.environ.setdefault("HF_HOME", str(DATA_DIR / "hf"))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# Расшифровка речи (faster-whisper)
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")  # tiny, base, small, medium, large-v3
WHISPER_LANGUAGE = os.getenv("WHISPER_LANGUAGE") or None  # например "ru"; пусто = определить само
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu" if FROZEN else "auto")  # auto, cpu, cuda (в exe нужны библиотеки CUDA)
WHISPER_COMPUTE = os.getenv("WHISPER_COMPUTE", "auto")

# Умный поиск моментов через Claude (необязательно)
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY") or None
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")

# Сколько моментов показывать
MAX_MOMENTS = int(os.getenv("MAX_MOMENTS", "12"))

# YouTube Shorts: не длиннее 3 минут
MAX_SHORT_SECONDS = 180

# Шрифт субтитров. DejaVu Sans Bold лежит в app/fonts и подключается сам, поэтому работает везде.
SUBTITLE_FONT = os.getenv("SUBTITLE_FONT", "DejaVu Sans")
