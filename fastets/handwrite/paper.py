"""Read a blank page out of a photo: page bounds, ruled lines and grid.

The pipeline is small on purpose, because the person holding the phone is not
a scanner and the app has to stay friendly when a photo is a little crooked:

1. flatten the lighting by subtracting a blurred copy of the page,
2. find the paper against the darker desk with an Otsu threshold,
3. project darkness onto each axis and call the peaks lines,
4. convert pixels to millimetres through the page size the person chose.

Everything is reported in the same top-left-origin millimetre space the rest
of the studio uses.  Nothing here is allowed to fail: a photo the detector
cannot read yields ``ok=False`` plus notes, and the caller falls back to the
plain ruled defaults.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageFilter, ImageOps

MAX_ANALYZE_SIDE = 1600


def _to_gray(image: Image.Image) -> Image.Image:
    if image.mode not in ("L", "RGB"):
        image = image.convert("RGB")
    return image.convert("L")


def otsu_threshold(gray: np.ndarray) -> int:
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total <= 0:
        return 128
    levels = np.arange(256, dtype=np.float64)
    w0 = np.cumsum(hist)
    sum0 = np.cumsum(levels * hist)
    w1 = total - w0
    sum_all = sum0[-1]
    mu0 = np.divide(sum0, w0, out=np.zeros_like(sum0), where=w0 > 0)
    mu1 = np.divide(sum_all - sum0, w1, out=np.zeros_like(sum0), where=w1 > 0)
    between = w0 * w1 * (mu0 - mu1) ** 2
    between[w0 <= 0] = 0.0
    between[w1 <= 0] = 0.0
    return int(np.argmax(between))


def _extent(flags: np.ndarray) -> Tuple[int, int]:
    """First and last index where ``flags`` is True.

    The page span, not the longest unbroken run: ruled lines cut the bright
    rows into pieces, and the empty strip below the last line is still part of
    the page.  Taking the longest run would crop the photo to that empty strip
    and find no lines at all.
    """

    indices = np.nonzero(flags)[0]
    if len(indices) == 0:
        return 0, len(flags) - 1
    return int(indices[0]), int(indices[-1])


def _flatten_lighting(gray: np.ndarray) -> np.ndarray:
    """Return ``background - page``: lines and text become positive ridges."""

    h, w = gray.shape
    small = max(8, min(h, w) // 24)
    img = Image.fromarray(gray)
    background = img.resize((max(4, w // small), max(4, h // small)), Image.BILINEAR)
    background = background.resize((w, h), Image.BILINEAR)
    bg = np.asarray(background, dtype=np.float32)
    page = gray.astype(np.float32)
    diff = bg - page  # dark ink -> positive
    return np.clip(diff, 0.0, 255.0)


def _peaks(
    score: np.ndarray, min_score: float, merge_gap: int = 4
) -> List[Tuple[int, float]]:
    """Centres and strengths of runs where ``score`` stays above ``min_score``."""

    hits = score >= min_score
    peaks: List[Tuple[int, float]] = []
    idx = 0
    n = len(score)
    while idx < n:
        if not hits[idx]:
            idx += 1
            continue
        end = idx
        while end + 1 < n and hits[end + 1]:
            end += 1
        segment = score[idx : end + 1]
        weight = float(segment.sum()) or 1.0
        centre = int(round(float((segment * np.arange(idx, end + 1)).sum()) / weight))
        peaks.append((centre, float(segment.max())))
        idx = end + 1
    if not peaks:
        return peaks
    merged: List[Tuple[int, float]] = []
    for centre, strength in peaks:
        if merged and centre - merged[-1][0] <= merge_gap:
            prev_c, prev_s = merged[-1]
            if strength > prev_s:
                merged[-1] = (centre, strength)
        else:
            merged.append((centre, strength))
    return merged


def _even_pitch(centres: List[int]) -> Tuple[List[int], float]:
    """Snap detected line centres onto the dominant pitch when they agree.

    A school exercise book has evenly spaced lines; a hastily photographed
    one still does.  When at least half the gaps match the median we rebuild
    the list from the first centre, which removes wobble introduced by the
    camera angle.
    """

    if len(centres) < 2:
        return centres, 0.0
    gaps = [b - a for a, b in zip(centres, centres[1:]) if b > a]
    if not gaps:
        return centres, 0.0
    gaps_sorted = sorted(gaps)
    pitch = float(gaps_sorted[len(gaps_sorted) // 2])
    if pitch < 3:
        return centres, pitch
    matching = sum(1 for g in gaps if abs(g - pitch) <= max(2.0, pitch * 0.25))
    if matching >= max(2, (len(gaps) + 1) // 2):
        rebuilt = [centres[0]]
        for _ in range(len(centres) - 1):
            rebuilt.append(rebuilt[-1] + int(round(pitch)))
        return rebuilt, pitch
    return centres, pitch


def open_image(raw: bytes) -> Image.Image:
    """Open photo bytes, converting formats Pillow cannot read itself.

    iPhone cameras save HEIC by default and Pillow has no HEIC decoder, so the
    system converter (``sips``, always present on macOS) is asked to turn the
    photo into a PNG before anything else looks at it.  Windows users with a
    HEIF extension simply get the normal "cannot read this picture" message.
    """

    try:
        return ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    except Exception:  # noqa: BLE001 - try the system converter before giving up
        converted = _convert_with_sips(raw)
        if converted is None:
            raise
        return ImageOps.exif_transpose(converted)


def _convert_with_sips(raw: bytes) -> Optional[Image.Image]:
    import subprocess
    import sys
    import tempfile

    if sys.platform != "darwin":
        return None
    work = Path(tempfile.mkdtemp(prefix="oh-photo-"))
    try:
        source = work / "input"
        target = work / "output.png"
        source.write_bytes(raw)
        try:
            proc = subprocess.run(
                ["sips", "-s", "format", "png", str(source), "--out", str(target)],
                capture_output=True,
                timeout=90,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0 or not target.exists():
            return None
        image = Image.open(target)
        image.load()  # read it into memory before the temp folder disappears
        return image
    finally:
        import shutil

        shutil.rmtree(work, ignore_errors=True)


def analyze_photo(
    image_bytes: bytes,
    page_w_mm: float = 210.0,
    page_h_mm: float = 297.0,
) -> Dict[str, Any]:
    """Analyse a photo of a blank page.

    Returns a dict with the paper box (fractions of the photo), the detected
    row baselines in millimetres, an optional column grid, a small preview
    image and human-readable notes.
    """

    try:
        image = open_image(image_bytes)
    except Exception as exc:  # noqa: BLE001 - any decoder failure is user-facing
        return {"ok": False, "notes": ["这张图片读不出来：%s" % exc], "rows": {"y_mm": []}}

    original_w, original_h = image.size
    scale = 1.0
    if max(image.size) > MAX_ANALYZE_SIDE:
        scale = MAX_ANALYZE_SIDE / float(max(image.size))
    work = image.resize(
        (max(1, int(original_w * scale)), max(1, int(original_h * scale))),
        Image.LANCZOS,
    )
    gray_img = _to_gray(work)
    gray = np.asarray(gray_img, dtype=np.uint8)
    h, w = gray.shape
    notes: List[str] = []

    # --- locate the page ------------------------------------------------
    threshold = otsu_threshold(gray)
    bright = gray > threshold
    row_frac = bright.mean(axis=1)
    col_frac = bright.mean(axis=0)
    top, bottom = _extent(row_frac > 0.45)
    left, right = _extent(col_frac > 0.45)
    box_w = right - left + 1
    box_h = bottom - top + 1
    area_frac = (box_w * box_h) / float(w * h)
    if area_frac < 0.35 or box_w < w * 0.25 or box_h < h * 0.25:
        # the detector is not confident; assume the photo was already cropped
        left, top, right, bottom = 0, 0, w - 1, h - 1
        notes.append("没有清楚认出纸张边缘，按整张照片来分析；如果照片带桌面背景，请把纸拍满一点。")
    elif area_frac < 0.75:
        notes.append("照片里纸张只占一部分，已自动裁到纸面；裁得不准就拍一张更满的。")

    # --- lines ----------------------------------------------------------
    dark = _flatten_lighting(gray)
    page = dark[top : bottom + 1, left : right + 1]
    if page.size == 0:
        page = dark
        left, top, right, bottom = 0, 0, w - 1, h - 1

    hh, ww = page.shape
    row_score = page.mean(axis=1)
    col_score = page.mean(axis=0)

    def detect(score: np.ndarray, min_abs: float = 6.0) -> List[Tuple[int, float]]:
        peak = float(score.max()) if len(score) else 0.0
        if peak < min_abs:
            return []
        cutoff = max(min_abs, peak * 0.30)
        return _peaks(score, cutoff)

    row_peaks = detect(row_score)
    row_centres, row_pitch_px = _even_pitch([c for c, _ in row_peaks])
    # drop lines hugging the paper edge (borders of the photo crop)
    margin_px = max(2, int(hh * 0.008))
    row_centres = [c for c in row_centres if margin_px <= c <= hh - margin_px]

    col_peaks = detect(col_score)
    col_centres, col_pitch_px = _even_pitch([c for c, _ in col_peaks])
    margin_px_w = max(2, int(ww * 0.008))
    col_centres = [c for c in col_centres if margin_px_w <= c <= ww - margin_px_w]

    if len(row_centres) >= 2:
        mm_per_px_y = page_h_mm / float(hh)
        y_mm = [round(c * mm_per_px_y, 2) for c in row_centres]
        pitch_mm = round(row_pitch_px * mm_per_px_y, 2) if row_pitch_px else None
    else:
        y_mm = []
        pitch_mm = None
        notes.append("没有检测到横线。如果纸上确实有行线，试试把照片拍正、光线均匀一点，或直接手动设置行距。")

    cols: Optional[Dict[str, Any]] = None
    if len(col_centres) >= 3:
        mm_per_px_x = page_w_mm / float(ww)
        col_pitch_mm = (col_pitch_px or 0) * mm_per_px_x
        if col_pitch_mm > 1.0:
            cols = {
                "x0_mm": round(col_centres[0] * mm_per_px_x, 2),
                "pitch_mm": round(col_pitch_mm, 2),
                "count": len(col_centres) - 1,
            }
            notes.append(
                "检测到格子：每格约 %.1f 毫米，共 %d 列。" % (col_pitch_mm, cols["count"])
            )

    confidence = 0.0
    if len(row_centres) >= 3:
        confidence = 0.55
        if pitch_mm and row_pitch_px:
            jitter = np.std(np.diff(row_centres))
            if jitter <= max(1.5, row_pitch_px * 0.12):
                confidence += 0.25
        if len(row_centres) >= 8:
            confidence += 0.15
        confidence = min(1.0, confidence)

    # --- preview --------------------------------------------------------
    preview = work.copy()
    preview.thumbnail((900, 900), Image.LANCZOS)
    pbuf = io.BytesIO()
    preview.convert("RGB").save(pbuf, format="JPEG", quality=80)
    preview_b64 = base64.b64encode(pbuf.getvalue()).decode("ascii")

    def frac(idx: float, total: int) -> float:
        return round(idx / float(total), 5)

    return {
        "ok": True,
        "confidence": round(confidence, 2),
        "photo_size": [original_w, original_h],
        "box": [frac(left, w), frac(top, h), frac(right + 1, w), frac(bottom + 1, h)],
        "rows": {"y_mm": y_mm, "pitch_mm": pitch_mm},
        "cols": cols,
        "preview": "data:image/jpeg;base64," + preview_b64,
        "notes": notes,
    }


def rows_from_geometry(
    first_y_mm: float, pitch_mm: float, count: int, page_h_mm: float
) -> List[float]:
    """Rows rebuilt from a first baseline and a pitch, clipped to the page."""

    rows: List[float] = []
    y = float(first_y_mm)
    for _ in range(max(0, min(120, int(count)))):
        if y >= page_h_mm - 2:
            break
        rows.append(round(y, 2))
        y += float(pitch_mm)
    return rows
