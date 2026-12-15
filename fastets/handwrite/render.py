"""Draw laid-out pages: a raster preview for the studio, a vector PDF to keep.

Both renderers read the *same* item list produced by :mod:`typeset`, so what a
person sees in the studio is what the PDF contains.  The preview is Pillow
(three-times supersampled then downscaled, because Pillow's own line drawing
is aliased); the PDF is reportlab with one form XObject per (glyph, variant)
so a three-thousand-character essay stays a few hundred kilobytes instead of
repeating every stroke.
"""

from __future__ import annotations

import io
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from .model import ASCENT, DESCENT, UPM

MM = 72.0 / 25.4  # points per millimetre

SYSTEM_FONT_CANDIDATES = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)


def system_font(size_px: int) -> Optional[ImageFont.FreeTypeFont]:
    for path in SYSTEM_FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size_px)
            except OSError:
                continue
    return None


# --------------------------------------------------------------------------
# preview (Pillow)
# --------------------------------------------------------------------------

SS = 3  # supersampling factor for glyph rendering

_glyph_cache: Dict[Tuple, Image.Image] = {}

# Elastic warp buckets.  The typesetter stamps each character instance with a
# bucket 0..7; 0 is the untouched glyph, the rest are deterministic
# low-frequency warps of the strokes.  Bucketing keeps the PDF forms reusable:
# one form per (glyph, variant, bucket) instead of one per occurrence.
WOB_BUCKETS = 8
WOB_AMP_UPM = 17.0


def wobble_points(points: List[Any], bucket: int) -> List[Tuple[float, float]]:
    """Warp one glyph instance slightly without changing what it says.

    Two sine fields over the em square: a horizontal one driven by height and
    a vertical one driven by width.  Amplitude is under 1.8% of the em square,
    small enough that strokes stay straight-looking, large enough that two
    copies of the same character are never quite the same shape.
    """

    out: List[Tuple[float, float]] = []
    if not bucket:
        for p in points:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                out.append((float(p[0]), float(p[1])))
        return out
    phase_x = (bucket * 2.399963) % 6.2831853
    phase_y = (bucket * 4.132) % 6.2831853
    for p in points:
        if not (isinstance(p, (list, tuple)) and len(p) >= 2):
            continue
        x = float(p[0])
        y = float(p[1])
        dx = WOB_AMP_UPM * math.sin(y / UPM * 5.2 + phase_x)
        dy = WOB_AMP_UPM * math.sin(x / UPM * 4.4 + phase_y)
        out.append((x + dx, y + dy))
    return out


def _glyph_image(
    char: str, variant: Dict[str, Any], em_px: float, stroke_upm: float, wob: int = 0
) -> Image.Image:
    """Render one glyph variant on a transparent canvas.

    The canvas is ``1.4 em`` wide and ``1.0 em`` tall; the glyph origin
    (x=0, baseline) sits at ``origin_x`` / ``baseline`` inside it.
    """

    key = (char, id(variant), round(em_px, 2), round(stroke_upm, 1), wob)
    cached = _glyph_cache.get(key)
    if cached is not None:
        return cached

    em = max(4.0, em_px)
    w = int(math.ceil(em * 1.4 * SS))
    h = int(math.ceil(em * 1.0 * SS))
    origin_x = em * 0.2 * SS
    baseline = em * ASCENT / UPM * SS
    stroke_px = max(1.0, stroke_upm / UPM * em * SS)

    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for stroke in variant.get("strokes") or []:
        pts = [
            (
                origin_x + px / UPM * em * SS,
                baseline - py / UPM * em * SS,
            )
            for px, py in wobble_points(stroke, wob)
        ]
        if not pts:
            continue
        if len(pts) == 1:
            x, y = pts[0]
            r = stroke_px / 2.0
            draw.ellipse((x - r, y - r, x + r, y + r), fill=255)
            continue
        draw.line(pts, fill=255, width=max(1, int(round(stroke_px))), joint="curve")
        # round caps at both ends
        r = stroke_px / 2.0
        for x, y in (pts[0], pts[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=255)

    img = img.resize((max(1, w // SS), max(1, h // SS)), Image.LANCZOS)
    rgba = Image.new("RGBA", img.size, (24, 27, 36, 0))
    rgba.putalpha(img)
    if len(_glyph_cache) > 2400:
        _glyph_cache.clear()
    _glyph_cache[key] = rgba
    return rgba


def _paper_background(
    paper: Dict[str, Any], width_px: int, height_px: int, dpi: float
) -> Image.Image:
    """White page, the uploaded photo if any, or faint printed rules."""

    canvas = Image.new("RGB", (width_px, height_px), (255, 255, 255))
    photo_name = paper.get("photo")
    if photo_name:
        from . import model as hand_model

        path = hand_model.root() / "photos" / os.path.basename(photo_name)
        try:
            photo = Image.open(path).convert("RGB")
            # crop to the analysed box so the page fills the sheet exactly
            box = paper.get("photo_box") or [0, 0, 1, 1]
            w, h = photo.size
            left = int(box[0] * w)
            top = int(box[1] * h)
            right = int(box[2] * w)
            bottom = int(box[3] * h)
            if right > left and bottom > top:
                photo = photo.crop((left, top, right, bottom))
            canvas = photo.resize((width_px, height_px), Image.LANCZOS)
            return canvas
        except (OSError, ValueError):
            pass

    # no photo: draw what the chosen paper looks like when it is blank
    draw = ImageDraw.Draw(canvas)
    rule_color = (208, 214, 226)
    for y_mm in paper.get("rows", {}).get("y_mm") or []:
        y = y_mm / 25.4 * dpi
        if 0 < y < height_px:
            draw.line((0, y, width_px, y), fill=rule_color, width=max(1, int(dpi / 110)))
    cols = paper.get("cols") or None
    if cols and cols.get("pitch_mm"):
        x_mm = float(cols.get("x0_mm") or 0)
        count = int(cols.get("count") or 0)
        pitch = float(cols["pitch_mm"])
        for i in range(count + 1):
            x = (x_mm + i * pitch) / 25.4 * dpi
            if 0 < x < width_px:
                draw.line((x, 0, x, height_px), fill=(226, 231, 240), width=max(1, int(dpi / 140)))
    return canvas


def render_preview(
    layout_result: Dict[str, Any],
    paper: Dict[str, Any],
    chars: Dict[str, List[Dict]],
    stroke: int = 55,
    dpi: float = 120.0,
    max_pages: int = 8,
) -> List[Dict[str, Any]]:
    """Render each page to a small PNG data URL for the studio preview."""

    out: List[Dict[str, Any]] = []
    for page in layout_result.get("pages", [])[:max_pages]:
        width_mm = float(page.get("width_mm") or 210.0)
        height_mm = float(page.get("height_mm") or 297.0)
        width_px = max(60, int(width_mm / 25.4 * dpi))
        height_px = max(60, int(height_mm / 25.4 * dpi))
        canvas = _paper_background(paper, width_px, height_px, dpi)
        px_per_mm = dpi / 25.4

        for item in page.get("items") or []:
            kind = item.get("kind")
            if kind == "char":
                char = item.get("char") or ""
                variants = chars.get(char) or []
                if not variants:
                    # fallback: the system font, in grey, so missing ink is visible
                    font = system_font(max(8, int(float(item.get("em") or 5) * px_per_mm)))
                    if font is not None:
                        draw = ImageDraw.Draw(canvas)
                        draw.text(
                            (float(item["x"]) * px_per_mm, float(item["y"]) * px_per_mm),
                            char,
                            font=font,
                            fill=(120, 120, 130),
                            anchor="ls",
                        )
                    continue
                variant_index = min(int(item.get("variant") or 0), len(variants) - 1)
                em_px = float(item.get("em") or 5.0) * px_per_mm
                glyph = _glyph_image(
                    char, variants[variant_index], em_px, float(stroke), int(item.get("wob") or 0)
                )
                x = float(item["x"]) * px_per_mm
                y = float(item["y"]) * px_per_mm
                origin_x = em_px * 0.2
                baseline = em_px * ASCENT / UPM
                paste_x = x - origin_x
                paste_y = y - baseline
                rot = float(item.get("rot") or 0.0)
                if abs(rot) > 0.05:
                    w0, h0 = glyph.size
                    centre_x = paste_x + w0 / 2.0
                    centre_y = paste_y + h0 / 2.0
                    glyph = glyph.rotate(rot, resample=Image.BICUBIC, expand=True)
                    paste_x = centre_x - glyph.width / 2.0
                    paste_y = centre_y - glyph.height / 2.0
                canvas.paste(glyph, (int(round(paste_x)), int(round(paste_y))), glyph)
            elif kind == "formula":
                from . import formula as formula_mod

                res = formula_mod.render_formula(str(item.get("latex") or ""))
                png = res.get("png") if res.get("ok") else b""
                if png:
                    try:
                        img = Image.open(io.BytesIO(png)).convert("RGBA")
                        target_w = max(1, int(float(item["w"]) * px_per_mm))
                        target_h = max(1, int(float(item["h"]) * px_per_mm))
                        img = img.resize((target_w, target_h), Image.LANCZOS)
                        canvas.paste(
                            img,
                            (int(float(item["x"]) * px_per_mm), int(float(item["y"]) * px_per_mm)),
                            img,
                        )
                    except (OSError, ValueError):
                        pass
            elif kind == "line":
                draw = ImageDraw.Draw(canvas)
                draw.line(
                    (
                        float(item["x1"]) * px_per_mm,
                        float(item["y1"]) * px_per_mm,
                        float(item["x2"]) * px_per_mm,
                        float(item["y2"]) * px_per_mm,
                    ),
                    fill=(120, 126, 140),
                    width=max(1, int(0.25 * px_per_mm)),
                )
            elif kind == "dot":
                draw = ImageDraw.Draw(canvas)
                cx = float(item["x"]) * px_per_mm
                cy = float(item["y"]) * px_per_mm
                r = max(1.0, float(item.get("r") or 0.5) * px_per_mm)
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(70, 74, 88))
            elif kind == "text":
                font = system_font(max(8, int(float(item.get("em") or 5) * px_per_mm)))
                if font is not None:
                    draw = ImageDraw.Draw(canvas)
                    draw.text(
                        (float(item["x"]) * px_per_mm, float(item["y"]) * px_per_mm),
                        str(item.get("text") or ""),
                        font=font,
                        fill=(90, 94, 108),
                        anchor="ls",
                    )

        buffer = io.BytesIO()
        canvas.save(buffer, format="JPEG", quality=84)
        import base64

        out.append(
            {
                "index": int(page.get("index") or 0),
                "width_mm": width_mm,
                "height_mm": height_mm,
                "data": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
            }
        )
    return out


# --------------------------------------------------------------------------
# vector PDF (reportlab)
# --------------------------------------------------------------------------


def _ensure_pdf_fonts() -> None:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    try:
        pdfmetrics.getFont("STSong-Light")
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def render_pdf(
    layout_result: Dict[str, Any],
    paper: Dict[str, Any],
    chars: Dict[str, List[Dict]],
    out_path: str,
    stroke: int = 55,
    show_rules: bool = False,
    show_photo: bool = False,
) -> Dict[str, Any]:
    """Write the pages to a vector PDF and report what went into it."""

    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas as rl_canvas

    _ensure_pdf_fonts()

    pages = layout_result.get("pages") or []
    if not pages:
        raise ValueError("没有可导出的页面")
    page = pages[0]
    page_w_pt = float(page.get("width_mm") or 210.0) * MM
    page_h_pt = float(page.get("height_mm") or 297.0) * MM

    c = rl_canvas.Canvas(out_path, pagesize=(page_w_pt, page_h_pt))
    c.setTitle("oh? 手写稿")
    c.setCreator("oh?")

    form_names: Dict[Tuple[str, int, int], str] = {}
    counter = {"n": 0}

    def glyph_form(char: str, variant_index: int, wob: int = 0) -> Optional[str]:
        variants = chars.get(char) or []
        if not variants:
            return None
        key = (char, min(variant_index, len(variants) - 1), wob)
        name = form_names.get(key)
        if name:
            return name
        counter["n"] += 1
        name = "g%d" % counter["n"]
        variant = variants[key[1]]
        c.beginForm(name, 0, 0, 1500, 1000)
        c.setStrokeColorRGB(0.09, 0.10, 0.14)
        c.setLineWidth(float(stroke))
        c.setLineCap(1)
        c.setLineJoin(1)
        # One path for all strokes of the glyph: skeleton-derived glyphs have
        # hundreds of tiny segments and a separate drawPath per stroke would
        # make the PDF slow to write and needlessly large.
        path = c.beginPath()
        singles: List[Tuple[float, float]] = []
        for stroke_pts in variant.get("strokes") or []:
            pts = [
                (px + 250.0, py + 250.0)
                for px, py in wobble_points(stroke_pts, wob)
            ]
            if not pts:
                continue
            if len(pts) == 1:
                singles.append(pts[0])
                continue
            path.moveTo(pts[0][0], pts[0][1])
            for x, y in pts[1:]:
                path.lineTo(x, y)
        c.drawPath(path, stroke=1, fill=0)
        for x, y in singles:
            c.circle(x, y, float(stroke) / 2.0, stroke=0, fill=1)
        c.endForm()
        form_names[key] = name
        return name

    photo_name = paper.get("photo")
    photo_img = None
    if show_photo and photo_name:
        from . import model as hand_model

        path = hand_model.root() / "photos" / os.path.basename(photo_name)
        if path.exists():
            try:
                img = Image.open(path)
                box = paper.get("photo_box") or [0, 0, 1, 1]
                w, h = img.size
                crop = img.crop(
                    (
                        int(box[0] * w),
                        int(box[1] * h),
                        int(box[2] * w),
                        int(box[3] * h),
                    )
                )
                buf = io.BytesIO()
                crop.convert("RGB").save(buf, format="JPEG", quality=90)
                buf.seek(0)
                photo_img = ImageReader(buf)
            except (OSError, ValueError):
                photo_img = None

    for index, page in enumerate(pages):
        if index:
            c.showPage()
            c.setPageSize((page_w_pt, page_h_pt))
        if photo_img is not None:
            c.drawImage(photo_img, 0, 0, width=page_w_pt, height=page_h_pt, preserveAspectRatio=False)
        elif show_rules:
            c.setStrokeColorRGB(0.88, 0.90, 0.94)
            c.setLineWidth(0.4)
            for y_mm in paper.get("rows", {}).get("y_mm") or []:
                y = page_h_pt - float(y_mm) * MM
                c.line(0, y, page_w_pt, y)

        for item in page.get("items") or []:
            kind = item.get("kind")
            if kind == "char":
                char = item.get("char") or ""
                variants = chars.get(char) or []
                em_mm = float(item.get("em") or 5.0)
                em_pt = em_mm * MM
                x = float(item["x"]) * MM
                baseline = page_h_pt - float(item["y"]) * MM
                if not variants:
                    c.setFont("STSong-Light", max(3.0, em_pt))
                    c.setFillColorRGB(0.45, 0.45, 0.5)
                    c.drawString(x, baseline, char)
                    continue
                variant_index = int(item.get("variant") or 0)
                form = glyph_form(char, variant_index, int(item.get("wob") or 0))
                if form is None:
                    continue
                advance = (variants[min(variant_index, len(variants) - 1)].get("advance") or UPM)
                scale = em_pt / float(UPM)
                sx = float(item.get("sx") or 1.0)
                sy = float(item.get("sy") or 1.0)
                cx = x + (advance / float(UPM)) * em_pt / 2.0
                cy = baseline + (ASCENT + DESCENT) / (2.0 * UPM) * em_pt
                c.saveState()
                c.translate(cx, cy)
                rot = float(item.get("rot") or 0.0)
                if abs(rot) > 0.01:
                    c.rotate(rot)
                c.scale(scale * sx, scale * sy)
                c.translate(-(advance / 2.0 + 250.0), -500.0)
                c.doForm(form)
                c.restoreState()
            elif kind == "formula":
                from . import formula as formula_mod

                res = formula_mod.render_formula(str(item.get("latex") or ""))
                png = res.get("png") if res.get("ok") else b""
                if not png:
                    continue
                try:
                    img = ImageReader(io.BytesIO(png))
                    w = float(item["w"]) * MM
                    h = float(item["h"]) * MM
                    x = float(item["x"]) * MM
                    y = page_h_pt - float(item["y"]) * MM - h
                    c.drawImage(img, x, y, width=w, height=h, mask="auto")
                except (OSError, ValueError):
                    continue
            elif kind == "line":
                c.saveState()
                c.setStrokeColorRGB(0.45, 0.47, 0.53)
                c.setLineWidth(0.5)
                c.line(
                    float(item["x1"]) * MM,
                    page_h_pt - float(item["y1"]) * MM,
                    float(item["x2"]) * MM,
                    page_h_pt - float(item["y2"]) * MM,
                )
                c.restoreState()
            elif kind == "dot":
                c.saveState()
                c.setFillColorRGB(0.24, 0.25, 0.30)
                c.circle(
                    float(item["x"]) * MM,
                    page_h_pt - float(item["y"]) * MM,
                    max(0.3, float(item.get("r") or 0.5) * MM),
                    stroke=0,
                    fill=1,
                )
                c.restoreState()
            elif kind == "text":
                em_pt = float(item.get("em") or 5.0) * MM
                c.setFont("STSong-Light", max(3.0, em_pt * 0.85))
                c.setFillColorRGB(0.35, 0.36, 0.42)
                c.drawString(
                    float(item["x"]) * MM,
                    page_h_pt - float(item["y"]) * MM,
                    str(item.get("text") or ""),
                )

    c.showPage()
    c.save()
    size = os.path.getsize(out_path)
    return {"path": out_path, "pages": len(pages), "bytes": size}
