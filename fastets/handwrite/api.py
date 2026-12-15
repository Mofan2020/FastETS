"""The pywebview bridge for the handwriting studio.

Mixed into :class:`fastets.ui.bridge.FastETSApi`, so the web page calls these
as ``window.pywebview.api.hw_*`` exactly like the existing homework methods.
Each method is synchronous; pywebview runs API calls off the UI thread.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import doc as doc_mod
from . import fontbuild, formula, model, paper as paper_mod, render, typeset

_warm_lock = threading.Lock()
_warmed = {"done": False}


def _decode_data_url(data: str) -> bytes:
    text = (data or "").strip()
    if "," in text and text.split(",", 1)[0].startswith("data:"):
        text = text.split(",", 1)[1]
    try:
        return base64.b64decode(text)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("图片数据不完整：%s" % exc) from exc


def _safe_filename(name: str, fallback: str = "handwriting") -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.-]+", "-", (name or "").strip())
    cleaned = cleaned.strip(".-") or fallback
    return cleaned[:48]


class HandwriteMixin:
    """Handwriting methods; expects ``_ok`` / ``_fail`` from the host class."""

    # -- provided by the host (FastETSApi) ---------------------------

    def _ok(self, **extra: Any) -> Dict[str, Any]:  # pragma: no cover - overridden
        raise NotImplementedError

    def _fail(self, message: str, **extra: Any) -> Dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    # -- helpers ------------------------------------------------------

    def _hw_warm(self) -> None:
        with _warm_lock:
            if _warmed["done"]:
                return
            _warmed["done"] = True
        threading.Thread(target=formula.warm_up, daemon=True).start()

    def _hw_chars(self, kit_id: str) -> Dict[str, List[Dict]]:
        kit = model.load_kit(kit_id) if kit_id else None
        return (kit or {}).get("chars") or {}

    def _hw_stroke(self, kit_id: str) -> int:
        kit = model.load_kit(kit_id) if kit_id else None
        return int((kit or {}).get("stroke") or model.DEFAULT_STROKE)

    # -- state --------------------------------------------------------

    def hw_state(self) -> Dict[str, Any]:
        self._hw_warm()
        session = model.load_session()
        return self._ok(
            kits=model.list_kits(),
            papers=model.list_papers(),
            session=session,
            page_sizes=self.hw_page_sizes(),
        )

    def hw_page_sizes(self) -> List[Dict[str, Any]]:
        return [
            {"name": "A4", "w": 210, "h": 297},
            {"name": "A5", "w": 148, "h": 210},
            {"name": "B5", "w": 176, "h": 250},
            {"name": "16K", "w": 185, "h": 260},
            {"name": "Letter", "w": 216, "h": 279},
        ]

    def hw_save_session(self, session: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(session, dict):
            return self._fail("会话数据不合法")
        model.save_session(session)
        return self._ok()

    # -- kits ---------------------------------------------------------

    def hw_create_kit(self, name: str = "", stroke: int = 0) -> Dict[str, Any]:
        kit = model.create_kit(name or "我的手写", int(stroke or model.DEFAULT_STROKE))
        return self._ok(kit={"id": kit["id"], "name": kit["name"], "stroke": kit["stroke"]})

    def hw_rename_kit(self, kit_id: str, name: str) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        kit["name"] = (name or "").strip() or kit["name"]
        model.save_kit(kit)
        return self._ok(name=kit["name"])

    def hw_set_kit_stroke(self, kit_id: str, stroke: int) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        kit["stroke"] = max(10, min(140, int(stroke)))
        model.save_kit(kit)
        return self._ok(stroke=kit["stroke"])

    def hw_delete_kit(self, kit_id: str) -> Dict[str, Any]:
        return self._ok(deleted=model.delete_kit(kit_id))

    def hw_kit_detail(self, kit_id: str) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        chars = kit.get("chars") or {}
        entries = []
        for char in sorted(chars):
            entries.append({"char": char, "variants": len(chars[char])})
        return self._ok(
            id=kit["id"],
            name=kit.get("name") or "我的手写",
            stroke=int(kit.get("stroke") or model.DEFAULT_STROKE),
            entries=entries,
            glyph_count=len(chars),
            variant_count=sum(len(v) for v in chars.values()),
        )

    def hw_save_glyph(self, kit_id: str, char: str, variants: List[Dict[str, Any]]) -> Dict[str, Any]:
        try:
            result = model.save_glyph(kit_id, char, variants or [])
        except (KeyError, ValueError) as exc:
            return self._fail(str(exc))
        return self._ok(**result)

    def hw_delete_glyph(self, kit_id: str, char: str) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        kit.get("chars", {}).pop(char, None)
        model.save_kit(kit)
        return self._ok(glyph_count=len(kit.get("chars") or {}))

    def hw_extract_chars(self, content: str, kit_id: str = "") -> Dict[str, Any]:
        needed = model.extract_characters(content or "")
        have = set(self._hw_chars(kit_id).keys()) if kit_id else set()
        missing = [c for c in needed if c not in have]
        return self._ok(
            needed=needed,
            missing=missing,
            have_count=sum(1 for c in needed if c in have),
        )

    def hw_suggest_chars(self, include_ascii: bool = True) -> Dict[str, Any]:
        return self._ok(chars=model.suggested_characters(bool(include_ascii)))

    def hw_export_kit(self, kit_id: str) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        out = model.root() / "out" / (_safe_filename(kit["name"]) + "-kit.json")
        model._write_json(out, kit)
        return self._ok(path=str(out))

    def hw_import_kit(self, json_text: str) -> Dict[str, Any]:
        import json

        try:
            data = json.loads(json_text)
        except ValueError as exc:
            return self._fail("这不是有效的备份文件：%s" % exc)
        if not isinstance(data, dict) or not isinstance(data.get("chars"), dict):
            return self._fail("备份里没有字形数据")
        kit = model.empty_kit(str(data.get("name") or "导入的手写"))
        kit["chars"] = {}
        upm = int(data.get("upm") or model.UPM)
        for char, variants in (data.get("chars") or {}).items():
            if not isinstance(variants, list):
                continue
            cleaned = [v for v in (model.normalize_variant(raw, upm) for raw in variants) if v]
            if cleaned:
                kit["chars"][str(char)] = cleaned
        kit["stroke"] = int(data.get("stroke") or model.DEFAULT_STROKE)
        model.save_kit(kit)
        return self._ok(kit={"id": kit["id"], "name": kit["name"]}, glyph_count=len(kit["chars"]))

    def hw_export_font(self, kit_id: str) -> Dict[str, Any]:
        kit = model.load_kit(kit_id)
        if kit is None:
            return self._fail("手写库不存在")
        chars = kit.get("chars") or {}
        if not chars:
            return self._fail("还没有采到任何字")
        fonts = fontbuild.build_all_variants(
            kit.get("name") or "oh Hand", chars, int(kit.get("stroke") or model.DEFAULT_STROKE)
        )
        out_dir = model.root() / "out"
        base = _safe_filename(kit.get("name") or "oh-hand")
        paths: List[str] = []
        for index, payload in enumerate(fonts):
            title = base if index == 0 else "%s-%d" % (base, index + 1)
            path = out_dir / (title + ".ttf")
            path.write_bytes(payload)
            paths.append(str(path))
        return self._ok(paths=paths, variants=len(fonts))

    # -- papers -------------------------------------------------------

    def hw_analyze_paper(
        self, image_data: str, page_w_mm: float = 210.0, page_h_mm: float = 297.0
    ) -> Dict[str, Any]:
        try:
            raw = _decode_data_url(image_data)
        except ValueError as exc:
            return self._fail(str(exc))
        result = paper_mod.analyze_photo(raw, float(page_w_mm), float(page_h_mm))
        if not result.get("ok"):
            payload = {k: v for k, v in result.items() if k != "ok"}
            return self._fail("；".join(result.get("notes") or ["图片分析失败"]), **payload)
        # keep a normalised copy of the photo for later previews and the PDF
        try:
            from PIL import Image

            image = paper_mod.open_image(raw)
            if max(image.size) > 2200:
                scale = 2200.0 / max(image.size)
                image = image.resize(
                    (int(image.width * scale), int(image.height * scale)), Image.LANCZOS
                )
            token = hashlib.sha1(raw).hexdigest()[:16]
            target = model.root() / "photos" / (token + ".png")
            image.convert("RGB").save(target, format="PNG")
            result["photo_token"] = token
        except Exception:  # noqa: BLE001 - a broken photo only loses the backdrop
            result["photo_token"] = ""
        payload = {k: v for k, v in result.items() if k != "ok"}
        return self._ok(**payload)

    def hw_save_paper(self, paper: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(paper, dict):
            return self._fail("纸张数据不合法")
        paper = dict(paper)
        paper.setdefault("id", model._new_id("paper"))
        paper.setdefault("created", time.time())
        rows = paper.get("rows") or {}
        ys = [float(v) for v in (rows.get("y_mm") or []) if isinstance(v, (int, float))]
        ys = sorted(y for y in ys if 0 < y < float(paper.get("page_h_mm") or 297))
        paper["rows"] = {
            "y_mm": [round(y, 2) for y in ys],
            "pitch_mm": rows.get("pitch_mm"),
        }
        token = paper.pop("photo_token", None)
        if token:
            src = model.root() / "photos" / (os.path.basename(str(token)) + ".png")
            if src.exists():
                dst = model.root() / "photos" / (paper["id"] + ".png")
                try:
                    if dst.exists():
                        dst.unlink()
                    src.replace(dst)
                    paper["photo"] = dst.name
                except OSError:
                    paper["photo"] = src.name
        if not paper.get("name"):
            paper["name"] = "纸张 %d×%dmm" % (
                int(paper.get("page_w_mm") or 210),
                int(paper.get("page_h_mm") or 297),
            )
        model.save_paper(paper)
        return self._ok(paper={k: v for k, v in paper.items() if k != "preview"})

    def hw_delete_paper(self, paper_id: str) -> Dict[str, Any]:
        return self._ok(deleted=model.delete_paper(paper_id))

    def hw_get_paper(self, paper_id: str) -> Dict[str, Any]:
        """One saved paper plus a small JPEG of its photo for the stage."""

        paper = model.load_paper(paper_id)
        if paper is None:
            return self._fail("纸张不存在")
        image = ""
        photo = paper.get("photo")
        if photo:
            path = model.root() / "photos" / os.path.basename(str(photo))
            if path.exists():
                try:
                    from PIL import Image

                    img = Image.open(path).convert("RGB")
                    img.thumbnail((900, 900), Image.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=82)
                    image = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                except (OSError, ValueError):
                    image = ""
        return self._ok(paper=paper, image=image)

    def hw_blank_paper(
        self,
        page_w_mm: float = 210.0,
        page_h_mm: float = 297.0,
        first_y_mm: float = 24.0,
        pitch_mm: float = 10.0,
        count: int = 24,
        name: str = "",
        cols: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        paper = model.blank_paper(
            float(page_w_mm),
            float(page_h_mm),
            float(first_y_mm),
            float(pitch_mm),
            int(count),
            name,
        )
        if cols and cols.get("count"):
            paper["cols"] = {
                "x0_mm": float(cols.get("x0_mm") or 15),
                "pitch_mm": float(cols.get("pitch_mm") or 10),
                "count": int(cols.get("count") or 0),
            }
            paper["guide"] = "grid"
        model.save_paper(paper)
        return self._ok(paper=paper)

    def hw_rebuild_rows(
        self, paper: Dict[str, Any], first_y_mm: float, pitch_mm: float, count: int
    ) -> Dict[str, Any]:
        paper = dict(paper or {})
        page_h = float(paper.get("page_h_mm") or 297.0)
        rows = paper_mod.rows_from_geometry(float(first_y_mm), float(pitch_mm), int(count), page_h)
        paper["rows"] = {"y_mm": rows, "pitch_mm": float(pitch_mm)}
        return self._ok(paper=paper)

    # -- typesetting --------------------------------------------------

    def _hw_layout(
        self, content: str, paper: Dict[str, Any], kit_id: str, options: Dict[str, Any]
    ) -> Dict[str, Any]:
        blocks = doc_mod.parse_markdown(content or "")
        chars = self._hw_chars(kit_id)
        return typeset.layout(blocks, paper or {}, chars, options or {})

    def _hw_render_chars(
        self, kit_id: str, result: Dict[str, Any]
    ) -> Dict[str, List[Dict]]:
        """The kit's glyphs plus anything layout synthesized along the way."""

        chars = dict(self._hw_chars(kit_id))
        synth_chars = result.get("synth_chars")
        if isinstance(synth_chars, dict):
            chars.update(synth_chars)
        return chars

    def hw_typeset(
        self,
        content: str,
        paper: Dict[str, Any],
        kit_id: str = "",
        options: Optional[Dict[str, Any]] = None,
        preview_pages: int = 4,
        preview_dpi: float = 108.0,
    ) -> Dict[str, Any]:
        self._hw_warm()
        try:
            result = self._hw_layout(content, paper, kit_id, options or {})
            chars = self._hw_render_chars(kit_id, result)
            previews = render.render_preview(
                result,
                paper or {},
                chars,
                self._hw_stroke(kit_id),
                dpi=float(preview_dpi),
                max_pages=max(1, int(preview_pages)),
            )
        except Exception as exc:  # noqa: BLE001 - surface it in the studio
            return self._fail("排版失败：%s" % exc)
        total = len(result["pages"])
        return self._ok(
            page_count=total,
            preview=previews,
            preview_more=max(0, total - len(previews)),
            missing=result["missing"][:100],
            missing_count=len(result["missing"]),
            formula_errors=result["formula_errors"],
            stats=result["stats"],
        )

    def hw_export_pdf(
        self,
        content: str,
        paper: Dict[str, Any],
        kit_id: str = "",
        options: Optional[Dict[str, Any]] = None,
        show_rules: bool = False,
        show_photo: bool = False,
    ) -> Dict[str, Any]:
        self._hw_warm()
        try:
            result = self._hw_layout(content, paper, kit_id, options or {})
            chars = self._hw_render_chars(kit_id, result)
            out_dir = model.root() / "out"
            stamp = time.strftime("%Y%m%d-%H%M%S")
            path = out_dir / ("oh-handwriting-%s.pdf" % stamp)
            info = render.render_pdf(
                result,
                paper or {},
                chars,
                str(path),
                self._hw_stroke(kit_id),
                show_rules=bool(show_rules),
                show_photo=bool(show_photo),
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail("导出失败：%s" % exc)
        return self._ok(path=info["path"], pages=info["pages"], bytes=info["bytes"])

    def hw_print_pdf(self, path: str) -> Dict[str, Any]:
        target = str(path or "").strip()
        if not target or not os.path.exists(target):
            return self._fail("PDF 文件不存在，先导出一次")
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-a", "Preview", target])
            elif os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", target])
        except Exception as exc:  # noqa: BLE001
            return self._fail("打不开打印预览：%s" % exc)
        return self._ok(path=target)

    def hw_reveal(self, path: str) -> Dict[str, Any]:
        target = str(path or "").strip()
        if not target or not os.path.exists(target):
            return self._fail("文件不存在")
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", target])
            elif os.name == "nt":
                subprocess.Popen(["explorer", "/select,", target])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(target) or "."])
        except Exception as exc:  # noqa: BLE001
            return self._fail("打不开文件夹：%s" % exc)
        return self._ok()

    def hw_open_file(self, path: str) -> Dict[str, Any]:
        target = str(path or "").strip()
        if not target or not os.path.exists(target):
            return self._fail("文件不存在")
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", target])
            elif os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", target])
        except Exception as exc:  # noqa: BLE001
            return self._fail("打不开文件：%s" % exc)
        return self._ok()
