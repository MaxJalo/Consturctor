"""Ключевые кадры записи экрана для агента, который собирает модель и пишет инструкцию.

Агент не смотрит видео. Ему нужны снимки тех экранов, на которых сотрудник работал:
по ним он называет программу, базу, раздел, форму, вкладку, колонки и кнопки.
Кандидаты — устоявшиеся экраны (картинка сменилась и не меняется) и моменты сразу
после действий из журнала. Похожие кадры склеиваются; выше те, где сотрудник
задержался, что-то нажал или наблюдатель что-то отметил.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

SAMPLE_MS = 1000
SMALL = (384, 116)
# Кадр делится на клетки. Клетка изменилась, если в ней больше CELL пикселей сдвинулись по яркости больше PIXEL.
# Экран другой, если изменилось не меньше CHANGED_CELLS клеток: окно записи и часы занимают несколько клеток
# и сами по себе экран не меняют.
GRID = (16, 4)
PIXEL = 30
CELL = 0.03
CHANGED_CELLS = 8
# На одном мониторе (без окна записи) снимок другой, если изменилось хотя бы столько клеток.
SCREEN_CELLS = 2
MIN_DWELL_MS = 2000
SETTLE_MS = 1500
MAX_SCREENS = 14
ACTION_BONUS_MS = 6_000
NOTE_BONUS_MS = 15_000
FULL_WIDTH = 2560
MANIFEST = "screens.json"
VERSION = 6
ACTIONS = {"click", "double_click", "right_click", "switch_window", "window_title", "key", "type"}


def _small(frame: Any) -> Any:
    import cv2

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, SMALL, interpolation=cv2.INTER_AREA)


def _changed_cells(a: Any, b: Any) -> list[int]:
    """Число изменившихся клеток по столбцам сетки."""
    import cv2

    moved = cv2.absdiff(a, b) > PIXEL
    cols, rows = GRID
    height, width = moved.shape
    counts = [0] * cols
    for row in range(rows):
        for col in range(cols):
            cell = moved[row * height // rows : (row + 1) * height // rows, col * width // cols : (col + 1) * width // cols]
            if cell.mean() > CELL:
                counts[col] += 1
    return counts


def _changed(a: Any, b: Any) -> int:
    """Сколько клеток кадра заметно изменилось: 0 — тот же экран."""
    return sum(_changed_cells(a, b))


def _monitors(width: int, height: int) -> int:
    """Запись нескольких мониторов склеена по горизонтали: столько экранов 16:9 помещается в кадр."""
    return max(1, min(4, round(width / height / (16 / 9))))


def _primary(monitors: int, clicks: list[tuple[float, int]]) -> int:
    """Координаты щелчков отсчитываются от основного монитора: левее него x < 0."""
    return 1 if monitors == 2 and any(x < 0 for _, x in clicks) else 0


def _parts(a: Any, b: Any, monitors: int, primary: int) -> list[int]:
    """Изменившиеся клетки по мониторам. Окно записи в левом нижнем углу основного монитора не считаем:
    его левую четверть и, раз мониторы бывают разной ширины, крайний столбец монитора слева от него."""
    counts = _changed_cells(a, b)
    cols = GRID[0]
    parts = []
    for m in range(monitors):
        lo, hi = m * cols // monitors, (m + 1) * cols // monitors
        if m == primary:
            lo += max(1, (hi - lo) // 4)
        elif m == primary - 1:
            hi -= 1
        parts.append(sum(counts[lo:hi]))
    return parts


def _focus(groups: list[dict[str, Any]], monitors: int, clicks: list[tuple[float, int]]) -> list[dict[str, Any]]:
    """Каждому снимку — монитор, где сменился экран; подряд одинаковые снимки одного монитора склеиваются."""
    if monitors == 1:
        for group in groups:
            group["monitor"] = 0
        return groups
    primary = _primary(monitors, clicks)
    current = primary
    if clicks and monitors == 2:
        current = 0 if clicks[0][1] < 0 and primary == 1 else primary
    out: list[dict[str, Any]] = []
    for group in groups:
        if out:
            parts = _parts(out[-1]["ref"], group["ref"], monitors, primary)
            if max(parts) >= SCREEN_CELLS and max(parts) > parts[current]:
                current = parts.index(max(parts))
            elif parts[current] < SCREEN_CELLS:
                last = out[-1]
                last["dwell"] += group["dwell"]
                last["score"] += group["score"]
                last["spans"] += group["spans"]
                if group["best"] > last["best"]:
                    last.update(pick=group["pick"], ref=group["ref"], best=group["best"])
                continue
        group["monitor"] = current
        out.append(group)
    return out


def _samples(video: Path) -> list[tuple[float, Any]]:
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return []
    out: list[tuple[float, Any]] = []
    next_sample = 0.0
    try:
        while cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC)
            if t < next_sample:
                continue
            next_sample = t + SAMPLE_MS
            ok, frame = cap.retrieve()
            if ok:
                out.append((t, _small(frame)))
    finally:
        cap.release()
    return out


def _states(samples: list[tuple[float, Any]]) -> list[dict[str, Any]]:
    """Устоявшиеся экраны: начало, конец и опорный кадр после отрисовки."""
    states: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for t, small in samples:
        if current is None or _changed(small, current["ref"]) >= CHANGED_CELLS:
            current = {"start": t, "end": t, "pick": t, "ref": small, "settled": False}
            states.append(current)
            continue
        current["end"] = t
        if not current["settled"]:
            current.update(pick=t, ref=small, settled=True)
    return states


def _at(samples: list[tuple[float, Any]], t: float) -> tuple[float, Any] | None:
    best = None
    for sample in samples:
        if sample[0] <= t:
            best = sample
        else:
            break
    return best


def select(
    samples: list[tuple[float, Any]],
    actions_ms: list[float],
    notes_ms: list[float],
    limit: int = MAX_SCREENS,
) -> list[dict[str, Any]]:
    """Разные экраны по важности: задержался, нажимал, наблюдатель отметил — выше."""
    candidates = [
        {"start": s["start"], "end": s["end"], "pick": s["pick"], "ref": s["ref"], "dwell": s["end"] - s["start"]}
        for s in _states(samples)
    ]
    for ms in actions_ms:
        sample = _at(samples, ms + SETTLE_MS)
        if sample is not None:
            candidates.append({"start": ms, "end": ms, "pick": sample[0], "ref": sample[1], "dwell": 0.0})
    groups: list[dict[str, Any]] = []
    for cand in sorted(candidates, key=lambda c: c["pick"]):
        group = next((g for g in groups if _changed(g["ref"], cand["ref"]) < CHANGED_CELLS), None)
        if group is None:
            groups.append({**cand, "best": cand["dwell"], "spans": [(cand["start"], cand["end"])]})
            continue
        group["dwell"] += cand["dwell"]
        group["spans"].append((cand["start"], cand["end"]))
        # Снимок группы — с того показа, где экран дольше всего стоял: он дорисован.
        if cand["dwell"] > group["best"]:
            group.update(pick=cand["pick"], ref=cand["ref"], best=cand["dwell"])

    def inside(ms: float, group: dict[str, Any]) -> bool:
        return any(lo - SETTLE_MS <= ms <= hi + SETTLE_MS for lo, hi in group["spans"])

    for group in groups:
        acted = sum(1 for ms in actions_ms if inside(ms, group))
        noted = sum(1 for ms in notes_ms if inside(ms, group))
        group["score"] = group["dwell"] + ACTION_BONUS_MS * min(acted, 3) + NOTE_BONUS_MS * min(noted, 2)
    worth = [g for g in groups if g["dwell"] >= MIN_DWELL_MS or g["score"] > g["dwell"]]
    chosen = sorted(worth, key=lambda g: -g["score"])[:limit]
    return sorted(chosen, key=lambda g: g["pick"])


def _video_size(video: Path) -> tuple[int, int]:
    import cv2

    cap = cv2.VideoCapture(str(video))
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()


def _grab(video: Path, wanted: dict[float, int], monitors: int, folder: Path, prefix: str) -> dict[float, str]:
    """Сохраняет кадры в моменты wanted; из склейки мониторов — только нужный монитор."""
    import cv2

    times = sorted(wanted)
    out: dict[float, str] = {}
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return out
    index = 0
    try:
        while index < len(times) and cap.grab():
            t = cap.get(cv2.CAP_PROP_POS_MSEC)
            if t + 1 < times[index]:
                continue
            ok, frame = cap.retrieve()
            if ok:
                height, width = frame.shape[:2]
                monitor = wanted[times[index]]
                if monitors > 1:
                    frame = frame[:, monitor * width // monitors : (monitor + 1) * width // monitors]
                    width = frame.shape[1]
                if width > FULL_WIDTH:
                    frame = cv2.resize(frame, (FULL_WIDTH, int(height * FULL_WIDTH / width)), interpolation=cv2.INTER_AREA)
                name = f"{prefix}-{int(times[index]) // 1000:05d}s.jpg"
                # cv2.imwrite не пишет по путям с кириллицей на Windows.
                encoded, data = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
                if encoded:
                    (folder / name).write_bytes(data.tobytes())
                    out[times[index]] = name
            index += 1
    finally:
        cap.release()
    return out


def _clock(started_ms: int, offset_ms: float) -> str:
    if not started_ms:
        return ""
    return time.strftime("%H:%M:%S", time.localtime((started_ms + offset_ms) / 1000))


def session_screens(
    session: dict[str, Any],
    recording: Path,
    out_dir: Path,
    *,
    events: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    describe: Callable[[dict[str, Any]], str],
) -> list[dict[str, Any]]:
    """Снимки экранов одного сеанса с подписями. Результат кешируется в out_dir/screens.json."""
    manifest = out_dir / MANIFEST
    video = recording / "screen.webm"
    if not video.is_file():
        return []
    stamp = {"version": VERSION, "bytes": video.stat().st_size, "notes": len(notes), "events": len(events)}
    if manifest.is_file():
        try:
            cached = json.loads(manifest.read_text(encoding="utf-8"))
            screens = cached.get("screens") or []
            if cached.get("stamp") == stamp and all((out_dir / s["file"]).is_file() for s in screens):
                return screens
        except (OSError, ValueError):
            pass
    try:
        import cv2  # noqa: F401
    except ImportError:
        return []
    started = int(session.get("video_started_ms") or 0)
    acted = [e for e in events if e.get("action") in ACTIONS and started and int(e.get("ts") or 0) >= started]
    actions_ms = [float(int(e["ts"]) - started) for e in acted]
    notes_ms = [float(n["video_ms"]) for n in notes if n.get("video_ms") is not None]
    clicks = [(ms, int(e["x"])) for ms, e in zip(actions_ms, acted) if isinstance(e.get("x"), (int, float))]
    monitors = _monitors(*_video_size(video))
    focused = _focus(select(_samples(video), actions_ms, notes_ms, 2 * MAX_SCREENS), monitors, clicks)
    chosen = sorted(sorted(focused, key=lambda g: -g["score"])[:MAX_SCREENS], key=lambda g: g["pick"])
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.jpg"):
        old.unlink(missing_ok=True)
    files = _grab(video, {g["pick"]: g["monitor"] for g in chosen}, monitors, out_dir, session["id"])
    screens = []
    for index, group in enumerate(chosen):
        name = files.get(group["pick"])
        if not name:
            continue
        # Подпись к снимку — то, что произошло, пока он был последним отобранным экраном.
        lo = 0.0 if index == 0 else group["pick"] - SETTLE_MS
        hi = chosen[index + 1]["pick"] - SETTLE_MS if index + 1 < len(chosen) else float("inf")

        def near(ms: float, lo: float = lo, hi: float = hi) -> bool:
            return lo <= ms < hi

        here = [e for e in acted if near(int(e["ts"]) - started)]
        screens.append(
            {
                "file": name,
                "session": session["id"],
                "clock": _clock(started, group["pick"]),
                "on_screen_s": int(group["dwell"] // 1000),
                "monitor": group["monitor"] + 1 if monitors > 1 else 0,
                "windows": sorted({e["window"] for e in here if e.get("window")})[:4],
                "actions": [describe(e) for e in here][:12],
                "noted": [n["text"] for n in notes if n.get("video_ms") is not None and near(float(n["video_ms"]))][:6],
            }
        )
    manifest.write_text(json.dumps({"stamp": stamp, "screens": screens}, ensure_ascii=False, indent=1), encoding="utf-8")
    return screens
