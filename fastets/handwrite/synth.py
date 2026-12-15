"""Synthesize glyphs for characters the user has not written yet.

The structure of the character comes from a system font (a correct, if plain,
skeleton).  That skeleton is redrawn with what was learned from the user's own
glyphs: how tall they write, how wide, and how their hand slants.  The pen
width is not decided here — the renderer already applies the kit's stroke
width to every glyph, so a synthesized character lands on the same line weight
as a recorded one.

The output has exactly the shape of a recorded glyph
(``{"strokes": [[[x, y], ...], ...], "advance": 1000}``), so the typesetter
and both renderers need no special case for it.

No model, no network: Zhang-Suen thinning on a rasterised system glyph, then
straight segments in the writing's own skin.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .model import UPM, root

# Rasterisation size for skeleton extraction.  At 144 px a 16 px system-font
# stroke is 5-6 Zhang-Suen rounds, which keeps a run under ~15 ms per glyph.
PX = 144

# System fonts with real CJK coverage.  Handwriting-style faces come first:
# the skeleton of a 楷体 glyph already looks like a pen wrote it, while a
# 黑体 skeleton reads as a printer's.  Sans faces are the fallback for
# characters the 楷体 does not cover.
FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Kaiti.ttc",
    "/System/Library/Fonts/Supplemental/Xingkai.ttc",
    "C:/Windows/Fonts/simkai.ttf",  # 楷体
    "/usr/share/fonts/truetype/arphic/ukai.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)

# Recent macOS ships 楷体/行楷 inside MobileAsset packs whose folder names
# carry a hash, so they can only be found by pattern.
FONT_GLOBS = (
    "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/Kaiti.ttc",
    "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/Xingkai.ttc",
)

_cmap_cache: Dict[str, Optional[set]] = {}
_path_cache: Optional[List[str]] = None


def _font_paths() -> List[str]:
    global _path_cache
    if _path_cache is not None:
        return _path_cache
    found: List[str] = []
    import glob as glob_mod

    for pattern in FONT_GLOBS:
        found.extend(sorted(glob_mod.glob(pattern)))
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            found.append(path)
    seen = set()
    ordered = []
    for path in found:
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    _path_cache = ordered
    return ordered


def _cmap_for(path: str) -> Optional[set]:
    if path not in _cmap_cache:
        try:
            from fontTools.ttLib import TTCollection, TTFont

            if path.lower().endswith(".ttc"):
                fonts = TTCollection(path).fonts
                cmap = fonts[0].getBestCmap() or {}
            else:
                cmap = TTFont(path).getBestCmap() or {}
            _cmap_cache[path] = set(cmap.keys())
        except Exception:  # noqa: BLE001 - a broken font check must not block
            _cmap_cache[path] = None
    return _cmap_cache[path]


def _font_for(ch: str) -> Optional[str]:
    """The first font that actually carries this character.

    Without the cmap check a missing character rasterises as the .notdef box
    and the skeleton would come out as a square.
    """

    for path in _font_paths():
        cmap = _cmap_for(path)
        if cmap is None or ord(ch) in cmap:
            return path
    return None


def _render_mask(ch: str, path: str) -> Optional[np.ndarray]:
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype(path, int(PX * 0.78))
    except OSError:
        return None
    img = Image.new("L", (PX, PX), 0)
    try:
        ImageDraw.Draw(img).text((PX // 2, PX // 2), ch, font=font, fill=255, anchor="mm")
    except (ValueError, TypeError):
        return None
    mask = np.asarray(img) > 110
    if int(mask.sum()) < 12:
        return None
    return mask


def _thin(mask: np.ndarray) -> np.ndarray:
    """Zhang-Suen thinning: turn a filled glyph into a 1-px skeleton."""

    img = mask.astype(bool)
    while True:
        changed = False
        for step in (0, 1):
            p = np.pad(img, 1, constant_values=False)
            p2 = p[:-2, 1:-1]  # north
            p3 = p[:-2, 2:]  # north-east
            p4 = p[1:-1, 2:]  # east
            p5 = p[2:, 2:]  # south-east
            p6 = p[2:, 1:-1]  # south
            p7 = p[2:, :-2]  # south-west
            p8 = p[1:-1, :-2]  # west
            p9 = p[:-2, :-2]  # north-west
            ring = [p2, p3, p4, p5, p6, p7, p8, p9]
            b = sum(n.astype(np.uint8) for n in ring)
            a = np.zeros(img.shape, dtype=np.uint8)
            for i in range(8):
                a += (~ring[i] & ring[(i + 1) % 8]).astype(np.uint8)
            if step == 0:
                cond = img & (b >= 2) & (b <= 6) & (a == 1) & ~(p2 & p4 & p6) & ~(p4 & p6 & p8)
            else:
                cond = img & (b >= 2) & (b <= 6) & (a == 1) & ~(p2 & p4 & p8) & ~(p2 & p6 & p8)
            if cond.any():
                img = img & ~cond
                changed = True
        if not changed:
            break
    return img


def _segments(skel: np.ndarray) -> List[Tuple[Tuple[int, int], Tuple[int, int]]]:
    """Every 8-neighbour edge of the skeleton, each emitted once."""

    ys, xs = np.nonzero(skel)
    pts = set(zip(ys.tolist(), xs.tolist()))
    segs: List[Tuple[Tuple[int, int], Tuple[int, int]]] = []
    for y, x in pts:
        # only look east / south so each edge is emitted exactly once
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            if (y + dy, x + dx) in pts:
                segs.append(((x, y), (x + dx, y + dy)))
    return segs


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x2E80 <= code <= 0x9FFF  # radicals, punctuation, kana, ideographs
        or 0xF900 <= code <= 0xFAFF
        or 0xFF00 <= code <= 0xFFEF  # fullwidth forms
        or 0x20000 <= code <= 0x2FA1F
    )


def learn_style(chars: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Measure how this person writes: ink height, width and slant.

    Everything is medians over the recorded glyphs, so a couple of sloppy
    characters cannot pull the numbers around.
    """

    heights: List[float] = []
    widths: List[float] = []
    slants: List[float] = []
    for ch, variants in (chars or {}).items():
        if ch.strip() != ch or not ch.strip():
            continue  # spaces and padded keys carry no shape
        for variant in (variants or [])[:2]:
            pts = [
                p
                for stroke in (variant.get("strokes") or [])
                for p in stroke
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ]
            if len(pts) < 4:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            h = max(ys) - min(ys)
            w = max(xs) - min(xs)
            if h < 120:
                continue  # punctuation and small marks do not set the body size
            heights.append(h)
            widths.append(w)
            my = sum(ys) / len(ys)
            mx = sum(xs) / len(xs)
            den = sum((y - my) ** 2 for y in ys)
            if den > 1.0:
                slope = sum((y - my) * (x - mx) for x, y in zip(xs, ys)) / den
                if abs(slope) < 0.6:
                    slants.append(slope)

    def median(values: List[float], fallback: float) -> float:
        if not values:
            return fallback
        ordered = sorted(values)
        return ordered[len(ordered) // 2]

    return {
        "height": median(heights, 620.0),
        "width": median(widths, 620.0),
        "slant": median(slants, 0.0),
        "samples": len(heights),
    }


def _signature(style: Dict[str, Any]) -> str:
    return "%d-%d" % (
        int(round(float(style.get("height") or 620.0) / 10.0)),
        int(round(float(style.get("slant") or 0.0) * 100)),
    )


def _to_upm(
    x: float, y: float, cx: float, baseline: float, scale: float, slant: float, advance: float
) -> List[float]:
    ux = advance / 2.0 + (x - cx) * scale
    uy = (baseline - y) * scale
    ux += slant * uy
    return [round(ux, 1), round(uy, 1)]


def synthesize(ch: str, style: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return a glyph shaped like a recorded one, or None if it cannot be made."""

    ch = ch.strip()[:1] if ch.strip() else ch
    if not ch or not ch.strip():
        return None
    path = _font_for(ch)
    if path is None:
        return None

    sig = _signature(style)
    cache_file = root() / "synth" / ("%s-%x.json" % (sig, ord(ch)))
    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("strokes"):
                return cached
        except (OSError, ValueError):
            pass

    mask = _render_mask(ch, path)
    if mask is None:
        return None
    segs = _segments(_thin(mask))
    if not segs:
        return None

    xs = [s[0][0] for s in segs] + [s[1][0] for s in segs]
    ys = [s[0][1] for s in segs] + [s[1][1] for s in segs]
    min_x, max_x = float(min(xs)), float(max(xs))
    min_y, max_y = float(min(ys)), float(max(ys))
    w = max(1.0, max_x - min_x)
    h = max(1.0, max_y - min_y)

    target_h = float(style.get("height") or 620.0)
    target_w = float(style.get("width") or 620.0)
    scale = min(target_h / h, target_w * 1.3 / w)
    advance = UPM if _is_cjk(ch) else int(max(360.0, min(1000.0, w * scale + 0.35 * target_h)))
    cx = (min_x + max_x) / 2.0
    baseline = max_y
    slant = float(style.get("slant") or 0.0)

    strokes = [
        [
            _to_upm(a[0], a[1], cx, baseline, scale, slant, advance),
            _to_upm(b[0], b[1], cx, baseline, scale, slant, advance),
        ]
        for a, b in segs
    ]
    glyph = {"strokes": strokes, "advance": advance, "synth": True}

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(glyph), encoding="utf-8")
    except OSError:
        pass
    return glyph
