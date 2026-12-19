"""Concurrent download engine wrapping yt-dlp and gallery-dl."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .doctor import ensure_ca_bundle, ffmpeg_bin, has_gallery_dl
from .router import AUDIO_FORMATS, IMAGE_FORMATS, infer_media, route_url

ProgressCallback = Callable[[dict[str, Any]], None]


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


def _safe_folder_name(name: str) -> str:
    return "".join(ch for ch in name if ch not in '<>:"/\\|?*').strip()[:80]


def build_ytdlp_options(
    opts: DownloadOptions,
    *,
    ffmpeg_available: bool | None = None,
    progress_hook: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Build yt-dlp options dict plus warnings when ffmpeg is unavailable."""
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
        "concurrent_fragment_downloads": 4,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 20,
        "windowsfilenames": True,
        "overwrites": False,
        "continuedl": True,
    }
    if ff_path and ff_ok:
        ydl_opts["ffmpeg_location"] = ff_path

    archive = _archive_path(opts)
    if archive is not None:
        archive.parent.mkdir(parents=True, exist_ok=True)
        ydl_opts["download_archive"] = str(archive)
    if opts.playlist_limit and opts.playlist_limit > 0:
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
    exe = shutil.which("gallery-dl")
    cmd = ([exe] if exe else [sys.executable, "-m", "gallery_dl"]) + ["--directory", str(opts.output_dir)]
    if archive := _archive_path(opts):
        cmd += ["--download-archive", str(archive.with_suffix(".gallery.sqlite3"))]
    if opts.playlist_limit and opts.playlist_limit > 0:
        cmd += ["--range", f"1-{opts.playlist_limit}"]
    if opts.cookies_file:
        cmd += ["--cookies", opts.cookies_file]
    elif opts.cookies_from_browser:
        cmd += ["--cookies-from-browser", opts.cookies_from_browser]
    cmd.append(url)

    if on_progress:
        on_progress({"stage": "downloading", "engine": "gallery-dl", "url": url, "title": url})
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return ItemResult(url, url, "gallery-dl", "error", error=str(exc))

    if proc.returncode != 0:
        err_lines = (proc.stderr or proc.stdout).strip().splitlines()
        return ItemResult(url, url, "gallery-dl", "error", error=err_lines[-1] if err_lines else f"exit {proc.returncode}")

    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    saved = lines[-1] if lines else None
    skipped = bool(saved and saved.startswith("#"))
    clean_path = saved.lstrip("# ").strip() if saved else None
    return ItemResult(url, Path(clean_path).name if clean_path else url, "gallery-dl", "skipped" if skipped else "ok", file_path=clean_path)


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

    ydl_opts, warnings = build_ytdlp_options(opts, progress_hook=hook)
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                return ItemResult(url, title_hint or url, "yt-dlp", "skipped"), warnings
            requested = info.get("requested_downloads") or []
            filepath = (
                requested[0].get("filepath") if requested else None
            ) or (last_file[-1] if last_file else ydl.prepare_filename(info))
            return ItemResult(url, info.get("title") or title_hint or url, "yt-dlp", "ok", file_path=filepath), warnings
    except yt_dlp.utils.DownloadCancelled:
        return ItemResult(url, title_hint or url, "yt-dlp", "cancelled"), warnings
    except Exception as exc:
        return ItemResult(url, title_hint or url, "yt-dlp", "error", error=str(exc)), warnings


def expand_playlist(url: str, opts: DownloadOptions) -> tuple[str | None, list[dict[str, str]]]:
    try:
        import yt_dlp
    except ImportError:
        return None, []
    cfg: dict[str, Any] = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True, "socket_timeout": 20}
    if opts.playlist_limit and opts.playlist_limit > 0:
        cfg["playlistend"] = opts.playlist_limit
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
    workers = max(1, min(opts.jobs, 16, len(targets)))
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
        if route.engine == "yt-dlp" and ("playlist" in url.lower() or "list=" in url.lower()):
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
