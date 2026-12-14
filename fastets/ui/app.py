"""oh? desktop application entry point (pywebview).

oh? is the handwriting studio plus the original FastETS homework assistant.
The package keeps its ``fastets`` import name so data directories, settings
and the homework code stay where they are.
"""

from __future__ import annotations

import http.server
import logging
import os
import socketserver
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Optional

import webview

from .. import config
from .bridge import FastETSApi

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("fastets")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    # Windows consoles use cp1252; never let a Chinese log line kill the app.
    stream = logging.StreamHandler(sys.stderr)
    stream.setLevel(logging.INFO)
    stream.setFormatter(logging.Formatter(LOG_FORMAT))
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass
    logger.addHandler(stream)

    try:
        file_handler = logging.FileHandler(
            config.logs_dir() / "fastets.log", encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
        logger.addHandler(file_handler)
    except OSError:
        pass
    return logger


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass


def start_ui_server(directory: Path) -> tuple[socketserver.TCPServer, int]:
    """Serve the UI over 127.0.0.1 so the browser API is a secure context."""

    class Handler(_QuietHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(directory), **kwargs)

    for _ in range(20):
        try:
            server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            break
        except OSError:
            server = None  # type: ignore[assignment]
    else:  # pragma: no cover
        raise RuntimeError("无法启动本地 UI 服务")

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def run_selftest() -> int:
    """Headless check inside the bundle: imports, formula, layout and PDF.

    ``console=False`` bundles have no stdout on macOS, so the result lands in
    ``<data dir>/selftest.json`` next to a rendered ``selftest.pdf``.  Exit
    code is 0 only when every stage worked.
    """

    import json

    result: dict = {"ok": False, "steps": []}
    try:
        from ..handwrite import doc, formula, model, render, typeset

        result["steps"].append("imports")
        probe = formula.render_formula(r"x^{2}+y^{2}=z^{2}")
        result["formula"] = {"ok": bool(probe.get("ok")), "w_mm": probe.get("w_mm")}
        if not probe.get("ok"):
            raise RuntimeError("公式渲染失败：%s" % probe.get("error"))
        result["steps"].append("formula")

        blocks = doc.parse_markdown(
            "# 自检\n\n这是 oh? 的自检页，公式 $a^{2}+b^{2}=c^{2}$，还有一个没采集的字。\n\n- 列表项"
        )
        paper = model.blank_paper()
        layout = typeset.layout(blocks, paper, {}, {})
        result["pages"] = len(layout["pages"])
        result["chars"] = layout["stats"]["chars"]
        result["missing"] = layout["missing"]
        result["steps"].append("typeset")

        out = config.data_dir() / "selftest.pdf"
        info = render.render_pdf(layout, paper, {}, str(out))
        result["pdf"] = info
        result["steps"].append("pdf")

        payload = out.read_bytes()
        if b"%PDF" not in payload[:16]:
            raise RuntimeError("导出的文件不是 PDF")
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - selftest reports whatever broke
        result["error"] = repr(exc)
    try:
        (config.data_dir() / "selftest.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except OSError:
        pass
    return 0 if result["ok"] else 1


def main(argv: Optional[list] = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])

    if "--selftest" in argv:
        return run_selftest()

    if "--reset-disclaimer" in argv:
        config.reset_disclaimer()
        print("免责声明已重置，下次启动会重新显示。")
        return 0

    logger = setup_logging()
    logger.info("oh? starting, data dir: %s", config.data_dir())

    web_dir = Path(__file__).parent / "web"
    if not web_dir.exists():
        logger.error("UI 资源缺失: %s", web_dir)
        return 1

    server, port = start_ui_server(web_dir)
    url = f"http://127.0.0.1:{port}/index.html"
    logger.info("UI server on %s", url)

    api = FastETSApi(logger=logger)
    window = webview.create_window(
        "oh? · 作业与手写工作台",
        url=url,
        js_api=api,
        width=1180,
        height=820,
        min_size=(940, 640),
        resizable=True,
        confirm_close=False,
        text_select=True,
    )
    api._set_window(window)

    def on_closing():
        try:
            server.shutdown()
        except Exception:
            pass

    window.events.closing += on_closing

    if "--dev" in argv:
        webbrowser.open(url)

    webview.start(debug="--debug" in argv)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
