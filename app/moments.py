"""Поиск смешных моментов.

Два режима:
1. Эвристика (работает всегда): всплески громкости, смех и реакции в речи, темп речи.
2. Claude (если задан ANTHROPIC_API_KEY): читает расшифровку и выбирает моменты
   с названием и описанием. Метки громкости из режима 1 передаются ему как подсказка.
"""
import json
import logging
import re
import wave

import numpy as np

from . import config

log = logging.getLogger(__name__)

LAUGH_RE = re.compile(
    r"(?:ха){2,}|(?:хе){2,}|(?:хи){2,}|ахах|\bлол\b|\bкек\b|\bржу|\bору+\b|\bпипец\b|"
    r"\bничего себе\b|\bохренеть\b|\bhaha|\blol\b|\blmao\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------- сигналы

def loudness_curve(wav_path) -> np.ndarray:
    """Громкость (дБ) для каждой секунды записи. Ожидается wav 16 кГц моно."""
    parts = []
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        while True:
            raw = w.readframes(sr * 600)
            if not raw:
                break
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            n = len(x) // sr
            if n == 0:
                break
            x = x[: n * sr].reshape(n, sr)
            rms = np.sqrt((x ** 2).mean(axis=1) + 1e-10)
            parts.append(20 * np.log10(rms))
    return np.concatenate(parts) if parts else np.zeros(1, dtype=np.float32)


def _moving_avg(x: np.ndarray, k: int) -> np.ndarray:
    return np.convolve(x, np.ones(k) / k, mode="same")


def _max_filter(x: np.ndarray, k: int) -> np.ndarray:
    pad = k // 2
    xp = np.pad(x, pad, mode="edge")
    return np.max(np.stack([xp[i : i + len(x)] for i in range(k)]), axis=0)


def score_curve(duration: float, loud_db: np.ndarray, segments: list):
    """Возвращает (интерес по секундам 0..1, громкость по секундам 0..1)."""
    n = max(int(duration) + 1, 1)
    L = np.full(n, np.nan, dtype=np.float32)
    m = min(n, len(loud_db))
    L[:m] = loud_db[:m]
    if np.isnan(L).all():
        L[:] = -60.0
    L = np.where(np.isnan(L), np.nanmedian(L), L)

    # громкость относительно обычного уровня именно этого стримера
    base = float(np.median(L))
    spread = max(float(np.percentile(L, 95)) - base, 3.0)
    loud = _max_filter(np.clip((L - base) / (spread * 1.6), 0, 1), 3)

    kw = np.zeros(n, dtype=np.float32)
    talk = np.zeros(n, dtype=np.float32)
    for seg in segments:
        a = max(int(seg["start"]), 0)
        b = min(int(seg["end"]) + 1, n)
        text = seg["text"]
        hits = len(LAUGH_RE.findall(text))
        if hits:
            kw[a:b] = np.maximum(kw[a:b], min(1.0, 0.6 + 0.2 * hits))
        elif "!" in text:
            kw[a:b] = np.maximum(kw[a:b], 0.3)
        for w in seg.get("words", ()):
            i = int(w["s"])
            if 0 <= i < n:
                talk[i] += 1
    talk = np.clip(talk / 5.0, 0, 1)  # 5 слов в секунду уже очень быстро

    curve = _moving_avg(0.5 * loud + 0.35 * kw + 0.15 * talk, 7)
    top = float(np.percentile(curve, 99.5)) if curve.max() > 0 else 1.0
    return np.clip(curve / (top + 1e-6), 0, 1), loud


def downsample(curve: np.ndarray, points: int = 600) -> list:
    if len(curve) <= points:
        return [round(float(x), 3) for x in curve]
    edges = np.linspace(0, len(curve), points + 1).astype(int)
    return [round(float(curve[a:b].max()), 3) for a, b in zip(edges[:-1], edges[1:])]


# ---------------------------------------------------------------- вспомогательное

def _text_between(segments, start, end) -> str:
    return " ".join(s["text"] for s in segments if s["end"] > start and s["start"] < end).strip()


def _short_title(text: str, n: int = 8) -> str:
    words = text.split()
    title = " ".join(words[:n])
    if not title:
        return "Момент стрима"
    return title + ("…" if len(words) > n else "")


def _nearest(values, target, tol):
    best, best_d = target, tol + 1
    for v in values:
        d = abs(v - target)
        if d < best_d:
            best, best_d = v, d
    return best if best_d <= tol else target


def _snap(start, end, duration, segments):
    """Двигаем границы к началу и концу ближайших фраз, чтобы не обрывать речь."""
    start = _nearest([s["start"] for s in segments], start, 5)
    end = _nearest([s["end"] for s in segments], end, 5)
    start = max(0.0, start - 0.2)
    end = min(duration, end + 0.4)
    if end - start < 8:
        end = min(duration, start + 8)
    if end - start > 75:
        end = start + 75
    return round(start, 2), round(end, 2)


def _overlap(a, b) -> float:
    inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if inter <= 0:
        return 0.0
    return inter / max(min(a["end"] - a["start"], b["end"] - b["start"]), 1e-6)


# ---------------------------------------------------------------- режим 1: эвристика

def heuristic_moments(duration, curve, loud, segments, limit):
    work = curve.copy()
    out = []
    while len(out) < limit:
        i = int(np.argmax(work))
        v = float(work[i])
        if v <= 0:
            break
        if v < 0.35 and len(out) >= 3:
            break
        work[max(0, i - 40) : i + 40] = 0
        # смех идёт после шутки, поэтому окно сдвинуто назад: нужна и подводка
        start, end = _snap(i - 22, i + 8, duration, segments)
        text = _text_between(segments, start, end)
        reasons = []
        if loud[int(start) : int(end) + 1].size and loud[int(start) : int(end) + 1].max() >= 0.6:
            reasons.append("всплеск громкости")
        if LAUGH_RE.search(text):
            reasons.append("смех или бурная реакция в речи")
        reason = (", ".join(reasons) or "повышенная активность").capitalize()
        out.append({
            "id": f"m{len(out) + 1}",
            "start": start,
            "end": end,
            "score": round(v, 3),
            "title": _short_title(text),
            "description": "#shorts",
            "reason": reason,
            "source": "heuristic",
        })
    return out


# ---------------------------------------------------------------- режим 2: Claude

CLAUDE_SYSTEM = """Ты помогаешь стримеру нарезать записи стримов на YouTube Shorts.
Тебе дают расшифровку куска стрима. Время в квадратных скобках - секунды от начала записи.
Пометка (громко) означает резкий всплеск громкости: часто это смех, крик или сильная реакция.

Выбери моменты, которые работают как самостоятельный короткий ролик:
- смешная шутка или реакция, неожиданный поворот, яркая эмоция, забавный провал;
- понятно без контекста всего стрима;
- есть подводка и развязка: начало на мысли, с которой стартует история, конец сразу после развязки;
- длина от 15 до 60 секунд.

Не выбирай скучные куски, технические паузы и пустую болтовню. Если подходящего нет, верни пустой список.

Ответь строго JSON без пояснений и без markdown:
{"moments":[{"start":число,"end":число,"score":число от 1 до 10,"title":"...","description":"...","reason":"..."}]}

title: до 70 символов, на языке стрима, интригует, но не обманывает.
description: одно-два предложения и 3-5 хэштегов, среди них #shorts.
reason: коротко, почему это смешно или интересно."""


def _chunk_segments(segments, size=900):
    chunks, cur, c0 = [], [], None
    for s in segments:
        if c0 is None:
            c0 = s["start"]
        if s["start"] - c0 >= size and cur:
            chunks.append((c0, cur[-1]["end"], cur))
            cur, c0 = [], s["start"]
        cur.append(s)
    if cur:
        chunks.append((c0, cur[-1]["end"], cur))
    return chunks


def _parse_json(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return {"moments": []}
    return json.loads(text[a : b + 1])


def claude_moments(segments, loud, curve, duration, limit, on_progress=None):
    import anthropic

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    chunks = [c for c in _chunk_segments(segments) if sum(len(s["text"]) for s in c[2]) > 200]
    if not chunks:
        raise RuntimeError("В записи почти нет речи, Claude нечего анализировать")

    found, errors = [], 0
    for ci, (c0, c1, segs) in enumerate(chunks):
        lines = []
        for s in segs:
            a, b = max(int(s["start"]), 0), int(s["end"]) + 1
            window = loud[a:b]
            flag = " (громко)" if window.size and window.max() >= 0.75 else ""
            lines.append(f"[{int(s['start'])}] {s['text']}{flag}")
        prompt = "Расшифровка:\n" + "\n".join(lines) + "\n\nВыбери до 3 лучших моментов."
        try:
            resp = client.messages.create(
                model=config.CLAUDE_MODEL,
                max_tokens=2000,
                system=CLAUDE_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            for m in _parse_json(text).get("moments", []):
                start, end = float(m["start"]), float(m["end"])
                start, end = max(start, c0 - 5), min(end, c1 + 10, duration)
                if end - start < 5:
                    continue
                if end - start > 75:
                    end = start + 75
                heat = float(curve[int(start) : int(end) + 1].max()) if end > start else 0.0
                score = 0.75 * min(max(float(m.get("score", 5)), 1), 10) / 10 + 0.25 * heat
                found.append({
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "score": round(score, 3),
                    "title": str(m.get("title") or _short_title(_text_between(segs, start, end)))[:90],
                    "description": str(m.get("description") or "#shorts")[:400],
                    "reason": str(m.get("reason") or "")[:200],
                    "source": "claude",
                })
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError):
            raise  # неверный ключ или модель: дальше пробовать нет смысла
        except Exception as e:  # лимиты, сеть, кривой JSON: пропускаем кусок
            errors += 1
            log.warning("Claude: ошибка на куске %s: %s", ci, e)
        if on_progress:
            on_progress((ci + 1) / len(chunks))

    if errors == len(chunks):
        raise RuntimeError("Claude не ответил ни на один запрос")

    found.sort(key=lambda m: m["score"], reverse=True)
    picked = []
    for m in found:
        if all(_overlap(m, p) < 0.3 for p in picked):
            picked.append(m)
        if len(picked) >= limit:
            break
    for i, m in enumerate(picked):
        m["id"] = f"m{i + 1}"
    return picked
