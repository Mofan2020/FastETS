"""Storage for handwriting kits, paper templates and the current session.

Layout under the app data directory::

    handwrite/
        kits/<kit-id>.json      one collected handwriting kit
        papers/<id>.json        one paper template (grid, millimetres)
        photos/<id>.png         the photo a paper template was traced from
        out/                    exported PDFs and font files
        session.json            what the studio last had open

Everything is plain JSON and millimetres; the renderer never guesses.  All
page coordinates use a top-left origin with y pointing *down*, the same way
the photo and the canvas do.  The PDF writer flips them at the very last
step.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .. import config

UPM = 1000
ASCENT = 750
DESCENT = -250

#: default pen radius in font units (5.5 % of an em)
DEFAULT_STROKE = 55

#: how many variants one character may keep
MAX_VARIANTS = 6


def root() -> Path:
    base = config.data_dir() / "handwrite"
    for sub in ("kits", "papers", "photos", "out"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def _new_id(prefix: str) -> str:
    return "{}-{}-{}".format(prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:4])


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    """Write JSON atomically so a crash never leaves half a kit on disk."""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    tmp.write_text(payload, encoding="utf-8")
    os.replace(str(tmp), str(path))


# --------------------------------------------------------------------------
# handwriting kits
# --------------------------------------------------------------------------


def empty_kit(name: str = "我的手写", stroke: int = DEFAULT_STROKE) -> Dict[str, Any]:
    now = time.time()
    return {
        "id": _new_id("kit"),
        "name": name,
        "created": now,
        "updated": now,
        "upm": UPM,
        "stroke": int(stroke),
        "chars": {},
    }


def kit_path(kit_id: str) -> Path:
    return root() / "kits" / (kit_id + ".json")


def load_kit(kit_id: str) -> Optional[Dict[str, Any]]:
    data = _read_json(kit_path(kit_id))
    if not isinstance(data, dict):
        return None
    data.setdefault("chars", {})
    data.setdefault("stroke", DEFAULT_STROKE)
    data.setdefault("upm", UPM)
    return data


def save_kit(kit: Dict[str, Any]) -> None:
    kit["updated"] = time.time()
    _write_json(kit_path(kit["id"]), kit)


def list_kits() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for path in sorted((root() / "kits").glob("*.json")):
        data = _read_json(path, {})
        if not isinstance(data, dict) or "id" not in data:
            continue
        chars = data.get("chars") or {}
        variants = sum(len(v) for v in chars.values())
        items.append(
            {
                "id": data["id"],
                "name": data.get("name") or "未命名",
                "glyph_count": len(chars),
                "variant_count": variants,
                "updated": data.get("updated") or 0,
            }
        )
    items.sort(key=lambda k: k.get("updated") or 0, reverse=True)
    return items


def delete_kit(kit_id: str) -> bool:
    path = kit_path(kit_id)
    if path.exists():
        path.unlink()
        return True
    return False


def create_kit(name: str, stroke: int = DEFAULT_STROKE) -> Dict[str, Any]:
    kit = empty_kit(name, stroke)
    save_kit(kit)
    return kit


def normalize_variant(raw: Dict[str, Any], upm: int = UPM) -> Optional[Dict[str, Any]]:
    """Sanitise one variant received from the canvas.

    A variant is ``{"strokes": [[[x, y], ...], ...]}`` already expressed in
    font units (0..upm horizontally, baseline at y=0, down to ``DESCENT``).
    Malformed variants are dropped instead of stored.
    """

    strokes = raw.get("strokes") if isinstance(raw, dict) else None
    if not isinstance(strokes, list):
        return None
    clean: List[List[List[float]]] = []
    for stroke in strokes:
        if not isinstance(stroke, list) or not stroke:
            continue
        pts: List[List[float]] = []
        for point in stroke:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                x = float(point[0])
                y = float(point[1])
            except (TypeError, ValueError):
                continue
            x = max(-250.0, min(upm + 250.0, x))
            y = max(DESCENT - 250.0, min(ASCENT + 250.0, y))
            pts.append([round(x, 1), round(y, 1)])
        if pts:
            clean.append(pts)
    if not clean:
        return None
    return {"strokes": clean, "advance": int(raw.get("advance") or 0)}


def save_glyph(
    kit_id: str, char: str, variants: Iterable[Dict[str, Any]]
) -> Dict[str, Any]:
    """Replace the variants stored for one character."""

    kit = load_kit(kit_id)
    if kit is None:
        raise KeyError("手写库不存在")
    if not char or len(char) > 2:
        raise ValueError("一次只能保存一个字")
    cleaned = [v for v in (normalize_variant(raw, kit["upm"]) for raw in variants) if v]
    if not cleaned:
        raise ValueError("没有可保存的笔画")
    cleaned = cleaned[:MAX_VARIANTS]
    for variant in cleaned:
        if not variant.get("advance"):
            variant["advance"] = glyph_advance(variant, char, kit["upm"], kit["stroke"])
    kit["chars"][char] = cleaned
    save_kit(kit)
    return {
        "char": char,
        "variants": len(cleaned),
        "glyph_count": len(kit["chars"]),
        "variant_count": sum(len(v) for v in kit["chars"].values()),
    }


def glyph_advance(
    variant: Dict[str, Any], char: str, upm: int = UPM, stroke: int = DEFAULT_STROKE
) -> int:
    """Advance width in font units.

    CJK, full-width punctuation and emoji fill the whole em; everything else
    gets the ink width plus a little air, which is what makes the tiny "i"
    and the wide "m" behave like a real hand.
    """

    if is_full_width(char):
        return upm
    xs = [pt[0] for stroke in variant["strokes"] for pt in stroke]
    if not xs:
        return upm // 2
    ink = max(xs) - min(xs)
    advance = ink + stroke * 2 + upm * 0.10
    return int(max(upm * 0.24, min(upm * 0.96, advance)))


def is_full_width(char: str) -> bool:
    code = ord(char[0]) if char else 0
    if code < 0x2E80:
        return False
    # CJK radicals, kana, CJK unified ideographs, full-width forms, emoji
    return (
        0x2E80 <= code <= 0x9FFF
        or 0xAC00 <= code <= 0xD7AF
        or 0xF900 <= code <= 0xFAFF
        or 0xFE30 <= code <= 0xFE4F
        or 0xFF00 <= code <= 0xFF60
        or 0xFFE0 <= code <= 0xFFE6
        or 0x1F300 <= code <= 0x1FAFF
    )


def glyph_map(kit_id: str) -> Dict[str, List[Dict[str, Any]]]:
    kit = load_kit(kit_id)
    return (kit or {}).get("chars") or {}


# --------------------------------------------------------------------------
# paper templates
# --------------------------------------------------------------------------


def paper_path(paper_id: str) -> Path:
    return root() / "papers" / (paper_id + ".json")


def photo_path(photo_id: str) -> Path:
    return root() / "photos" / (photo_id + ".png")


def load_paper(paper_id: str) -> Optional[Dict[str, Any]]:
    data = _read_json(paper_path(paper_id))
    return data if isinstance(data, dict) else None


def save_paper(paper: Dict[str, Any]) -> None:
    paper["updated"] = time.time()
    _write_json(paper_path(paper["id"]), paper)


def list_papers() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for path in sorted((root() / "papers").glob("*.json")):
        data = _read_json(path, {})
        if not isinstance(data, dict) or "id" not in data:
            continue
        rows = data.get("rows") or {}
        items.append(
            {
                "id": data["id"],
                "name": data.get("name") or "未命名",
                "page_w_mm": data.get("page_w_mm") or 210,
                "page_h_mm": data.get("page_h_mm") or 297,
                "row_count": len(rows.get("y_mm") or []),
                "pitch_mm": rows.get("pitch_mm"),
                "col_count": (data.get("cols") or {}).get("count"),
                "has_photo": bool(data.get("photo")),
                "updated": data.get("updated") or 0,
            }
        )
    items.sort(key=lambda p: p.get("updated") or 0, reverse=True)
    return items


def delete_paper(paper_id: str) -> bool:
    paper = load_paper(paper_id)
    path = paper_path(paper_id)
    if not path.exists():
        return False
    path.unlink()
    photo = (paper or {}).get("photo")
    if photo:
        photo_file = root() / "photos" / Path(photo).name
        try:
            photo_file.unlink()
        except OSError:
            pass
    return True


def blank_paper(
    page_w_mm: float = 210.0,
    page_h_mm: float = 297.0,
    first_y_mm: float = 24.0,
    pitch_mm: float = 10.0,
    count: int = 24,
    name: str = "",
) -> Dict[str, Any]:
    """A ruled paper with no photo behind it."""

    ys = [round(first_y_mm + i * pitch_mm, 2) for i in range(count)]
    return {
        "id": _new_id("paper"),
        "name": name or "A4 横线纸",
        "created": time.time(),
        "page_w_mm": page_w_mm,
        "page_h_mm": page_h_mm,
        "rows": {"y_mm": ys, "pitch_mm": pitch_mm},
        "cols": None,
        "margin_l_mm": 16.0,
        "margin_r_mm": 16.0,
        "photo": None,
        "photo_quad": None,
        "guide": "ruled",
    }


def paper_rows(paper: Dict[str, Any]) -> List[float]:
    rows = (paper.get("rows") or {}).get("y_mm") or []
    return [float(v) for v in rows]


def paper_pitch(paper: Dict[str, Any]) -> float:
    rows = paper_rows(paper)
    if len(rows) >= 2:
        diffs = sorted(b - a for a, b in zip(rows, rows[1:]) if b > a)
        if diffs:
            return diffs[len(diffs) // 2]
    pitch = (paper.get("rows") or {}).get("pitch_mm")
    return float(pitch) if pitch else 10.0


# --------------------------------------------------------------------------
# session
# --------------------------------------------------------------------------


def session_path() -> Path:
    return root() / "session.json"


def load_session() -> Dict[str, Any]:
    data = _read_json(session_path(), {})
    return data if isinstance(data, dict) else {}


def save_session(session: Dict[str, Any]) -> None:
    _write_json(session_path(), session)


# --------------------------------------------------------------------------
# character extraction
# --------------------------------------------------------------------------

#: characters that carry no ink of their own
INVISIBLE = set("\n\r\t ")


def extract_characters(text: str) -> List[str]:
    """Every distinct glyph a piece of Markdown needs, in first-seen order.

    Markdown syntax and maths are stripped first: the person writes letters,
    not asterisks.
    """

    from .doc import plain_text_for_glyphs

    seen: List[str] = []
    used = set()
    for char in plain_text_for_glyphs(text):
        if char in INVISIBLE or char in used:
            continue
        used.add(char)
        seen.append(char)
    return seen


#: a compact set worth collecting before the first real document
COMMON_ASCII = [chr(c) for c in range(0x20, 0x7F)]

PUNCTUATION_CN = list("，。、；：？！“”‘’（）《》……—·【】")


def suggested_characters(include_ascii: bool = True) -> List[str]:
    chars = list(PUNCTUATION_CN)
    if include_ascii:
        chars = COMMON_ASCII + chars
    return chars
