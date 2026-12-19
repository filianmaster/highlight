"""Сервер: API и раздача интерфейса."""
import json
import logging
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, export, pipeline, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC = Path(__file__).parent / "static"
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts", ".avi", ".m4v", ".mpg", ".mpeg"}

# Обработка идёт по одной записи за раз, иначе процессор и видеокарта захлебнутся
pipeline_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pipeline")
export_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="export")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    store.mark_interrupted()
    yield


app = FastAPI(title="Хайлайт", lifespan=lifespan)


def _need(pid: str) -> dict:
    p = store.load(pid)
    if not p:
        raise HTTPException(404, "Проект не найден")
    return p


# ---------------------------------------------------------------- проекты

@app.get("/api/config")
def get_config():
    return {
        "ai": bool(config.ANTHROPIC_API_KEY),
        "whisper_model": config.WHISPER_MODEL,
        "max_short_seconds": config.MAX_SHORT_SECONDS,
    }


@app.get("/api/projects")
def list_projects():
    return store.list_summaries()


@app.post("/api/projects/upload")
async def upload(request: Request, filename: str):
    """Файл приходит сырым телом запроса: так большие записи не копируются дважды."""
    ext = Path(filename).suffix.lower()
    if ext not in VIDEO_EXT:
        raise HTTPException(400, "Нужен видеофайл: mp4, mkv, mov, webm, flv, ts или avi")
    project = store.create(Path(filename).stem[:120] or "Запись стрима")
    pid = project["id"]
    path = store.project_dir(pid) / f"source{ext}"
    try:
        with open(path, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
    except Exception:
        store.delete(pid)  # загрузку оборвали
        raise
    store.update(pid, source=path.name)
    pipeline_pool.submit(pipeline.run, pid)
    return store.load(pid)


class UrlIn(BaseModel):
    url: str


@app.post("/api/projects/url")
def from_url(body: UrlIn):
    url = body.url.strip()
    if not re.match(r"^https?://", url):
        raise HTTPException(400, "Ссылка должна начинаться с http:// или https://")
    project = store.create(url[:120], origin="url")
    pipeline_pool.submit(pipeline.run, project["id"], url)
    return project


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _need(pid)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _need(pid)
    store.delete(pid)
    return {"ok": True}


@app.get("/api/projects/{pid}/video")
def get_video(pid: str):
    p = _need(pid)
    name = p.get("preview") or p.get("source")
    path = store.project_dir(pid) / name if name else None
    if not path or not path.exists():
        raise HTTPException(404, "Видео ещё не готово")
    return FileResponse(path)


# ---------------------------------------------------------------- шортсы

class ExportIn(BaseModel):
    start: float
    end: float
    mode: Literal["blur", "crop"] = "blur"
    crop_x: float = Field(0.5, ge=0, le=1)
    subtitles: bool = True
    title: str = ""


def _set_export(pid: str, eid: str, **fields):
    def fn(p):
        for e in p["exports"]:
            if e["id"] == eid:
                e.update(fields)

    store.mutate(pid, fn)


def _do_export(pid: str, eid: str, body: ExportIn, start: float, end: float):
    try:
        d = store.project_dir(pid)
        p = store.load(pid)
        tr_file = d / "transcript.json"
        segments = json.loads(tr_file.read_text(encoding="utf-8"))["segments"] if tr_file.exists() else []
        last = [0.0]

        def on_progress(frac: float):
            now = time.monotonic()
            if now - last[0] >= 0.8:
                last[0] = now
                _set_export(pid, eid, progress=round(frac, 3))

        name = export.render_short(
            d, d / p["source"], segments, start, end,
            mode=body.mode, crop_x=body.crop_x, subtitles=body.subtitles, on_progress=on_progress,
        )
        _set_export(pid, eid, status="done", progress=1.0, file=name)
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).exception("Ошибка сборки шортса")
        _set_export(pid, eid, status="error", error=str(e)[:300])


@app.post("/api/projects/{pid}/exports")
def create_export(pid: str, body: ExportIn):
    p = _need(pid)
    if p["status"] != "ready":
        raise HTTPException(400, "Запись ещё обрабатывается")
    start = max(0.0, body.start)
    end = min(body.end, p.get("duration") or body.end)
    if end - start < 1:
        raise HTTPException(400, "Фрагмент слишком короткий")
    if end - start > config.MAX_SHORT_SECONDS:
        raise HTTPException(400, f"Шортс не может быть длиннее {config.MAX_SHORT_SECONDS} секунд")

    entry = {
        "id": uuid.uuid4().hex[:8],
        "status": "rendering",
        "progress": 0.0,
        "file": None,
        "error": None,
        "title": body.title.strip()[:120] or p["title"],
        "start": round(start, 2),
        "end": round(end, 2),
        "created": time.time(),
    }
    store.mutate(pid, lambda pr: pr["exports"].insert(0, entry))
    export_pool.submit(_do_export, pid, entry["id"], body, start, end)
    return entry


@app.get("/api/projects/{pid}/exports/{name}")
def get_export(pid: str, name: str):
    _need(pid)
    if not re.fullmatch(r"short_\d+\.mp4", name):
        raise HTTPException(400, "Некорректное имя файла")
    path = store.project_dir(pid) / "exports" / name
    if not path.exists():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(path, media_type="video/mp4")


# ---------------------------------------------------------------- интерфейс

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000)
