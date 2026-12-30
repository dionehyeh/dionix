"""Concurrent download engine wrapping yt-dlp and in-process gallery-dl."""

from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator

from .doctor import detect_js_runtimes, ensure_ca_bundle, ffmpeg_bin, format_error, has_gallery_dl, has_ytdlp_ejs
from .router import AUDIO_FORMATS, IMAGE_FORMATS, infer_media, route_url

ProgressCallback = Callable[[dict[str, Any]], None]

# gallery-dl uses a module-global config dict; serialize access across worker threads.
_GALLERY_LOCK = threading.Lock()


@dataclass
class DownloadOptions:
    output_dir: Path
    fmt: str = "best"
    quality: str = "best"
    media: str | None = None
    jobs: int = 4
    embed_metadata: bool = True
    embed_thumbnail: bool = True
    archive: bool = True
    archive_file: Path | None = None
    cookies_file: str | None = None
    cookies_from_browser: str | None = None
    playlist_limit: int | None = None
    subfolder_by_source: bool = False
    rate_limit: str | None = None
    single: bool = False
    safe_mode: bool = False
    proxy: str | None = None
    sleep_interval: float = 0.0


@dataclass
class ItemResult:
    url: str
    title: str
    engine: str
    status: str  # "ok" | "skipped" | "error" | "cancelled"
    file_path: str | None = None
    error: str | None = None


@dataclass
class BatchResult:
    total: int
    succeeded: int
    skipped: int
    failed: int
    cancelled: int
    warnings: list[str] = field(default_factory=list)
    items: list[ItemResult] = field(default_factory=list)


class _WarningLogger:
    """Capture actionable yt-dlp warnings silently without polluting stdout/stderr."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        text = str(msg).strip()
        if text and text not in self.warnings:
            self.warnings.append(text)

    def error(self, msg: str) -> None:
        return


def _archive_path(opts: DownloadOptions) -> Path | None:
    if not opts.archive:
        return None
    return opts.archive_file or (opts.output_dir / ".dionix_archive.txt")


def _parse_rate(raw: str | None) -> int | None:
    if not raw:
        return None
    text = raw.strip().upper()
    mult = {"K": 1024, "M": 1024**2}.get(text[-1:], 1)
    num = text[:-1] if mult > 1 else text
    try:
        return int(float(num) * mult)
    except ValueError:
        return None


def _is_no_video_error(err: str) -> bool:
    low = err.lower()
    return any(
        needle in low
        for needle in ("no video formats", "no video could be found", "there is no video", "unsupported url")
    )


def is_rate_limit_error(err: str) -> bool:
    low = err.lower()
    return any(
        needle in low
        for needle in (
            "http error 429",
            "too many requests",
            "rate limit",
            "ratelimit",
            "http error 503",
            "service unavailable",
            "sign in to confirm",
            "not a bot",
            "temporarily unavailable",
        )
    )


def _compact_warning(msg: str) -> str:
    low = msg.lower()
    if "no supported javascript runtime" in low:
        return "No JS runtime available on this device — some YouTube formats may be limited."
    if "sabr" in low:
        return "YouTube SABR streaming active — retrying or saving available format."
    return msg


def _is_ffmpeg_missing_error(err: str) -> bool:
    low = err.lower()
    return "ffmpeg not found" in low or "ffprobe not found" in low or "ffmpeg-location" in low


def _is_youtube_403_error(url: str, err: str) -> bool:
    low = err.lower()
    return ("youtube." in url.lower() or "youtu.be" in url.lower()) and (
        "403" in low or "forbidden" in low
    )


def _safe_folder_name(name: str) -> str:
    return "".join(ch for ch in name if ch not in '<>:"/\\|?*').strip()[:80]


def _wait_backoff(attempt: int, cancel_event: threading.Event | None) -> bool:
    """Sleep with exponential backoff + jitter. Return False if cancelled."""
    delay = min(18.0, (2.0 ** attempt) + random.uniform(0.3, 1.4))
    if cancel_event:
        return not cancel_event.wait(delay)
    time.sleep(delay)
    return True


def _apply_js_runtime_opts(ydl_opts: dict[str, Any]) -> bool:
    """Attach detected JS runtimes (deno/node/bun/quickjs) and EJS solver fallback."""
    runtimes = detect_js_runtimes()
    if runtimes:
        ydl_opts["js_runtimes"] = runtimes
    if not has_ytdlp_ejs():
        ydl_opts["remote_components"] = ["ejs:github"]
    return bool(runtimes)


def _parse_gallery_cookies_browser(spec: str) -> list[str | None]:
    browser, _, profile = spec.partition(":")
    browser, _, keyring = browser.partition("+")
    browser, _, domain = browser.partition("/")
    if profile.startswith(":"):
        container, profile = profile[1:], ""
    else:
        profile, _, container = profile.partition(":")
    return [browser, profile or None, keyring or None, container or None, domain or None]


@contextmanager
def gallery_dl_session(
    *,
    output_dir: Path | None = None,
    archive_file: Path | None = None,
    limit: int | None = None,
    cookies_file: str | None = None,
    cookies_from_browser: str | None = None,
    proxy: str | None = None,
    sleep_seconds: float | None = None,
) -> Iterator[Any]:
    """Configure gallery-dl in-process under a lock (safe in PyInstaller and Android/Chaquopy)."""
    import gallery_dl.config as gconfig

    with _GALLERY_LOCK:
        gconfig.clear()
        try:
            gconfig.set(("output",), "mode", "null")
            gconfig.set(("output",), "progress", False)
            gconfig.set(("extractor",), "retries", 4)
            if output_dir is not None:
                gconfig.setg("base-directory", str(output_dir))
                gconfig.setg("directory", ())
            if archive_file is not None:
                archive_file.parent.mkdir(parents=True, exist_ok=True)
                gconfig.setg("archive", str(archive_file))
            if limit and limit > 0:
                gconfig.setg("file-range", f"1-{limit}")
            if cookies_file:
                gconfig.setg("cookies", cookies_file)
            elif cookies_from_browser:
                gconfig.setg("cookies", _parse_gallery_cookies_browser(cookies_from_browser))
            if proxy:
                gconfig.setg("proxy", proxy)
            if sleep_seconds and sleep_seconds > 0:
                gconfig.setg("sleep", float(sleep_seconds))
            yield gconfig
        finally:
            gconfig.clear()


def build_ytdlp_options(
    opts: DownloadOptions,
    *,
    ffmpeg_available: bool | None = None,
    progress_hook: Callable[[dict[str, Any]], None] | None = None,
    js_runtimes_override: dict[str, dict[str, str]] | None = None,
    player_client: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Build yt-dlp options dict plus warnings when ffmpeg/JS runtime is unavailable."""
    ff_path = ffmpeg_bin()
    ff_ok = bool(ff_path) if ffmpeg_available is None else ffmpeg_available
    fmt = opts.fmt.strip().lower()
    media = opts.media if opts.media in ("audio", "video", "image") else infer_media(fmt)
    warnings: list[str] = []

    ydl_opts: dict[str, Any] = {
        "outtmpl": str(opts.output_dir / "%(title).150B [%(id)s].%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "concurrent_fragment_downloads": 2 if opts.safe_mode else 4,
        "retries": 5 if opts.safe_mode else 3,
        "fragment_retries": 5 if opts.safe_mode else 3,
        "extractor_retries": 3 if opts.safe_mode else 2,
        "socket_timeout": 25,
        "windowsfilenames": True,
        "overwrites": False,
        "continuedl": True,
    }
    if ff_path and ff_ok:
        ydl_opts["ffmpeg_location"] = ff_path

    if js_runtimes_override is not None:
        if js_runtimes_override:
            ydl_opts["js_runtimes"] = js_runtimes_override
        if not has_ytdlp_ejs():
            ydl_opts["remote_components"] = ["ejs:github"]
    else:
        _apply_js_runtime_opts(ydl_opts)

    if player_client:
        ydl_opts.setdefault("extractor_args", {}).setdefault("youtube", {})["player_client"] = player_client

    if opts.single:
        ydl_opts["noplaylist"] = True
    if opts.proxy:
        ydl_opts["proxy"] = opts.proxy
    if opts.safe_mode:
        base_sleep = max(1.5, opts.sleep_interval or 2.0)
        ydl_opts["sleep_interval"] = base_sleep
        ydl_opts["max_sleep_interval"] = base_sleep + 3.0
        ydl_opts["sleep_interval_requests"] = 1.5
        ydl_opts["retry_sleep_functions"] = {
            "http": lambda n: min(20.0, 1.5 * (2 ** n)),
            "fragment": lambda n: min(15.0, 1.2 * (2 ** n)),
        }
    elif opts.sleep_interval and opts.sleep_interval > 0:
        ydl_opts["sleep_interval"] = float(opts.sleep_interval)
        ydl_opts["max_sleep_interval"] = float(opts.sleep_interval) + 1.0

    archive = _archive_path(opts)
    if archive is not None:
        archive.parent.mkdir(parents=True, exist_ok=True)
        ydl_opts["download_archive"] = str(archive)
    if opts.playlist_limit and opts.playlist_limit > 0 and not opts.single:
        ydl_opts["playlistend"] = opts.playlist_limit
    if opts.cookies_file:
        ydl_opts["cookiefile"] = opts.cookies_file
    elif opts.cookies_from_browser:
        ydl_opts["cookiesfrombrowser"] = (opts.cookies_from_browser,)
    if rate := _parse_rate(opts.rate_limit):
        ydl_opts["ratelimit"] = rate

    postprocessors: list[dict[str, Any]] = []
    if media == "audio" or fmt in AUDIO_FORMATS:
        ydl_opts["format"] = "bestaudio/best"
        codec = fmt if fmt in ("mp3", "m4a", "flac", "opus", "wav", "aac") else None
        if codec:
            if ff_ok:
                postprocessors.append({
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": codec,
                    "preferredquality": opts.quality if opts.quality.isdigit() else "192",
                })
            else:
                warnings.append(f"ffmpeg missing: saving native audio instead of converting to {codec}.")
        if ff_ok and opts.embed_metadata:
            postprocessors.append({"key": "FFmpegMetadata"})
        if ff_ok and opts.embed_thumbnail and codec in ("mp3", "m4a", "opus", "flac", None):
            ydl_opts["writethumbnail"] = True
            postprocessors.append({"key": "EmbedThumbnail"})
    else:
        height = opts.quality if opts.quality.isdigit() else None
        cap = f"[height<={height}]" if height else ""
        if fmt in ("mp4", "mkv", "webm"):
            if ff_ok:
                ydl_opts["format"] = f"bestvideo{cap}+bestaudio/best{cap}/best"
                ydl_opts["merge_output_format"] = fmt
                if opts.embed_metadata:
                    postprocessors.append({"key": "FFmpegMetadata"})
            else:
                ydl_opts["format"] = f"best[ext={fmt}]{cap}/best{cap}/best"
                warnings.append(f"ffmpeg missing: saving pre-muxed stream instead of merging to {fmt}.")
        else:
            ydl_opts["format"] = f"bestvideo{cap}+bestaudio/best{cap}/best" if ff_ok else f"best{cap}/best"

    if postprocessors:
        ydl_opts["postprocessors"] = postprocessors
    if progress_hook is not None:
        ydl_opts["progress_hooks"] = [progress_hook]
    return ydl_opts, warnings


def _run_gallery_dl(
    url: str,
    opts: DownloadOptions,
    cancel_event: threading.Event | None,
    on_progress: ProgressCallback | None,
) -> ItemResult:
    if cancel_event and cancel_event.is_set():
        return ItemResult(url, url, "gallery-dl", "cancelled")
    if not has_gallery_dl():
        return ItemResult(url, url, "gallery-dl", "error", error="gallery-dl not installed. Run: pip install -U gallery-dl")

    ensure_ca_bundle()
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    if on_progress:
        on_progress({"stage": "downloading", "engine": "gallery-dl", "url": url, "title": url})

    archive = _archive_path(opts)
    archive_file = archive.with_suffix(".gallery.sqlite3") if archive else None
    sleep_sec = max(1.5, opts.sleep_interval) if opts.safe_mode else (opts.sleep_interval or None)

    for attempt in range(3):
        if cancel_event and cancel_event.is_set():
            return ItemResult(url, url, "gallery-dl", "cancelled")

        saved_paths: list[str] = []
        skipped_paths: list[str] = []
        try:
            import gallery_dl.job as gjob

            class _CaptureOutput:
                def start(self, path: str) -> None:
                    return

                def progress(self, *_args: Any) -> None:
                    return

                def success(self, path: str) -> None:
                    saved_paths.append(str(path))

                def skip(self, path: str) -> None:
                    skipped_paths.append(str(path))

            with gallery_dl_session(
                output_dir=opts.output_dir,
                archive_file=archive_file,
                limit=1 if opts.single else opts.playlist_limit,
                cookies_file=opts.cookies_file,
                cookies_from_browser=opts.cookies_from_browser,
                proxy=opts.proxy,
                sleep_seconds=sleep_sec,
            ):
                job = gjob.DownloadJob(url)
                job.out = _CaptureOutput()
                status = job.run()
        except Exception as exc:
            err = format_error(exc)
            if attempt < 2 and is_rate_limit_error(err):
                if on_progress:
                    on_progress({"stage": "info", "url": url, "message": "Rate limited by host; backing off..."})
                if not _wait_backoff(attempt, cancel_event):
                    return ItemResult(url, url, "gallery-dl", "cancelled")
                continue
            return ItemResult(url, url, "gallery-dl", "error", error=err)

        if saved_paths:
            last = saved_paths[-1]
            return ItemResult(url, Path(last).name, "gallery-dl", "ok", file_path=last)
        if skipped_paths:
            last = skipped_paths[-1]
            return ItemResult(url, Path(last).name, "gallery-dl", "skipped", file_path=last)
        if status == 0:
            return ItemResult(url, url, "gallery-dl", "skipped")
        err = f"gallery-dl failed (status {status})"
        if attempt < 2 and opts.safe_mode:
            if not _wait_backoff(attempt, cancel_event):
                return ItemResult(url, url, "gallery-dl", "cancelled")
            continue
        return ItemResult(url, url, "gallery-dl", "error", error=err)

    return ItemResult(url, url, "gallery-dl", "error", error="gallery-dl failed after retries.")


def _run_ytdlp(
    url: str,
    opts: DownloadOptions,
    cancel_event: threading.Event | None,
    on_progress: ProgressCallback | None,
    title_hint: str | None,
    idx: int | None,
    total: int | None,
) -> tuple[ItemResult, list[str]]:
    if cancel_event and cancel_event.is_set():
        return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), []
    try:
        import yt_dlp
    except ImportError:
        return ItemResult(url, title_hint or url, "yt-dlp", "error", error="yt-dlp not installed. Run: pip install -U yt-dlp"), []

    ensure_ca_bundle()
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    last_file: list[str] = []
    collected_warnings: list[str] = []

    def hook(data: dict[str, Any]) -> None:
        if cancel_event and cancel_event.is_set():
            raise yt_dlp.utils.DownloadCancelled("Cancelled by user")
        filename = data.get("filename")
        if data.get("status") == "finished" and filename:
            last_file.append(filename)
        if on_progress:
            total_b = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            done_b = data.get("downloaded_bytes") or 0
            on_progress({
                "stage": data.get("status") or "downloading",
                "engine": "yt-dlp",
                "url": url,
                "title": title_hint or (Path(filename).stem if filename else url),
                "percent": round(done_b * 100.0 / total_b, 1) if total_b > 0 else None,
                "index": idx,
                "total": total,
            })

    player_fallbacks: list[list[str] | None] = [None]
    max_attempts = 3 if opts.safe_mode else 2
    last_error = ""
    force_no_ffmpeg = False

    for attempt in range(max_attempts):
        if cancel_event and cancel_event.is_set():
            return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), collected_warnings
        client = player_fallbacks[min(attempt, len(player_fallbacks) - 1)]
        logger = _WarningLogger()
        ydl_opts, warnings = build_ytdlp_options(
            opts,
            ffmpeg_available=False if force_no_ffmpeg else None,
            progress_hook=hook,
            player_client=client,
        )
        ydl_opts["logger"] = logger
        ydl_opts["no_warnings"] = False
        for w in warnings:
            if w not in collected_warnings:
                collected_warnings.append(w)
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info is None:
                    return ItemResult(url, title_hint or url, "yt-dlp", "skipped"), collected_warnings
                requested = info.get("requested_downloads") or []
                filepath = (
                    requested[0].get("filepath") if requested else None
                ) or (last_file[-1] if last_file else ydl.prepare_filename(info))
                return ItemResult(url, info.get("title") or title_hint or url, "yt-dlp", "ok", file_path=filepath), collected_warnings
        except yt_dlp.utils.DownloadCancelled:
            return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), collected_warnings
        except Exception as exc:
            last_error = format_error(exc)
            for w in logger.warnings:
                if any(k in w.lower() for k in ("javascript runtime", "js runtime", "403", "429", "rate", "bot", "sabr")):
                    short = _compact_warning(w)
                    if short not in collected_warnings:
                        collected_warnings.append(short)
            can_retry = attempt + 1 < max_attempts
            if can_retry and _is_ffmpeg_missing_error(last_error) and not force_no_ffmpeg:
                force_no_ffmpeg = True
                note = "ffmpeg unavailable for conversion — saving native stream instead."
                if note not in collected_warnings:
                    collected_warnings.append(note)
                continue
            if can_retry and is_rate_limit_error(last_error):
                msg = "Rate limited (429/bot-check); backing off and retrying. Tip: enable Safe Mode or add cookies."
                if msg not in collected_warnings:
                    collected_warnings.append(msg)
                if on_progress:
                    on_progress({"stage": "info", "url": url, "message": msg})
                if not _wait_backoff(attempt, cancel_event):
                    return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), collected_warnings
                continue
            if can_retry and _is_youtube_403_error(url, last_error):
                if not detect_js_runtimes():
                    hint = "No JS runtime (deno/node) found — install Deno or Node.js to fix YouTube 403 errors."
                    if hint not in collected_warnings:
                        collected_warnings.append(hint)
                player_fallbacks.append(["web_safari", "mweb"])
                if not _wait_backoff(attempt, cancel_event):
                    return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), collected_warnings
                continue
            break

    return ItemResult(url, title_hint or url, "yt-dlp", "error", error=last_error), collected_warnings


def expand_playlist(url: str, opts: DownloadOptions) -> tuple[str | None, list[dict[str, str]]]:
    try:
        import yt_dlp
    except ImportError:
        return None, []
    ensure_ca_bundle()
    cfg: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "socket_timeout": 25,
    }
    _apply_js_runtime_opts(cfg)
    if opts.playlist_limit and opts.playlist_limit > 0:
        cfg["playlistend"] = opts.playlist_limit
    if opts.proxy:
        cfg["proxy"] = opts.proxy
    if opts.cookies_file:
        cfg["cookiefile"] = opts.cookies_file
    elif opts.cookies_from_browser:
        cfg["cookiesfrombrowser"] = (opts.cookies_from_browser,)
    try:
        with yt_dlp.YoutubeDL(cfg) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception:
        return None, []
    if not info or info.get("_type") != "playlist":
        return None, []
    entries: list[dict[str, str]] = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        item_url = entry.get("url") or entry.get("webpage_url")
        if item_url and not item_url.startswith(("http://", "https://")) and entry.get("id"):
            item_url = f"https://www.youtube.com/watch?v={entry['id']}"
        if item_url:
            entries.append({"url": item_url, "title": entry.get("title") or item_url})
    return info.get("title") or "playlist", entries


def _preview_gallery(url: str, route_platform: str, opts: DownloadOptions) -> dict[str, Any]:
    if not has_gallery_dl():
        raise RuntimeError("gallery-dl not installed. Run: pip install -U gallery-dl")
    import gallery_dl.job as gjob

    with gallery_dl_session(
        limit=6,
        cookies_file=opts.cookies_file,
        cookies_from_browser=opts.cookies_from_browser,
        proxy=opts.proxy,
    ):
        job = gjob.DataJob(url, file=None, ensure_ascii=False)
        job.run()

    if job.exception is not None and not job.data:
        raise RuntimeError(format_error(job.exception))

    thumbs: list[str] = []
    title = ""
    uploader = ""
    for row in job.data or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        meta = row[2] if len(row) >= 3 and isinstance(row[2], dict) else (row[1] if isinstance(row[1], dict) else {})
        img_url = row[1] if isinstance(row[1], str) and row[1].startswith("http") else meta.get("url") or meta.get("image")
        if img_url and img_url not in thumbs:
            thumbs.append(str(img_url))
        if not title:
            title = str(meta.get("title") or meta.get("description") or "").strip()[:120]
        if not uploader:
            pinner = meta.get("pinner") if isinstance(meta.get("pinner"), dict) else {}
            uploader = str(pinner.get("username") or meta.get("username") or meta.get("author") or "")
        if len(thumbs) >= 6:
            break

    return {
        "url": url,
        "platform": route_platform,
        "engine": "gallery-dl",
        "is_playlist": len(thumbs) > 1,
        "title": title or f"{route_platform.title()} media",
        "uploader": uploader,
        "duration": None,
        "view_count": None,
        "thumbnail": thumbs[0] if thumbs else None,
        "entry_count": len(thumbs),
        "entries_sample": [{"title": f"Item {i + 1}", "url": u} for i, u in enumerate(thumbs[:5])],
        "video_heights": [],
        "audio_formats": [],
        "best_size_bytes": None,
        "warnings": [],
    }


def preview_url(url: str, opts: DownloadOptions | None = None) -> dict[str, Any]:
    """Fetch metadata for a URL or playlist without downloading media."""
    ensure_ca_bundle()
    active_opts = opts or DownloadOptions(output_dir=Path.cwd())
    route = route_url(url)
    if route.engine == "gallery-dl":
        return _preview_gallery(route.url, route.platform, active_opts)

    import yt_dlp

    logger = _WarningLogger()
    cfg: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,
        "logger": logger,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "socket_timeout": 25,
    }
    _apply_js_runtime_opts(cfg)
    if active_opts.single:
        cfg["noplaylist"] = True
    if active_opts.proxy:
        cfg["proxy"] = active_opts.proxy
    if active_opts.cookies_file:
        cfg["cookiefile"] = active_opts.cookies_file
    elif active_opts.cookies_from_browser:
        cfg["cookiesfrombrowser"] = (active_opts.cookies_from_browser,)

    try:
        with yt_dlp.YoutubeDL(cfg) as ydl:
            info = ydl.extract_info(route.url, download=False)
    except Exception as exc:
        if route.engine == "yt-dlp-fallback-gallery-dl" and _is_no_video_error(str(exc)):
            return _preview_gallery(route.url, route.platform, active_opts)
        raise RuntimeError(format_error(exc)) from exc

    if not info:
        raise RuntimeError("No metadata returned for URL.")

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        sample = []
        for entry in entries[:6]:
            eurl = entry.get("url") or entry.get("webpage_url") or ""
            if eurl and not eurl.startswith(("http://", "https://")) and entry.get("id"):
                eurl = f"https://www.youtube.com/watch?v={entry['id']}"
            sample.append({"title": str(entry.get("title") or eurl), "url": eurl, "duration": entry.get("duration")})
        return {
            "url": route.url,
            "platform": route.platform,
            "engine": "yt-dlp",
            "is_playlist": True,
            "title": str(info.get("title") or "Playlist"),
            "uploader": str(info.get("uploader") or info.get("channel") or ""),
            "duration": None,
            "view_count": None,
            "thumbnail": info.get("thumbnail") or (sample[0]["url"] and None),
            "entry_count": int(info.get("playlist_count") or len(entries)),
            "entries_sample": sample,
            "video_heights": [],
            "audio_formats": [],
            "best_size_bytes": None,
            "warnings": logger.warnings[:3],
        }

    heights: set[int] = set()
    audio_exts: set[str] = set()
    best_size = 0
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict):
            continue
        if fmt.get("vcodec") not in (None, "none") and isinstance(fmt.get("height"), int):
            heights.add(fmt["height"])
        elif fmt.get("acodec") not in (None, "none") and fmt.get("ext"):
            audio_exts.add(str(fmt["ext"]))
        size = fmt.get("filesize") or fmt.get("filesize_approx") or 0
        if isinstance(size, (int, float)) and size > best_size:
            best_size = int(size)

    return {
        "url": route.url,
        "platform": route.platform,
        "engine": "yt-dlp",
        "is_playlist": False,
        "title": str(info.get("title") or route.url),
        "uploader": str(info.get("uploader") or info.get("channel") or ""),
        "duration": float(info["duration"]) if info.get("duration") is not None else None,
        "view_count": int(info["view_count"]) if info.get("view_count") is not None else None,
        "thumbnail": info.get("thumbnail"),
        "entry_count": 1,
        "entries_sample": [],
        "video_heights": sorted(heights, reverse=True)[:8],
        "audio_formats": sorted(audio_exts)[:6],
        "best_size_bytes": best_size or None,
        "warnings": logger.warnings[:3],
    }


def download_one(
    url: str,
    opts: DownloadOptions,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
    title_hint: str | None = None,
    idx: int | None = None,
    total: int | None = None,
) -> tuple[ItemResult, list[str]]:
    media = opts.media if opts.media in ("audio", "video", "image") else infer_media(opts.fmt)
    route = route_url(url, prefer_media="image" if media == "image" or opts.fmt.lower() in IMAGE_FORMATS else None)
    if route.engine == "gallery-dl":
        return _run_gallery_dl(route.url, opts, cancel_event, on_progress), []

    res, warnings = _run_ytdlp(route.url, opts, cancel_event, on_progress, title_hint, idx, total)
    if res.status == "error" and route.engine == "yt-dlp-fallback-gallery-dl" and res.error and _is_no_video_error(res.error):
        if on_progress:
            on_progress({"stage": "fallback", "url": route.url, "message": "No video found; trying gallery-dl."})
        return _run_gallery_dl(route.url, opts, cancel_event, on_progress), warnings
    return res, warnings


def download_batch(
    targets: list[dict[str, str]],
    opts: DownloadOptions,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
) -> BatchResult:
    ensure_ca_bundle()
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    if not targets:
        return BatchResult(0, 0, 0, 0, 0)

    shared_archive = _archive_path(opts)
    max_workers = 2 if opts.safe_mode else min(opts.jobs, 16)
    workers = max(1, min(max_workers, len(targets)))
    results: list[ItemResult] = []
    warnings: list[str] = []

    def run_item(idx: int, item: dict[str, str]) -> tuple[ItemResult, list[str]]:
        sub_dir = opts.output_dir / _safe_folder_name(item["source"]) if opts.subfolder_by_source and item.get("source") else opts.output_dir
        item_opts = replace(opts, output_dir=sub_dir, jobs=1, archive_file=shared_archive, subfolder_by_source=False)
        return download_one(item["url"], item_opts, cancel_event=cancel_event, on_progress=on_progress, title_hint=item.get("title"), idx=idx, total=len(targets))

    def record(idx: int, res: ItemResult, item_warnings: list[str]) -> None:
        results.append(res)
        for w in item_warnings:
            if w not in warnings:
                warnings.append(w)
        if on_progress:
            on_progress({"stage": "item_done", "status": res.status, "title": res.title, "url": res.url, "file_path": res.file_path, "error": res.error, "index": idx, "total": len(targets)})

    if workers == 1:
        for idx, item in enumerate(targets, start=1):
            record(idx, *run_item(idx, item))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(run_item, idx, item): idx for idx, item in enumerate(targets, start=1)}
            for fut in as_completed(futures):
                record(futures[fut], *fut.result())

    return BatchResult(
        total=len(targets),
        succeeded=sum(r.status == "ok" for r in results),
        skipped=sum(r.status == "skipped" for r in results),
        failed=sum(r.status == "error" for r in results),
        cancelled=sum(r.status == "cancelled" for r in results),
        warnings=warnings,
        items=results,
    )


def download_urls(
    urls: list[str],
    opts: DownloadOptions,
    *,
    cancel_event: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
) -> BatchResult:
    targets: list[dict[str, str]] = []
    batch_opts = opts
    for raw in urls:
        url = raw.strip()
        if not url:
            continue
        route = route_url(url)
        if not opts.single and route.engine == "yt-dlp" and ("playlist" in url.lower() or "list=" in url.lower()):
            if on_progress:
                on_progress({"stage": "expanding", "url": url, "message": "Expanding playlist..."})
            title, entries = expand_playlist(url, opts)
            if entries:
                folder = _safe_folder_name(title or "")
                if folder:
                    for entry in entries:
                        entry["source"] = folder
                    batch_opts = replace(batch_opts, subfolder_by_source=True)
                targets.extend(entries)
                continue
        targets.append({"url": url, "title": url})
    return download_batch(targets, batch_opts, cancel_event=cancel_event, on_progress=on_progress)
