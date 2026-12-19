"""Runtime checks and cross-platform install hints."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def is_termux() -> bool:
    return "com.termux" in os.environ.get("PREFIX", "") or bool(os.environ.get("TERMUX_VERSION"))


def is_android() -> bool:
    return is_termux() or bool(os.environ.get("DIONIX_ANDROID"))


def default_download_dir() -> Path:
    env_dir = os.environ.get("DIONIX_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    if is_termux() and (Path.home() / "storage" / "downloads").exists():
        return Path.home() / "storage" / "downloads" / "dionix"
    return Path.home() / "Downloads" / "dionix"


def detect_os() -> str:
    if is_android() and not is_termux():
        return "Android (App)"
    if is_termux():
        return "Android (Termux)"
    if platform.system() == "Linux":
        os_release = Path("/etc/os-release")
        if os_release.exists():
            for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def _module_version(name: str) -> str | None:
    try:
        mod = __import__(name)
    except ImportError:
        return None
    ver = getattr(mod, "__version__", None)
    if isinstance(ver, str):
        return ver
    inner = getattr(getattr(mod, "version", None), "__version__", None)
    return inner if isinstance(inner, str) else "installed"


def _cmd_first_line(cmd: list[str]) -> str | None:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        lines = (res.stdout or res.stderr).strip().splitlines()
        return lines[0] if lines else None
    except (OSError, subprocess.SubprocessError):
        return None


def ffmpeg_bin() -> str | None:
    """Return configured DIONIX_FFMPEG binary (e.g. Android libffmpeg.so) or PATH ffmpeg."""
    override = os.environ.get("DIONIX_FFMPEG")
    if override and Path(override).is_file():
        return override
    return shutil.which("ffmpeg")


def has_ffmpeg() -> bool:
    return ffmpeg_bin() is not None


def has_gallery_dl() -> bool:
    return _module_version("gallery_dl") is not None or shutil.which("gallery-dl") is not None


def ffmpeg_hints() -> dict[str, str]:
    return {
        "Debian/Ubuntu": "sudo apt update && sudo apt install -y ffmpeg",
        "Arch/CachyOS": "sudo pacman -S ffmpeg",
        "Fedora": "sudo dnf install -y ffmpeg",
        "Windows": "winget install Gyan.FFmpeg",
        "macOS": "brew install ffmpeg",
        "Android (Termux)": "pkg install -y ffmpeg",
    }


def check_environment(output_dir: Path | None = None) -> dict[str, Any]:
    target = output_dir or default_download_dir()
    writable = False
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".write_check"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        pass

    ffmpeg_path = ffmpeg_bin()
    yt_dlp_ver = _module_version("yt_dlp")
    gal_ver = _module_version("gallery_dl") or shutil.which("gallery-dl")

    checks = [
        {"name": "python", "ok": sys.version_info >= (3, 10), "version": platform.python_version(), "hint": "Install Python 3.10+."},
        {"name": "yt-dlp", "ok": bool(yt_dlp_ver), "version": yt_dlp_ver, "hint": "pip install -U yt-dlp"},
        {"name": "gallery-dl", "ok": bool(gal_ver), "version": gal_ver, "hint": "pip install -U gallery-dl"},
        {"name": "ffmpeg", "ok": bool(ffmpeg_path), "version": _cmd_first_line([ffmpeg_path, "-version"]) if ffmpeg_path else None, "hint": "Required for audio/video conversion and cover art."},
        {"name": "output_dir", "ok": writable, "version": str(target), "hint": "Run `termux-setup-storage` on Termux or choose a writable path with -o."},
    ]
    return {
        "os": detect_os(),
        "output_dir": str(target),
        "all_ok": all(c["ok"] for c in checks),
        "checks": checks,
        "ffmpeg_hints": {} if ffmpeg_path else ffmpeg_hints(),
        "llm_providers": {
            "gemini": bool(os.environ.get("GEMINI_API_KEY")),
            "openai": bool(os.environ.get("OPENAI_API_KEY")),
            "ollama": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
        },
    }


def format_report(report: dict[str, Any]) -> str:
    lines = [f"OS: {report['os']}", f"Output dir: {report['output_dir']}", ""]
    for c in report["checks"]:
        badge = "OK" if c["ok"] else "MISSING"
        ver = f" ({c['version']})" if c["version"] else ""
        lines.append(f"[{badge}] {c['name']}{ver}")
        if not c["ok"]:
            lines.append(f"       -> {c['hint']}")
    if report["ffmpeg_hints"]:
        lines += ["", "Install ffmpeg:"] + [f"  {k}: {v}" for k, v in report["ffmpeg_hints"].items()]
    return "\n".join(lines)
