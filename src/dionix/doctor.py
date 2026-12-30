"""Runtime checks, SSL/JS runtime discovery, and cross-platform install hints."""

from __future__ import annotations

import importlib.resources
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .config import get_setting


def is_termux() -> bool:
    return "com.termux" in os.environ.get("PREFIX", "") or bool(os.environ.get("TERMUX_VERSION"))


def is_android_app() -> bool:
    return bool(os.environ.get("DIONIX_ANDROID")) and not is_termux()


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
    if is_android_app():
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


def format_error(exc: Exception) -> str:
    """Unwrap yt-dlp NoSupportingHandlers so real transport/SSL errors are visible."""
    unexpected = getattr(exc, "unexpected_errors", None)
    if unexpected:
        details = "; ".join(f"{type(err).__name__}: {err}" for err in unexpected[:3])
        return f"{exc} [{details}]"
    return str(exc)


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


def ensure_ca_bundle() -> str | None:
    """Ensure SSL_CERT_FILE points to a real file (fixes zipped certifi on Android/Chaquopy)."""
    existing = os.environ.get("SSL_CERT_FILE")
    if existing and Path(existing).is_file():
        return existing
    try:
        import certifi
        where = certifi.where()
        if where and Path(where).is_file():
            os.environ.setdefault("SSL_CERT_FILE", where)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", where)
            return where
        data = certifi.contents().encode("utf-8")
    except Exception:
        try:
            data = importlib.resources.files("certifi").joinpath("cacert.pem").read_bytes()
        except Exception:
            return None
    cache_dir = Path(os.environ.get("DIONIX_CONFIG_DIR") or tempfile.gettempdir())
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        out = cache_dir / "cacert.pem"
        if not out.is_file() or out.stat().st_size != len(data):
            out.write_bytes(data)
        path_str = str(out)
        os.environ["SSL_CERT_FILE"] = path_str
        os.environ["REQUESTS_CA_BUNDLE"] = path_str
        return path_str
    except OSError:
        return None


def detect_js_runtimes() -> dict[str, dict[str, str]]:
    """Detect JS runtimes supported by yt-dlp EJS (deno, node, bun, quickjs)."""
    runtimes: dict[str, dict[str, str]] = {}
    override = os.environ.get("DIONIX_JS_RUNTIME", "").strip()
    if override:
        name, _, path = override.partition(":")
        name = name.strip().lower()
        if name in ("deno", "node", "bun", "quickjs"):
            runtimes[name] = {"path": path.strip()} if path.strip() else {}
            return runtimes

    for runtime, bins in (
        ("deno", ("deno",)),
        ("node", ("node", "nodejs")),
        ("bun", ("bun",)),
        ("quickjs", ("qjs", "quickjs")),
    ):
        for binary in bins:
            found = shutil.which(binary)
            if found:
                runtimes[runtime] = {"path": found}
                break
    return runtimes


def has_ytdlp_ejs() -> bool:
    try:
        return importlib.util.find_spec("yt_dlp_ejs") is not None
    except (ImportError, ValueError):
        return False


_FFMPEG_CACHE: dict[tuple[str, str], tuple[bool, str | None]] = {}


def _probe_ffmpeg(path: str) -> tuple[bool, str | None]:
    """Verify ffmpeg binary actually executes (catches Android linker errors)."""
    key = (path, os.environ.get("LD_LIBRARY_PATH", ""))
    if key in _FFMPEG_CACHE:
        return _FFMPEG_CACHE[key]
    try:
        res = subprocess.run([path, "-version"], capture_output=True, text=True, timeout=6, check=False)
        output = (res.stdout or res.stderr).strip().splitlines()
        first = output[0] if output else None
        if res.returncode == 0:
            _FFMPEG_CACHE[key] = (True, first)
        else:
            _FFMPEG_CACHE[key] = (False, first or f"exit {res.returncode}")
    except (OSError, subprocess.SubprocessError) as exc:
        _FFMPEG_CACHE[key] = (False, str(exc))
    return _FFMPEG_CACHE[key]


def ffmpeg_error() -> str | None:
    """Return diagnostic reason if configured ffmpeg failed to initialize or execute."""
    env_err = os.environ.get("DIONIX_FFMPEG_ERROR", "").strip()
    override = os.environ.get("DIONIX_FFMPEG", "").strip()
    if override and Path(override).is_file():
        ok, detail = _probe_ffmpeg(override)
        if not ok:
            return f"{detail}" + (f" ({env_err})" if env_err else "")
    return env_err or None


def ffmpeg_bin() -> str | None:
    """Return runnable DIONIX_FFMPEG binary (verified via -version) or PATH ffmpeg."""
    override = os.environ.get("DIONIX_FFMPEG", "").strip()
    if override and Path(override).is_file():
        ok, _ = _probe_ffmpeg(override)
        if ok:
            return override
    found = shutil.which("ffmpeg")
    if found:
        ok, _ = _probe_ffmpeg(found)
        if ok:
            return found
    return None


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


def js_runtime_hints() -> dict[str, str]:
    return {
        "Linux / macOS (Deno)": "curl -fsSL https://deno.land/install.sh | sh",
        "Windows (Deno)": "irm https://deno.land/install.ps1 | iex",
        "Debian/Ubuntu (Node)": "sudo apt install -y nodejs",
        "Arch/CachyOS (Node)": "sudo pacman -S nodejs",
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

    ca_path = ensure_ca_bundle()
    ffmpeg_path = ffmpeg_bin()
    ff_err = ffmpeg_error() if not ffmpeg_path else None
    yt_dlp_ver = _module_version("yt_dlp")
    gal_ver = _module_version("gallery_dl") or shutil.which("gallery-dl")
    js_runtimes = detect_js_runtimes()
    js_summary = ", ".join(f"{k} ({v.get('path') or 'PATH'})" for k, v in js_runtimes.items()) if js_runtimes else None
    ejs_ok = has_ytdlp_ejs()

    checks = [
        {"name": "python", "ok": sys.version_info >= (3, 10), "version": platform.python_version(), "hint": "Install Python 3.10+."},
        {"name": "yt-dlp", "ok": bool(yt_dlp_ver), "version": yt_dlp_ver, "hint": "pip install -U yt-dlp"},
        {"name": "yt-dlp-ejs", "ok": ejs_ok, "version": _module_version("yt_dlp_ejs") if ejs_ok else None, "hint": "pip install -U yt-dlp-ejs (falls back to remote EJS if missing)."},
        {"name": "js_runtime", "ok": bool(js_runtimes), "version": js_summary, "hint": "Install Deno or Node.js on desktop so YouTube never hits 403." if not is_android_app() else "No JS runtime on Android; some YouTube formats may be limited."},
        {"name": "gallery-dl", "ok": bool(gal_ver), "version": gal_ver, "hint": "pip install -U gallery-dl"},
        {"name": "ffmpeg", "ok": bool(ffmpeg_path), "version": _cmd_first_line([ffmpeg_path, "-version"]) if ffmpeg_path else None, "hint": f"ffmpeg unavailable: {ff_err}" if ff_err else "Required for audio/video conversion and cover art."},
        {"name": "ssl_certs", "ok": bool(ca_path), "version": ca_path, "hint": "Reinstall certifi if HTTPS requests fail."},
        {"name": "output_dir", "ok": writable, "version": str(target), "hint": "Run `termux-setup-storage` on Termux or choose a writable path with -o."},
    ]
    return {
        "os": detect_os(),
        "platform": "android" if is_android_app() else "desktop",
        "output_dir": str(target),
        "all_ok": all(c["ok"] for c in checks),
        "checks": checks,
        "ffmpeg_hints": {} if ffmpeg_path else ffmpeg_hints(),
        "js_runtime_hints": {} if js_runtimes else js_runtime_hints(),
        "llm_providers": {
            "gemini": bool(get_setting("gemini_api_key", "GEMINI_API_KEY")),
            "openai": bool(get_setting("openai_api_key", "OPENAI_API_KEY")),
            "youtube_api": bool(get_setting("youtube_api_key", "YOUTUBE_API_KEY")),
            "ollama": get_setting("ollama_url", "OLLAMA_URL") or "http://127.0.0.1:11434",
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
    if report.get("js_runtime_hints"):
        lines += ["", "Install a JS runtime (fixes YouTube 403):"] + [f"  {k}: {v}" for k, v in report["js_runtime_hints"].items()]
    if report["ffmpeg_hints"]:
        lines += ["", "Install ffmpeg:"] + [f"  {k}: {v}" for k, v in report["ffmpeg_hints"].items()]
    return "\n".join(lines)
