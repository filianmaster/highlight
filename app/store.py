"""Хранилище проектов: одна папка на проект, внутри project.json."""
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import config

_lock = threading.RLock()
_ID_RE = re.compile(r"^[a-f0-9]{12}$")

# Эти поля тяжёлые, в списке проектов они не нужны
_HEAVY = {"moments", "heat", "exports"}


def valid_id(pid: str) -> bool:
    return bool(_ID_RE.match(pid or ""))


def project_dir(pid: str) -> Path:
    if not valid_id(pid):
        raise ValueError("Некорректный id проекта")
    return config.PROJECTS_DIR / pid


def _write(pid: str, project: dict) -> None:
    d = project_dir(pid)
    tmp = d / "project.json.tmp"
    tmp.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "project.json")


def create(title: str, origin: str = "file") -> dict:
    pid = uuid.uuid4().hex[:12]
    (project_dir(pid) / "exports").mkdir(parents=True, exist_ok=True)
    project = {
        "id": pid,
        "title": title,
        "origin": origin,
        "created": time.time(),
        "status": "queued",
        "stage_label": "В очереди",
        "progress": 0.0,
        "error": None,
        "source": None,
        "preview": None,
        "duration": None,
        "moments": [],
        "heat": [],
        "exports": [],
        "analysis": None,
    }
    with _lock:
        _write(pid, project)
    return project


def load(pid: str):
    try:
        f = project_dir(pid) / "project.json"
    except ValueError:
        return None
    with _lock:
        if not f.exists():
            return None
        return json.loads(f.read_text(encoding="utf-8"))


def update(pid: str, **fields):
    with _lock:
        project = load(pid)
        if project is None:
            return None
        project.update(fields)
        _write(pid, project)
        return project


def mutate(pid: str, fn):
    """Изменить проект функцией fn(project) целиком под замком."""
    with _lock:
        project = load(pid)
        if project is None:
            return None
        fn(project)
        _write(pid, project)
        return project


def list_summaries() -> list:
    out = []
    if not config.PROJECTS_DIR.exists():
        return out
    for d in config.PROJECTS_DIR.iterdir():
        if not d.is_dir() or not valid_id(d.name):
            continue
        try:
            p = load(d.name)
        except (OSError, ValueError):
            continue
        if not p:
            continue
        item = {k: v for k, v in p.items() if k not in _HEAVY}
        item["moments_count"] = len(p.get("moments", []))
        out.append(item)
    out.sort(key=lambda x: x.get("created", 0), reverse=True)
    return out


def delete(pid: str) -> bool:
    d = project_dir(pid)
    with _lock:
        if not d.exists():
            return False
        shutil.rmtree(d, ignore_errors=True)
        return True


def mark_interrupted() -> None:
    """После перезапуска сервера незаконченные задачи уже не идут: помечаем их ошибкой."""
    for item in list_summaries():
        pid = item["id"]
        if item["status"] not in ("ready", "error"):
            update(pid, status="error", error="Обработка прервалась из-за перезапуска сервера. Загрузи запись заново.")

        def fix(p):
            for e in p.get("exports", []):
                if e.get("status") == "rendering":
                    e["status"] = "error"
                    e["error"] = "Сборка прервалась из-за перезапуска сервера."

        mutate(pid, fix)
