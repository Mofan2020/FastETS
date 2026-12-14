"""Render a LaTeX-ish formula to a transparent PNG through matplotlib.

Only matplotlib's ``mathtext`` is used - no TeX installation, no network.
It covers what ends up on a homework sheet: fractions, roots, sub/superscripts,
Greek letters, sums, integrals, matrices are *not* covered and degrade to an
error marker the typesetter can show as plain text.

The import of matplotlib is lazy (a second or so) and its cache directory is
redirected into the app's data directory so a packaged, read-only app never
tries to write next to its own executable.
"""

from __future__ import annotations

import io
import os
import threading
from typing import Dict, Optional, Tuple

from .. import config

_lock = threading.Lock()
_parser = None
_cache: Dict[Tuple[str, int], Dict[str, object]] = {}
_CACHE_LIMIT = 400


def _ensure_parser():
    global _parser
    if _parser is not None:
        return _parser
    os.environ.setdefault("MPLCONFIGDIR", str(config.data_dir() / "matplotlib"))
    import matplotlib

    matplotlib.use("Agg", force=True)
    from matplotlib.mathtext import MathTextParser

    _parser = MathTextParser("agg")
    return _parser


def render_formula(latex: str, font_pt: float = 12.0, dpi: int = 300) -> Dict[str, object]:
    """Render ``latex`` and return PNG bytes plus millimetre dimensions.

    ``height_mm`` includes the descenders; ``depth_mm`` is how far the ink
    reaches below the baseline.  The typesetter places formulas by baseline so
    an inline fraction sits correctly inside a line of handwriting.
    """

    key = (latex.strip(), int(round(font_pt * 2)))
    with _lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached

    result: Dict[str, object] = {"ok": False, "png": b"", "w_mm": 0.0, "h_mm": 0.0, "depth_mm": 0.0}
    try:
        from matplotlib.font_manager import FontProperties

        parser = _ensure_parser()
        prop = FontProperties(size=float(font_pt))
        parsed = parser.parse("$" + latex.strip() + "$", dpi=dpi, prop=prop)
        # matplotlib < 3.11 returns (w, h, depth, image, glyphs);
        # 3.11+ returns a RasterParse of (ox, oy, w, h, depth, image)
        if isinstance(parsed, tuple) and len(parsed) == 6:
            _ox, _oy, width, height, depth, image = parsed
        else:
            width, height, depth, image, _glyphs = parsed
        width = int(round(float(width)))
        height = int(round(float(height)))
        depth = float(depth)
        if image is None or width <= 0 or height <= 0:
            raise ValueError("空公式")
        from PIL import Image

        arr = image
        # trust the bitmap's own shape: mathtext's float w/h can round a pixel off
        height, width = int(arr.shape[0]), int(arr.shape[1])
        if getattr(arr, "ndim", 2) == 3:
            alpha = arr[:, :, 0]
        elif getattr(arr, "ndim", 2) == 4:
            alpha = arr[:, :, 3]
        else:
            alpha = arr
        alpha_img = Image.fromarray(alpha).convert("L")
        rgba = Image.new("RGBA", (width, height), (16, 19, 28, 255))
        rgba.putalpha(alpha_img)
        buffer = io.BytesIO()
        rgba.save(buffer, format="PNG", optimize=True)
        mm_per_px = 25.4 / float(dpi)
        result = {
            "ok": True,
            "png": buffer.getvalue(),
            "w_mm": round(width * mm_per_px, 3),
            "h_mm": round(height * mm_per_px, 3),
            "depth_mm": round(depth * mm_per_px, 3),
        }
    except Exception as exc:  # noqa: BLE001 - a bad formula is user input
        result["error"] = str(exc)
        # failures are not cached: the first call may race the font cache build
        return result

    with _lock:
        if len(_cache) > _CACHE_LIMIT:
            _cache.clear()
        _cache[key] = result
    return result


def warm_up() -> None:
    """Import matplotlib on a background thread so the first export is quick."""

    try:
        _ensure_parser()
    except Exception:  # noqa: BLE001 - a missing matplotlib only disables formulas
        pass


def formula_error_note(latex: str, exc: Optional[str] = None) -> str:
    return "公式无法渲染：%s" % (exc or latex[:40])
