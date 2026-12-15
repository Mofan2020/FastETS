"""Handwriting studio self-test: storage, photo analysis, layout and exports.

Run with:  python -m tests.handwrite

Everything runs inside a throwaway data directory, so a developer's real
handwriting kits and settings are never touched.
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

FAILURES: List[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f"  -> {detail}" if detail else ""))
    if not condition:
        FAILURES.append(name)


def fake_glyph(seed: int) -> Dict[str, Any]:
    rng = random.Random(seed)
    strokes = []
    for _ in range(3):
        points = [
            [round(rng.uniform(120, 880), 1), round(rng.uniform(-40, 720), 1)]
            for _ in range(5)
        ]
        strokes.append(points)
    return {"strokes": strokes}


def first_line(layout: Dict[str, Any], pitch: float = 10.0) -> List[Dict[str, Any]]:
    page = layout["pages"][0]
    chars = [item for item in page["items"] if item.get("kind") == "char"]
    if not chars:
        return []
    key = lambda item: round(item["y"] / pitch)  # noqa: E731 - jitter moves y ±0.2 mm
    top = min(key(item) for item in chars)
    return sorted((item for item in chars if key(item) == top), key=lambda i: i["x"])


def page_lines(
    layout: Dict[str, Any], index: int = 0, pitch: float = 10.0
) -> Dict[int, List[Dict[str, Any]]]:
    rows: Dict[int, List[Dict[str, Any]]] = {}
    for item in layout["pages"][index]["items"]:
        if item.get("kind") == "char":
            rows.setdefault(round(item["y"] / pitch), []).append(item)
    return rows


def synthetic_photo(rows: int = 20, cols: int = 0) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1240, 1754), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    for i in range(rows):
        y = 150 + i * 70
        draw.line((80, y, 1160, y), fill=(120, 130, 150), width=3)
    for i in range(cols):
        x = 80 + i * 57
        draw.line((x, 150, x, 1480), fill=(150, 150, 160), width=2)
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def main() -> int:
    home = tempfile.mkdtemp(prefix="oh-handwrite-test-")
    os.environ["FASTETS_HOME"] = home
    try:
        from fastets.core import audio  # noqa: F401  (keeps the import graph honest)
        from fastets.handwrite import doc, fontbuild, formula, model, paper, typeset
        from fastets.ui.bridge import FastETSApi

        api = FastETSApi()

        # -- storage ----------------------------------------------------
        print("\n--- storage ---")
        created = api.hw_create_kit("自检手写", 55)
        check("创建手写库", created.get("ok") is True and bool(created["kit"]["id"]))
        kit_id = created["kit"]["id"]
        for char in "你好世界手写测试，。abc123":
            result = api.hw_save_glyph(
                kit_id, char, [fake_glyph(ord(char) * 13 + i) for i in range(3)]
            )
            if not result.get("ok"):
                check(f"保存字形 {char}", False, str(result))
                break
        detail = api.hw_kit_detail(kit_id)
        check("字形数量", detail.get("glyph_count") == len("你好世界手写测试，。abc123"), str(detail.get("glyph_count")))
        check("变体数量", detail.get("variant_count") == len("你好世界手写测试，。abc123") * 3)
        kit = model.load_kit(kit_id)
        check("手写库落盘", kit is not None and kit.get("chars"))

        # -- character extraction --------------------------------------
        print("\n--- extraction ---")
        content = "# 标题\n\n**粗体** 你好，世界！\n\n- 列表 `code`\n\n$$E=mc^{2}$$\n\n行内 $x^2$ 结束。"
        extracted = api.hw_extract_chars(content, kit_id)
        needed = extracted.get("needed") or []
        check("提取到字符", len(needed) > 5, str(needed[:8]))
        for banned in ("#", "*", "`", "$", "\\", "=", "^", "{"):
            check(f"Markdown/公式符号 {banned!r} 不进入字表", banned not in needed)
        check("已有字符不算缺失", "你" not in (extracted.get("missing") or []))

        # -- paper photo analysis --------------------------------------
        print("\n--- paper ---")
        ruled = paper.analyze_photo(synthetic_photo(rows=20), 210, 297)
        check("横线识别成功", ruled.get("ok") is True)
        detected_rows = ruled.get("rows", {}).get("y_mm") or []
        check("识别到 20 条横线", len(detected_rows) == 20, str(len(detected_rows)))
        expected_pitch = 70 / 1754 * 297
        pitch = ruled.get("rows", {}).get("pitch_mm") or 0
        check(
            "行距换算正确（±10%）",
            abs(pitch - expected_pitch) <= expected_pitch * 0.10,
            f"{pitch:.2f} vs {expected_pitch:.2f}",
        )
        check("行线在小图上绘制", bool(ruled.get("preview")))

        grid = paper.analyze_photo(synthetic_photo(rows=20, cols=20), 210, 297)
        cols = grid.get("cols") or {}
        check("格子列识别", int(cols.get("count") or 0) >= 15, str(cols))
        grid_pitch = (cols.get("pitch_mm") or 0)
        check("格宽换算正确（±10%）", abs(grid_pitch - 57 / 1240 * 210) <= 57 / 1240 * 210 * 0.10)

        # HEIC is what an iPhone produces by default; Pillow cannot read it and
        # the studio leans on the system converter (sips) on macOS.
        if sys.platform == "darwin":
            import subprocess
            import tempfile as _tempfile

            with _tempfile.TemporaryDirectory() as tmp:
                png_path = Path(tmp) / "page.png"
                png_path.write_bytes(synthetic_photo(rows=12))
                heic_path = Path(tmp) / "page.heic"
                converted = subprocess.run(
                    ["sips", "-s", "format", "heic", str(png_path), "--out", str(heic_path)],
                    capture_output=True,
                )
                if converted.returncode == 0 and heic_path.exists():
                    heic = paper.analyze_photo(heic_path.read_bytes(), 210, 297)
                    check(
                        "HEIC 照片可识别",
                        heic.get("ok") is True and len(heic["rows"]["y_mm"]) == 12,
                        str(len(heic.get("rows", {}).get("y_mm", []))),
                    )

        # -- layout -----------------------------------------------------
        print("\n--- layout ---")
        blank = model.blank_paper(210, 297, 24, 10, 24)
        check("空白纸张 24 行", len(blank["rows"]["y_mm"]) == 24)
        example = "你好世界，手写测试。"
        blocks = doc.parse_markdown(example)
        layout = typeset.layout(blocks, blank, model.glyph_map(kit_id), {"seed": 11})
        check("排版产生页面", len(layout["pages"]) >= 1)
        check("排版生成字位", layout["stats"]["chars"] == len(example), str(layout["stats"]["chars"]))
        line = first_line(layout)
        check("第一行贴着行基线", bool(line) and abs(line[0]["y"] - 24) <= 1.0, str(line[:1]))

        # wide text wraps; narrow text wraps more
        long_text = "手写测试" * 40
        wide = typeset.layout(
            doc.parse_markdown(long_text), blank, model.glyph_map(kit_id), {"font_scale": 0.6, "seed": 3}
        )
        narrow = typeset.layout(
            doc.parse_markdown(long_text), blank, model.glyph_map(kit_id), {"font_scale": 1.25, "seed": 3}
        )
        wide_per_line = len(first_line(wide))
        narrow_per_line = len(first_line(narrow))
        check(
            "字号变大后每行字变少",
            narrow_per_line < wide_per_line,
            f"{narrow_per_line} < {wide_per_line}",
        )
        check(
            "字号变大后行数变多",
            narrow["stats"]["lines"] > wide["stats"]["lines"],
            f"{narrow['stats']['lines']} > {wide['stats']['lines']}",
        )
        overflowing = typeset.layout(
            doc.parse_markdown("手写测试" * 200),
            blank,
            model.glyph_map(kit_id),
            {"font_scale": 1.2, "seed": 4},
        )
        check("内容超出会续页", len(overflowing["pages"]) > 1, str(len(overflowing["pages"])))

        # seeds are stable and different seeds move glyphs
        a = typeset.layout(doc.parse_markdown(example * 3), blank, model.glyph_map(kit_id), {"seed": 5})
        b = typeset.layout(doc.parse_markdown(example * 3), blank, model.glyph_map(kit_id), {"seed": 5})
        c = typeset.layout(doc.parse_markdown(example * 3), blank, model.glyph_map(kit_id), {"seed": 99})

        def signature(layout_result: Dict[str, Any]) -> List[Any]:
            return [
                (item.get("char"), item.get("variant"), item.get("rot"))
                for item in layout_result["pages"][0]["items"]
                if item.get("kind") == "char"
            ]

        check("同一 seed 排版一致", signature(a) == signature(b))
        check("换 seed 变体变化", signature(a) != signature(c))

        # line-start punctuation never starts a line (hanging punctuation)
        narrow_paper = model.blank_paper(120, 200, 20, 10, 12)
        narrow_paper["cols"] = {"x0_mm": 10, "pitch_mm": 10, "count": 2}
        punctuated = typeset.layout(
            doc.parse_markdown("你好世界，统一测试。"), narrow_paper, model.glyph_map(kit_id), {"seed": 1}
        )
        bad_starts = []
        for rows_map in (
            page_lines(punctuated, index) for index in range(len(punctuated["pages"]))
        ):
            for _, items in rows_map.items():
                left = min(items, key=lambda item: item["x"])
                if left["char"] in "，。！？、；：":
                    bad_starts.append(left["char"])
        check("行首不出现标点", not bad_starts, str(bad_starts))

        # -- synthesis of unwritten characters ---------------------------
        print("\n--- synthesis ---")
        from fastets.handwrite import synth as synth_mod

        if not synth_mod._font_paths():
            # CI runners without any CJK font cannot rasterise a skeleton;
            # synthesis degrades to "leave it in missing", which is tested
            # implicitly by the layout path below.
            print("[SKIP] 缺字合成：本机没有可用的中文字体")
        else:
            small = api.hw_create_kit("合成测试", 55)
            small_id = small["kit"]["id"]
            api.hw_save_glyph(small_id, "你", [fake_glyph(1001)])
            api.hw_save_glyph(small_id, "好", [fake_glyph(1002)])
            synth_layout = typeset.layout(
                doc.parse_markdown("你好，陌生的字。"), blank, model.glyph_map(small_id), {"seed": 2}
            )
            generated = synth_layout.get("generated") or []
            check("未写过的字自动合成", len(generated) >= 3, "".join(generated))
            check("合成后没有缺字", synth_layout.get("missing") == [], str(synth_layout.get("missing")))
            synth_chars = synth_layout.get("synth_chars") or {}
            check(
                "合成字形有笔画且带标记",
                all(v and v[0].get("strokes") and v[0].get("synth") for v in synth_chars.values()),
                str(len(synth_chars)),
            )
        check(
            "排版带 wobble 桶",
            all(
                isinstance(item.get("wob"), int)
                for item in layout["pages"][0]["items"]
                if item.get("kind") == "char"
            ),
        )
        from fastets.handwrite import render as render_mod

        probe_pts = [[100.0, 100.0], [500.0, 400.0], [800.0, 700.0]]
        check(
            "wobble 桶 0 保持原样",
            render_mod.wobble_points(probe_pts, 0) == [(100.0, 100.0), (500.0, 400.0), (800.0, 700.0)],
        )
        check(
            "wobble 同桶稳定、不同桶不同",
            render_mod.wobble_points(probe_pts, 3) == render_mod.wobble_points(probe_pts, 3)
            and render_mod.wobble_points(probe_pts, 3) != render_mod.wobble_points(probe_pts, 4),
        )

        # -- formulas ---------------------------------------------------
        print("\n--- formula ---")
        probe = formula.render_formula("x^{2}+y^{2}=z^{2}", font_pt=12)
        check("公式渲染", probe.get("ok") is True and probe.get("w_mm", 0) > 0, str(probe.get("error")))

        # -- exports ----------------------------------------------------
        print("\n--- exports ---")
        out_pdf = Path(home) / "out.pdf"
        info = __import__(
            "fastets.handwrite.render", fromlist=["render_pdf"]
        ).render_pdf(layout, blank, model.glyph_map(kit_id), str(out_pdf))
        payload = out_pdf.read_bytes()
        check("PDF 已生成", payload.startswith(b"%PDF"), str(len(payload)))
        check("PDF 页数记录", info.get("pages") == len(layout["pages"]))

        font_bytes = fontbuild.build_font("自检手写", model.glyph_map(kit_id), 0, 55)
        from fontTools.ttLib import TTFont

        font = TTFont(io.BytesIO(font_bytes))
        cmap = font.getBestCmap() or {}
        check("TTF 可解析", bool(font.getGlyphOrder()))
        check("TTF cmap 含已采集字符", ord("你") in cmap, str(len(cmap)))

        # -- session ----------------------------------------------------
        print("\n--- session ---")
        api.hw_save_session({"step": "layout", "kit_id": kit_id, "content": "你好"})
        session = model.load_session()
        check("会话保存", session.get("kit_id") == kit_id and session.get("content") == "你好")

        # -- paper template round trip ----------------------------------
        saved = api.hw_save_paper(
            {
                "name": "自检纸张",
                "page_w_mm": 210,
                "page_h_mm": 297,
                "rows": {"y_mm": blank["rows"]["y_mm"], "pitch_mm": 10},
                "cols": None,
                "margin_l_mm": 16,
                "margin_r_mm": 16,
            }
        )
        check("纸张保存", saved.get("ok") is True and saved["paper"].get("id"))
        fetched = api.hw_get_paper(saved["paper"]["id"])
        check("纸张读回", fetched.get("ok") is True and fetched["paper"]["name"] == "自检纸张")
        check("纸张列表", any(p["id"] == saved["paper"]["id"] for p in api.hw_state()["papers"]))

        # exports through the bridge
        bridge_pdf = api.hw_export_pdf(example * 5, blank, kit_id, {"seed": 2})
        check("桥导出 PDF", bridge_pdf.get("ok") is True and os.path.getsize(bridge_pdf["path"]) > 1000)
        bridge_font = api.hw_export_font(kit_id)
        check("桥导出字体", bridge_font.get("ok") is True and len(bridge_font["paths"]) == 3)
    finally:
        shutil.rmtree(home, ignore_errors=True)

    print("\n" + "=" * 60)
    if FAILURES:
        print(f"FAILED {len(FAILURES)}: {', '.join(FAILURES)}")
        return 1
    print("ALL HANDWRITING TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
