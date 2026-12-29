# PyInstaller spec: builds BOTH `dionix` (CLI) and `dionix-gui` (GUI) sharing one runtime bundle.
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

datas = [
    (str(SRC / "dionix" / "web"), "dionix/web"),
    *collect_data_files("yt_dlp"),
    *collect_data_files("yt_dlp_ejs"),
    *collect_data_files("gallery_dl"),
    *collect_data_files("certifi"),
]
hiddenimports = [
    *collect_submodules("yt_dlp.extractor"),
    *collect_submodules("yt_dlp_ejs"),
    *collect_submodules("gallery_dl.extractor"),
]

cli_a = Analysis(
    [str(ROOT / "packaging" / "entry_cli.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=hiddenimports,
    noarchive=False,
)
gui_a = Analysis(
    [str(ROOT / "packaging" / "entry_gui.py")],
    pathex=[str(SRC)],
    datas=datas,
    hiddenimports=hiddenimports,
    noarchive=False,
)

cli_pyz = PYZ(cli_a.pure)
gui_pyz = PYZ(gui_a.pure)

cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="dionix",
    console=True,
)
gui_exe = EXE(
    gui_pyz,
    gui_a.scripts,
    [],
    exclude_binaries=True,
    name="dionix-gui",
    console=sys.platform != "win32",
)

coll = COLLECT(
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    gui_exe,
    gui_a.binaries,
    gui_a.datas,
    strip=False,
    upx=False,
    name="dionix",
)
