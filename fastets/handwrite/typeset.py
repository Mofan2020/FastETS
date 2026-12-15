"""Lay a document out onto a paper template.

Inputs are the parsed Markdown blocks, the paper geometry (millimetres), the
handwriting kit (for advance widths and variant counts) and the tuning options
the person set in the studio.  The output is a list of pages, each page a list
of positioned items in the same top-left-origin millimetre space everything
else uses:

* ``char``    - one handwritten glyph with its random-but-seeded wobble
* ``formula`` - a rendered PNG placed by its baseline
* ``line``    - a rule drawn with the pen (Markdown ``---``)
* ``dot``     - a list bullet

Randomness is seeded from the options, so the preview a person approves is
byte-for-byte the page the PDF renders.  "重新抖动" simply changes the seed.

When the paper runs out of ruled lines the layout continues on another copy of
the same page instead of squeezing or clipping: an essay does not get shorter
because the notebook has 24 lines.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import formula
from .doc import Block, Span
from .model import UPM, is_full_width, paper_pitch, paper_rows

#: characters that may not start a line
NO_LINE_START = set("，。、；：？！）】》」』”’…—·%,.;:?!)]}>")
#: characters that may not end a line
NO_LINE_END = set("（【《「『“‘([{<")

DEFAULT_OPTIONS: Dict[str, Any] = {
    "font_scale": 0.84,
    "tracking_mm": 0.0,
    "x_offset_mm": 0.0,
    "y_offset_mm": 0.0,
    "align": "left",  # left | center | justify
    "jitter_mm": 0.14,
    "rotation_deg": 1.1,
    "scale_jitter": 0.018,
    "seed": 7,
}


@dataclass
class Atom:
    """The smallest thing that may not be split: a glyph, a word or a formula."""

    kind: str  # char | word | formula | space
    text: str = ""
    advance_mm: float = 0.0
    formula_res: Optional[Dict[str, object]] = None
    scale: float = 1.0
    draw_w_mm: float = 0.0  # real ink width for formulas (advance adds tracking)


def _char_advance(ch: str, chars: Dict[str, List[Dict]], em_mm: float) -> float:
    variants = chars.get(ch)
    if variants:
        advance = variants[0].get("advance") or UPM
        return float(advance) / UPM * em_mm
    if ch == " ":
        return em_mm * 0.32
    if ch == "\t":
        return em_mm * 0.8
    if is_full_width(ch):
        return em_mm
    return em_mm * 0.55


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "'-_/@&")


def _split_atoms(
    spans: List[Span],
    chars: Dict[str, List[Dict]],
    em_mm: float,
    tracking: float,
    formula_pt: float,
    pitch_mm: float,
) -> List[Atom]:
    atoms: List[Atom] = []
    for span in spans:
        if span.kind == "formula":
            res = formula.render_formula(span.text, font_pt=formula_pt)
            if not res.get("ok"):
                # degrade to a literal so the page still renders
                for ch in "[" + span.text + "]":
                    atoms.append(Atom("char", ch, _char_advance(ch, chars, em_mm) + tracking))
                continue
            w = float(res["w_mm"])
            h = float(res["h_mm"])
            scale = 1.0
            limit = pitch_mm * 1.12
            if h > limit:
                scale = limit / h
                w *= scale
            atoms.append(
                Atom(
                    "formula",
                    span.text,
                    w + tracking * 0.5,
                    formula_res=res,
                    scale=scale,
                    draw_w_mm=w,
                )
            )
            continue
        text = span.text
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == " ":
                j = i
                while j < len(text) and text[j] == " ":
                    j += 1
                count = j - i
                atoms.append(Atom("space", " ", em_mm * 0.32 * min(count, 2) + tracking))
                i = j
                continue
            if _is_word_char(ch):
                j = i
                while j < len(text) and _is_word_char(text[j]):
                    j += 1
                word = text[i:j]
                width = sum(_char_advance(c, chars, em_mm) + tracking for c in word)
                atoms.append(Atom("word", word, width))
                i = j
                continue
            atoms.append(Atom("char", ch, _char_advance(ch, chars, em_mm) + tracking))
            i += 1
    return atoms


def _break_lines(atoms: List[Atom], width_mm: float) -> List[List[Atom]]:
    """Greedy line breaking with the usual CJK line-start/line-end rules."""

    lines: List[List[Atom]] = []
    line: List[Atom] = []
    used = 0.0
    for atom in atoms:
        if atom.kind == "space" and not line:
            continue  # never start a line with a space
        w = atom.advance_mm
        if used + w <= width_mm + 1e-6 or not line:
            line.append(atom)
            used += w
            continue
        if atom.kind == "char" and atom.text in NO_LINE_START:
            # Hanging punctuation: a comma or a closing bracket may sit in the
            # margin instead of starting the next line on its own.  Chinese
            # typesetting expects this, and it is what stops a line ending in
            # one lonely, ugly character.
            line.append(atom)
            used += w
            continue
        # break here; an opening bracket must not dangle at the end of a line,
        # so it travels down to the next line.  Closing punctuation stays at
        # the line end, where it belongs.
        moved: List[Atom] = []
        while line and len(line) > 1:
            last = line[-1]
            if last.kind == "char" and last.text in NO_LINE_END:
                moved.insert(0, line.pop())
            else:
                break
        while line and line[-1].kind == "space":
            used -= line[-1].advance_mm
            line.pop()
        lines.append(line)
        line = []
        used = 0.0
        for m in moved:
            line.append(m)
            used += m.advance_mm
        if atom.kind == "space" and not line:
            continue
        line.append(atom)
        used += w
    if line:
        while line and line[-1].kind == "space":
            line.pop()
        if line:
            lines.append(line)
    return lines


def _measure(line: List[Atom]) -> float:
    return sum(a.advance_mm for a in line)


class _Pages:
    def __init__(self, paper: Dict[str, Any], options: Dict[str, Any]):
        self.paper = paper
        self.options = options
        self.rows = paper_rows(paper)
        if not self.rows:
            from .model import paper_pitch as _pitch

            pitch = _pitch(paper)
            self.rows = [24.0 + i * pitch for i in range(24)]
        self.pages: List[Dict[str, Any]] = []
        self.page: Optional[Dict[str, Any]] = None
        self.row_index = 0
        self._new_page()

    def _new_page(self) -> None:
        self.page = {
            "index": len(self.pages),
            "width_mm": float(self.paper.get("page_w_mm") or 210.0),
            "height_mm": float(self.paper.get("page_h_mm") or 297.0),
            "items": [],
        }
        self.pages.append(self.page)
        self.row_index = 0

    def next_row(self) -> Optional[float]:
        if self.page is None:
            return None
        if self.row_index >= len(self.rows):
            self._new_page()
        if self.row_index >= len(self.rows):
            return None
        y = self.rows[self.row_index] + float(self.options.get("y_offset_mm") or 0.0)
        self.row_index += 1
        return y

    def skip_rows(self, count: int) -> None:
        for _ in range(max(0, count)):
            if self.row_index >= len(self.rows):
                return
            self.row_index += 1


def layout(
    blocks: List[Block],
    paper: Dict[str, Any],
    chars: Dict[str, List[Dict]],
    options: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Position everything on the paper and return pages plus diagnostics."""

    opts = dict(DEFAULT_OPTIONS)
    if options:
        for key, value in options.items():
            if value is not None:
                opts[key] = value
    rng = random.Random(int(opts.get("seed") or 1))

    pitch = paper_pitch(paper) or 10.0
    em_mm = pitch * float(opts.get("font_scale") or 1.0)
    tracking = float(opts.get("tracking_mm") or 0.0)

    cols = paper.get("cols") or None
    if cols and float(cols.get("pitch_mm") or 0) > 0.5 and int(cols.get("count") or 0) > 0:
        width_mm = float(cols["count"]) * float(cols["pitch_mm"])
        x0 = float(cols.get("x0_mm") or paper.get("margin_l_mm") or 16.0)
    else:
        margin_l = float(paper.get("margin_l_mm") or 16.0)
        margin_r = float(paper.get("margin_r_mm") or 16.0)
        page_w = float(paper.get("page_w_mm") or 210.0)
        x0 = margin_l
        width_mm = max(20.0, page_w - margin_l - margin_r)
    x0 += float(opts.get("x_offset_mm") or 0.0)
    if opts.get("align") == "center" and not cols:
        width_mm = width_mm  # centring happens per line below

    pages = _Pages(paper, opts)
    missing: List[str] = []
    seen_missing = set()
    formula_errors: List[str] = []
    stats = {"chars": 0, "lines": 0, "formulas": 0, "synthesized": 0}

    # Characters the kit has never seen are synthesized before layout starts:
    # structure from the system font, proportions and slant from the hand.
    # Everything downstream then treats them like recorded glyphs.
    generated: List[str] = []
    synth_chars: Dict[str, List[Dict[str, Any]]] = {}
    chars = dict(chars or {})
    needed: List[str] = []
    seen_needed = set()
    for block in blocks:
        for span in block.spans:
            if span.kind == "text":
                for ch in span.text:
                    if ch.strip() and ch not in seen_needed:
                        seen_needed.add(ch)
                        needed.append(ch)
    absent = [ch for ch in needed if not chars.get(ch)]
    if absent:
        try:
            from . import synth as synth_mod

            style = synth_mod.learn_style(chars)
            for ch in absent:
                glyph = synth_mod.synthesize(ch, style)
                if glyph:
                    chars[ch] = [glyph]
                    generated.append(ch)
                    synth_chars[ch] = [glyph]
        except Exception:  # noqa: BLE001 - synthesis must never block layout
            pass
    stats["synthesized"] = len(generated)

    formula_pt = max(7.0, em_mm / 25.4 * 72.0 * 0.95)

    def note_missing(ch: str) -> None:
        if ch.strip() and ch not in seen_missing and not chars.get(ch):
            seen_missing.add(ch)
            missing.append(ch)

    def place_line(
        atoms: List[Atom],
        baseline_y: float,
        em_scale: float = 1.0,
        line_em: Optional[float] = None,
        extra_indent_mm: float = 0.0,
    ) -> bool:
        if baseline_y is None:
            return False
        line_width = _measure(atoms)
        align = opts.get("align") or "left"
        start_x = x0 + extra_indent_mm
        if align == "center":
            start_x += max(0.0, (width_mm - line_width) / 2.0)
        x = start_x

        justify_extra = 0.0
        if align == "justify" and line_width < width_mm * 0.995:
            gaps = max(1, sum(1 for a in atoms if a.kind in ("char", "word", "space")))
            justify_extra = (width_mm - line_width) / gaps

        last_char = ""
        last_variant = -1
        for atom in atoms:
            if atom.kind == "space":
                x += atom.advance_mm
                continue
            if atom.kind == "formula":
                res = atom.formula_res or {}
                h = float(res.get("h_mm") or 0.0) * atom.scale
                depth = float(res.get("depth_mm") or 0.0) * atom.scale
                pages.page["items"].append(
                    {
                        "kind": "formula",
                        "latex": atom.text,
                        "x": round(x, 3),
                        "y": round(baseline_y - h + depth, 3),  # top edge, y down
                        "w": round(atom.draw_w_mm or atom.advance_mm, 3),
                        "h": round(h, 3),
                    }
                )
                stats["formulas"] += 1
                x += atom.advance_mm
                continue
            text = atom.text
            for ch in text:
                advance = _char_advance(ch, chars, em_mm) * em_scale
                note_missing(ch)
                if ch.strip():
                    variants = chars.get(ch) or []
                    count = max(1, len(variants))
                    variant = rng.randrange(count)
                    if count > 1 and variant == last_variant and ch == last_char:
                        variant = (variant + 1 + rng.randrange(count - 1)) % count
                    last_variant, last_char = variant, ch
                    rot = rng.uniform(-1.0, 1.0) * float(opts.get("rotation_deg") or 0.0)
                    scale_jitter = 1.0 + rng.uniform(-1.0, 1.0) * float(
                        opts.get("scale_jitter") or 0.0
                    )
                    jitter = float(opts.get("jitter_mm") or 0.0)
                    dx = rng.uniform(-jitter, jitter) if jitter else 0.0
                    dy = rng.uniform(-jitter, jitter) if jitter else 0.0
                    pages.page["items"].append(
                        {
                            "kind": "char",
                            "char": ch,
                            "x": round(x + dx, 3),
                            "y": round(baseline_y + dy, 3),
                            "em": round(em_mm * em_scale, 3),
                            "variant": variant,
                            "rot": round(rot, 3),
                            "sx": round(scale_jitter, 4),
                            "sy": round(scale_jitter, 4),
                            # 0 sits still, 1..7 are elastic warps of the
                            # strokes themselves (see render.wobble_points)
                            "wob": rng.randrange(8),
                        }
                    )
                    stats["chars"] += 1
                x += advance + justify_extra
            if atom.kind == "word":
                x += tracking
        stats["lines"] += 1
        return True

    def block_lines(
        block: Block, em_scale: float, indent_mm: float
    ) -> List[List[Atom]]:
        atoms = _split_atoms(
            block.spans, chars, em_mm * em_scale, tracking, formula_pt * em_scale, pitch
        )
        usable = max(10.0, width_mm - indent_mm)
        return _break_lines(atoms, usable)

    for block in blocks:
        if block.kind == "rule":
            y = pages.next_row()
            if y is None:
                continue
            pages.page["items"].append(
                {
                    "kind": "line",
                    "x1": round(x0, 3),
                    "y1": round(y - em_mm * 0.3, 3),
                    "x2": round(x0 + width_mm, 3),
                    "y2": round(y - em_mm * 0.3, 3),
                }
            )
            continue

        if block.kind == "math":
            # centred display maths, given a row of its own
            res = formula.render_formula(
                block.spans[0].text if block.spans else "",
                font_pt=formula_pt,
            )
            y = pages.next_row()
            if y is None:
                continue
            if not res.get("ok"):
                formula_errors.append(block.spans[0].text if block.spans else "")
                continue
            w = float(res["w_mm"])
            h = float(res["h_mm"])
            depth = float(res["depth_mm"])
            scale = 1.0
            limit = pitch * 2.1
            if h > limit:
                scale = limit / h
                w *= scale
            pages.page["items"].append(
                {
                    "kind": "formula",
                    "latex": block.spans[0].text if block.spans else "",
                    "x": round(x0 + max(0.0, (width_mm - w) / 2.0), 3),
                    "y": round(y - h + depth, 3),
                    "w": round(w, 3),
                    "h": round(h, 3),
                }
            )
            stats["formulas"] += 1
            continue

        if block.kind in ("h1", "h2", "h3"):
            if block.kind == "h1":
                em_scale = 1.45
                before, after = 1, 1
            elif block.kind == "h2":
                em_scale = 1.22
                before, after = 1, 0
            else:
                em_scale = 1.08
                before, after = 0, 0
            pages.skip_rows(before)
            lines = block_lines(block, em_scale, 0.0)
            if block.kind != "h1":
                # heading baseline sits on the row, but the glyphs are taller
                pass
            for line in lines:
                y = pages.next_row()
                place_line(line, y, em_scale=em_scale)
            pages.skip_rows(after)
            continue

        if block.kind == "quote":
            lines = block_lines(block, 1.0, em_mm * 1.2)
            for line in lines:
                y = pages.next_row()
                if y is None:
                    break
                pages.page["items"].append(
                    {
                        "kind": "line",
                        "x1": round(x0 + em_mm * 0.35, 3),
                        "y1": round(y - em_mm * 0.75, 3),
                        "x2": round(x0 + em_mm * 0.35, 3),
                        "y2": round(y - em_mm * 0.1, 3),
                    }
                )
                place_line(line, y, extra_indent_mm=em_mm * 1.2)
            continue

        if block.kind == "li":
            indent = em_mm * (1.4 + 1.6 * block.indent)
            y = pages.next_row()
            if y is None:
                continue
            if block.ordered:
                # the marker is written with the fallback font rather than ink
                pages.page["items"].append(
                    {
                        "kind": "text",
                        "text": block.marker,
                        "x": round(x0 + indent * 0.25, 3),
                        "y": round(y, 3),
                        "em": round(em_mm * 0.8, 3),
                    }
                )
            else:
                pages.page["items"].append(
                    {
                        "kind": "dot",
                        "x": round(x0 + indent * 0.55, 3),
                        "y": round(y - em_mm * 0.22, 3),
                        "r": round(max(0.6, em_mm * 0.055), 3),
                    }
                )
            first = True
            remaining = block
            lines = block_lines(block, 1.0, indent)
            for line in lines:
                target_y = y if first else pages.next_row()
                first = False
                if target_y is None:
                    break
                place_line(line, target_y, extra_indent_mm=indent)
            continue

        # plain paragraph
        lines = block_lines(block, 1.0, 0.0)
        for line in lines:
            y = pages.next_row()
            if y is None:
                break
            place_line(line, y)

    # drop a trailing empty page produced by page-break bookkeeping
    if len(pages.pages) > 1 and not pages.pages[-1]["items"]:
        pages.pages.pop()

    return {
        "pages": pages.pages,
        "missing": missing,
        "generated": generated,
        # only the synthesized glyphs, so callers can render them without
        # carrying the whole kit around; the full map stays on disk
        "synth_chars": synth_chars,
        "formula_errors": formula_errors,
        "stats": stats,
        "options": opts,
        "paper_size": [
            float(paper.get("page_w_mm") or 210.0),
            float(paper.get("page_h_mm") or 297.0),
        ],
    }
