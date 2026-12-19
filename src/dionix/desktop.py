"""Install/remove desktop app menu entries (Linux .desktop for rofi/menus, Windows Start Menu .lnk)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

_ICON_SRC = Path(__file__).parent / "web" / "icon.svg"


def _find_gui_command() -> str:
    found = shutil.which("dionix-gui")
    if found:
        return found
    sibling = Path(sys.executable).parent / ("dionix-gui.exe" if os.name == "nt" else "dionix-gui")
    if sibling.exists():
        return str(sibling)
    return f"{sys.executable} -m dionix.gui"


def _linux_paths() -> tuple[Path, Path]:
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return (
        data_home / "applications" / "dionix.desktop",
        data_home / "icons" / "hicolor" / "scalable" / "apps" / "dionix.svg",
    )


def _windows_shortcut_path() -> Path:
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Dionix.lnk"


def install_desktop_entry(gui_exec: str | None = None) -> Path:
    cmd = gui_exec or _find_gui_command()
    system = platform.system()

    if system == "Linux":
        desktop_file, icon_file = _linux_paths()
        desktop_file.parent.mkdir(parents=True, exist_ok=True)
        icon_file.parent.mkdir(parents=True, exist_ok=True)
        if _ICON_SRC.exists():
            shutil.copyfile(_ICON_SRC, icon_file)
        desktop_file.write_text(
            "\n".join([
                "[Desktop Entry]",
                "Type=Application",
                "Name=Dionix",
                "GenericName=Media Downloader",
                "Comment=Download media and bulk music from YouTube, Instagram, Pinterest, Facebook, and more",
                f"Exec={cmd}",
                f"Icon={icon_file if icon_file.exists() else 'dionix'}",
                "Terminal=false",
                "Categories=AudioVideo;Network;Utility;",
                "Keywords=youtube;music;download;pinterest;instagram;playlist;",
                "",
            ]),
            encoding="utf-8",
        )
        if shutil.which("update-desktop-database"):
            subprocess.run(["update-desktop-database", str(desktop_file.parent)], check=False, capture_output=True)
        return desktop_file

    if system == "Windows":
        shortcut = _windows_shortcut_path()
        shortcut.parent.mkdir(parents=True, exist_ok=True)
        parts = cmd.split(" ", 1)
        target = parts[0].replace("'", "''")
        args = parts[1].replace("'", "''") if len(parts) > 1 else ""
        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$sc = $ws.CreateShortcut('{str(shortcut).replace(chr(39), chr(39)*2)}'); "
            f"$sc.TargetPath = '{target}'; "
            f"$sc.Arguments = '{args}'; "
            "$sc.Description = 'Dionix Media Downloader'; "
            "$sc.Save()"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "Failed to create Start Menu shortcut.")
        return shortcut

    raise RuntimeError(f"Desktop entry installation is supported on Linux and Windows (detected: {system}).")


def uninstall_desktop_entry() -> list[Path]:
    removed: list[Path] = []
    system = platform.system()
    if system == "Linux":
        desktop_file, icon_file = _linux_paths()
        for path in (desktop_file, icon_file):
            if path.exists():
                path.unlink()
                removed.append(path)
    elif system == "Windows":
        shortcut = _windows_shortcut_path()
        if shortcut.exists():
            shortcut.unlink()
            removed.append(shortcut)
    return removed
