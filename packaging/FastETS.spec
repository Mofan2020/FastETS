# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for FastETS (works on macOS and Windows).

    pyinstaller --noconfirm --clean packaging/FastETS.spec

The UI assets and a static ffmpeg binary are bundled so the produced app runs
without a Python installation and without ffmpeg on the PATH.
"""

import os
import sys
from pathlib import Path

# The formula renderer only ever uses the Agg backend; tell the matplotlib
# hook about it so it does not try to collect the native MacOSX/Cocoa backend.
os.environ.setdefault("MPLBACKEND", "Agg")

ROOT = Path(SPECPATH).parent.resolve()
sys.path.insert(0, str(ROOT))


def read_version() -> str:
    """The version the package carries.

    It is written down in one place, in ``fastets/__init__.py``, and read
    from there.  A version written twice is a version that is wrong in
    one of the two places, and the wrong one is what the person sees
    in the app's about window.
    """
    import re

    text = (ROOT / "fastets" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(
        r"""^__version__\s*(?::\s*str)?\s*=\s*["']([^"']+)["']""",
        text,
        re.M,
    )
    if not match:
        raise SystemExit("[FastETS] fastets/__init__.py 里找不到 __version__")
    return match.group(1)


VERSION = read_version()
print(f"[oh?] version {VERSION}")

datas = [(str(ROOT / "fastets" / "ui" / "web"), "fastets/ui/web")]

# Application icon: macOS wants an .icns, Windows an .ico.
ICON_DIR = ROOT / "packaging" / "icon"
ICNS = ICON_DIR / "FastETS.icns"
ICO = ICON_DIR / "FastETS.ico"
APP_ICON = str(ICNS) if sys.platform == "darwin" and ICNS.exists() else None
EXE_ICON = str(ICO) if sys.platform == "win32" and ICO.exists() else None

# Bundle a static ffmpeg so the app never depends on a system installation.
try:
    import imageio_ffmpeg

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    if Path(ffmpeg_exe).exists():
        datas.append((ffmpeg_exe, "fastets/bin"))
        print(f"[FastETS] bundling ffmpeg: {ffmpeg_exe}")
except Exception as exc:  # pragma: no cover - build environment dependent
    print(f"[FastETS] ffmpeg not bundled: {exc}")

# Bundle the Speex helper (ffmpeg 6+ has no libspeex encoder any more).
for helper_name in ("speexenc_raw", "speexenc_raw.exe"):
    helper = ROOT / "fastets" / "bin" / helper_name
    if helper.exists():
        datas.append((str(helper), "fastets/bin"))
        print(f"[FastETS] bundling speex helper: {helper}")
        break
else:
    print("[FastETS] speex helper missing - run packaging/native/build_speex.sh")

hiddenimports = [
    "webview",
    "requests",
    "urllib3",
    "pyzipper",
    "Crypto",
    "Cryptodome",
    "edge_tts",
]

# The handwriting studio renders formulas through matplotlib's mathtext and
# writes PDFs with reportlab; both load their heavy parts lazily, so name them
# explicitly.  fontTools builds the .ttf export from recorded strokes.
try:
    from PyInstaller.utils.hooks import collect_submodules

    hiddenimports += collect_submodules("fontTools")
except Exception as exc:  # pragma: no cover - build environment dependent
    print(f"[oh?] fontTools submodules not collected: {exc}")

hiddenimports += [
    "matplotlib.mathtext",
    "matplotlib.backends.backend_agg",
    "matplotlib.ft2font",
    "matplotlib.font_manager",
    "reportlab.pdfgen",
    "reportlab.pdfgen.canvas",
    "reportlab.pdfbase",
    "reportlab.pdfbase.ttfonts",
    "reportlab.pdfbase.cidfonts",
]

block_cipher = None

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "pytest",
        "IPython",
        "pydoc_data",
        # The ffmpeg binary is bundled once under fastets/bin (see datas above).
        # imageio_ffmpeg ships an identical ~47 MB copy that would otherwise be
        # collected a second time because audio.py imports it as a fallback.
        "imageio_ffmpeg",
        "PyObjCTest",
        "numpy.f2py",
        "numpy.distutils",
        "numpy.array_api",
        # Only the Agg backend is reachable (formula rendering), so every GUI
        # backend and the doc tools are dead weight inside the bundle.
        "matplotlib.backends.backend_gtk3agg",
        "matplotlib.backends.backend_gtk3cairo",
        "matplotlib.backends.backend_gtk4agg",
        "matplotlib.backends.backend_gtk4cairo",
        "matplotlib.backends.backend_macosx",
        "matplotlib.backends.backend_nbagg",
        "matplotlib.backends.backend_pdf",
        "matplotlib.backends.backend_pgf",
        "matplotlib.backends.backend_ps",
        "matplotlib.backends.backend_qt",
        "matplotlib.backends.backend_qtagg",
        "matplotlib.backends.backend_qtcairo",
        "matplotlib.backends.backend_svg",
        "matplotlib.backends.backend_template",
        "matplotlib.backends.backend_tkagg",
        "matplotlib.backends.backend_webagg",
        "matplotlib.backends.backend_webagg_core",
        "matplotlib.backends.backend_wx",
        "matplotlib.backends.backend_wxagg",
        "matplotlib.backends.qt_editor",
        "matplotlib.testing",
        "matplotlib.tests",
        "matplotlib.sphinxext",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# matplotlib ships the whole CM/STIX font families plus sample datasets and
# style sheets; mathtext only ever loads the DejaVu Sans family, so the rest is
# ~7 MB of dead weight inside the bundle.
_MPL_KEEP_FONTS = {
    # mathtext's default fontset ("dejavusans") loads the Sans family for
    # regular/bold/italic text and the Sans Mono family for \mathtt.
    "DejaVuSans.ttf",
    "DejaVuSans-Bold.ttf",
    "DejaVuSans-Oblique.ttf",
    "DejaVuSans-BoldOblique.ttf",
    "DejaVuSansMono.ttf",
    "DejaVuSansMono-Bold.ttf",
    "DejaVuSansMono-Oblique.ttf",
    "DejaVuSansMono-BoldOblique.ttf",
    # matplotlib 3.11's font manager reaches for this Unicode fallback when a
    # glyph is missing, even if the formula never asks for it.
    "LastResortHE-Regular.ttf",
}


def _keep_data(entry):
    # PyInstaller stores data destinations without a leading slash
    # ("matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf"), so match the plain path.
    name = str(entry[0]).replace("\\", "/")
    if "matplotlib/mpl-data/" not in name:
        return True
    base = name.rsplit("/", 1)[-1]
    if "/fonts/" in name:
        # mathtext probes the Computer Modern set while it builds its font
        # constants even when rendering with DejaVu; those files are ~30 KB
        # each, so keeping them avoids a stream of findfont warnings.
        if base.startswith("cm") and base.endswith(".ttf"):
            return True
        return base in _MPL_KEEP_FONTS
    if any(part in name for part in ("/sample_data/", "/images/", "/stylelib/")):
        return False
    return True


_kept = [entry for entry in a.datas if _keep_data(entry)]
print("[oh?] data files: %d -> %d after pruning matplotlib extras" % (len(a.datas), len(_kept)))
a.datas = _kept

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Oh",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=EXE_ICON,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Oh",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Oh.app",
        icon=APP_ICON,
        bundle_identifier="com.skyc8266.oh",
        version=VERSION,
        info_plist={
            "CFBundleName": "Oh",
            "CFBundleDisplayName": "oh?",
            "LSMinimumSystemVersion": "10.15",
            "NSHighResolutionCapable": True,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
        },
    )
