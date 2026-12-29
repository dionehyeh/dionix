"""Argparse CLI entrypoint for dionix."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .desktop import install_desktop_entry, uninstall_desktop_entry
from .doctor import check_environment, default_download_dir, format_report
from .downloader import BatchResult, DownloadOptions, download_batch, download_one, download_urls, preview_url
from .router import infer_media
from .search import smart_search
from .server import run_web_server
from .updater import check_update, update_desktop


def _on_progress(ev: dict[str, Any]) -> None:
    stage = ev.get("stage")
    if stage == "item_done":
        status = str(ev.get("status") or "").upper()
        prefix = f"[{ev['index']}/{ev['total']}]" if ev.get("index") and ev.get("total") else "[item]"
        title = ev.get("title") or ev.get("url") or ""
        if status == "ERROR":
            print(f"{prefix} ERROR: {title} -> {ev.get('error')}", file=sys.stderr, flush=True)
        else:
            print(f"{prefix} {status}: {title}", flush=True)
    elif stage in ("expanding", "fallback", "info"):
        msg = ev.get("message") or ev.get("title") or ev.get("url")
        if msg:
            print(f"[info] {msg}", flush=True)


def _print_summary(res: BatchResult) -> None:
    for warning in res.warnings:
        print(f"[warn] {warning}", file=sys.stderr)
    print(f"Done: {res.succeeded} ok, {res.skipped} skipped, {res.failed} failed, {res.cancelled} cancelled (total {res.total}).")


def _fmt_dur(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    mins, secs = divmod(int(round(seconds)), 60)
    hrs, mins = divmod(mins, 60)
    return f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins}:{secs:02d}"


def _fmt_bytes(size: int | None) -> str:
    if not size:
        return "unknown"
    val = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{val:.1f} GB"


def _print_preview(info: dict[str, Any]) -> None:
    kind = f"Playlist ({info.get('entry_count', 0)} items)" if info.get("is_playlist") else "Single item"
    print(f"Title    : {info.get('title')}")
    print(f"Platform : {info.get('platform')} ({info.get('engine')})  |  Type: {kind}")
    if info.get("uploader"):
        print(f"Creator  : {info['uploader']}")
    if info.get("duration") is not None:
        print(f"Duration : {_fmt_dur(info['duration'])}")
    if info.get("view_count") is not None:
        print(f"Views    : {info['view_count']:,}")
    if info.get("best_size_bytes"):
        print(f"Max size : ~{_fmt_bytes(info['best_size_bytes'])}")
    if info.get("video_heights"):
        print("Video    : " + ", ".join(f"{h}p" for h in info["video_heights"]))
    if info.get("audio_formats"):
        print("Audio    : " + ", ".join(info["audio_formats"]))
    if info.get("thumbnail"):
        print(f"Thumb    : {info['thumbnail']}")
    if info.get("entries_sample"):
        print("Sample   :")
        for idx, item in enumerate(info["entries_sample"], start=1):
            dur = _fmt_dur(item.get("duration"))
            print(f"  {idx:2d}. {dur}  {item.get('title')}")
    for w in info.get("warnings") or []:
        print(f"[warn] {w}", file=sys.stderr)


def _add_dl_flags(parser: argparse.ArgumentParser, default_format: str) -> None:
    parser.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory.")
    parser.add_argument("-f", "--format", default=default_format, help="mp3, m4a, flac, opus, wav, aac, mp4, mkv, webm, best, original.")
    parser.add_argument("-q", "--quality", default="best", help="best, 1080, 720, 480, 320, 192, 128.")
    parser.add_argument("-m", "--media", choices=("audio", "video", "image"), default=None, help="Force media type.")
    parser.add_argument("-j", "--jobs", type=int, default=4, help="Parallel workers (1-16).")
    parser.add_argument("--cookies", default=None, help="Path to cookies.txt.")
    parser.add_argument("--cookies-from-browser", default=None, help="chrome, firefox, edge, brave, opera.")
    parser.add_argument("--proxy", default=None, help="HTTP/SOCKS proxy URL.")
    parser.add_argument("--safe", action="store_true", help="Rate-limit safe mode (pacing, backoff retries, max 2 workers).")
    parser.add_argument("--sleep", type=float, default=0.0, help="Seconds to pause between items.")
    parser.add_argument("--no-archive", action="store_true", help="Re-download previously archived IDs.")
    parser.add_argument("--no-meta", action="store_true", help="Skip embedding metadata.")
    parser.add_argument("--no-thumb", action="store_true", help="Skip embedding cover art.")
    parser.add_argument("--rate-limit", default=None, help="Speed cap per worker (e.g. 5M, 500K).")


def _opts(args: argparse.Namespace, *, single: bool = False) -> DownloadOptions:
    return DownloadOptions(
        output_dir=args.output.expanduser().resolve(),
        fmt=args.format,
        quality=args.quality,
        media=args.media or infer_media(args.format),
        jobs=1 if single else max(1, min(16, args.jobs)),
        embed_metadata=not args.no_meta,
        embed_thumbnail=not args.no_thumb,
        archive=not args.no_archive,
        cookies_file=args.cookies,
        cookies_from_browser=args.cookies_from_browser,
        playlist_limit=getattr(args, "limit", None),
        rate_limit=args.rate_limit,
        single=single,
        safe_mode=args.safe,
        proxy=args.proxy,
        sleep_interval=max(0.0, args.sleep),
    )


def build_parser() -> argparse.ArgumentParser:
    epilog = """Commands overview:
  dionix single <url> -f mp3           Download one item (ignores playlists)
  dionix preview <url>                 Inspect title, formats, sizes, thumbnail
  dionix get <url> [url...]            Download URL(s), playlists, or boards
  dionix search "lofi" -n 15 -f mp3    Smart bulk search + dedup + download
  dionix update  (or dionix -update)   Check and update Dionix from GitHub
  dionix gui  /  dionix web            Launch local or LAN web UI
  dionix doctor                        Check yt-dlp, EJS, JS runtime, ffmpeg, SSL
  dionix install-desktop               Add app menu / Start Menu shortcut
"""
    parser = argparse.ArgumentParser(
        prog="dionix",
        description=f"Dionix v{__version__} — Unified cross-platform media downloader.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", "-v", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-update", "--update", action="store_true", help="Check and install updates from GitHub.")
    sub = parser.add_subparsers(dest="command", required=False)

    p_single = sub.add_parser("single", aliases=["one"], help="Download one individual item (ignores playlist context).")
    p_single.add_argument("url", help="Single media URL.")
    p_single.add_argument("--preview", action="store_true", help="Show media info before downloading.")
    _add_dl_flags(p_single, "best")

    p_prev = sub.add_parser("preview", aliases=["info"], help="Preview metadata, available qualities, and size without downloading.")
    p_prev.add_argument("url", help="URL to inspect.")
    p_prev.add_argument("--single", action="store_true", help="Inspect only the single item (ignore playlist).")
    p_prev.add_argument("--cookies", default=None, help="Path to cookies.txt.")
    p_prev.add_argument("--cookies-from-browser", default=None, help="chrome, firefox, edge, brave, opera.")
    p_prev.add_argument("--proxy", default=None, help="HTTP/SOCKS proxy URL.")
    p_prev.add_argument("--json", action="store_true", help="Print raw JSON preview.")

    p_get = sub.add_parser("get", help="Download URL(s), playlists, or galleries.")
    p_get.add_argument("urls", nargs="+", help="URL(s) to download.")
    p_get.add_argument("--limit", type=int, default=None, help="Limit items from playlist/gallery.")
    _add_dl_flags(p_get, "best")

    p_search = sub.add_parser("search", help="Smart bulk search and download by query + count.")
    p_search.add_argument("query", help='Search query, e.g. "party songs".')
    p_search.add_argument("-n", "--count", type=int, default=10, help="Number of items to fetch (default: 10).")
    p_search.add_argument("--sources", default="auto", help="auto, yt, ytmusic, sc, pinterest (comma-separated).")
    p_search.add_argument("--llm", choices=("none", "auto", "ollama", "gemini", "openai"), default="none", help="Optional LLM query expansion.")
    p_search.add_argument("--dry-run", action="store_true", help="List ranked results without downloading.")
    p_search.add_argument("--json", action="store_true", help="JSON output (with --dry-run).")
    _add_dl_flags(p_search, "mp3")

    p_upd = sub.add_parser("update", help="Check and update Dionix from GitHub releases.")
    p_upd.add_argument("--check", action="store_true", help="Only check for a newer release.")
    p_upd.add_argument("--deps", action="store_true", help="Also upgrade yt-dlp, yt-dlp-ejs, and gallery-dl (non-frozen installs).")
    p_upd.add_argument("--json", action="store_true", help="Output result as JSON.")

    for name, help_text in (("gui", "Launch the graphical UI."), ("web", "Alias for gui (supports LAN hosting).")):
        p_web = sub.add_parser(name, help=help_text)
        p_web.add_argument("--host", default="127.0.0.1", help="Bind address (use 0.0.0.0 for LAN).")
        p_web.add_argument("--port", type=int, default=8765, help="Port number (default: 8765).")
        p_web.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory.")
        p_web.add_argument("--no-open", action="store_true", help="Do not auto-open browser.")
        p_web.add_argument("--token", default=None, help="Access token for LAN mode.")

    p_doc = sub.add_parser("doctor", help="Check yt-dlp, EJS, JS runtime, gallery-dl, ffmpeg, SSL, and updates.")
    p_doc.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory to check.")
    p_doc.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")

    p_desk = sub.add_parser("install-desktop", help="Add Dionix to Linux app menu/rofi or Windows Start Menu.")
    p_desk.add_argument("--uninstall", action="store_true", help="Remove installed menu entry.")
    p_desk.add_argument("--exec", dest="gui_exec", default=None, help="Override path to dionix-gui executable.")

    return parser


def _normalize_argv(argv: list[str]) -> list[str]:
    if argv and argv[0] in ("-update", "--update"):
        return ["update", *argv[1:]]
    return argv


def _handle_update(check_only: bool, include_deps: bool, as_json: bool) -> int:
    res = check_update() if check_only else update_desktop(include_deps=include_deps)
    if as_json:
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    if not res.get("ok"):
        print(f"Update check failed: {res.get('error')}", file=sys.stderr)
        return 1
    print(f"Current: v{res['current_version']}  |  Latest: v{res['latest_version']}  |  Mode: {res['install_mode']}")
    if check_only:
        if res["has_update"]:
            print(f"Update available! Release: {res['release_url']}")
            if res.get("asset"):
                print(f"Asset: {res['asset']['name']} -> {res['asset']['url']}")
        else:
            print("Already up to date.")
        return 0
    if res.get("error"):
        print(f"Error: {res['error']}", file=sys.stderr)
        return 1
    print(res.get("message") or "Done.")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_argv = _normalize_argv(list(sys.argv[1:] if argv is None else argv))
    parser = build_parser()
    args = parser.parse_args(raw_argv)

    if args.update and not args.command:
        return _handle_update(check_only=False, include_deps=False, as_json=False)
    if not args.command:
        parser.print_help()
        return 0

    if args.command == "update":
        return _handle_update(args.check, args.deps, args.json)

    if args.command == "doctor":
        report = check_environment(args.output.expanduser().resolve())
        print(json.dumps(report, indent=2) if args.json else format_report(report))
        return 0 if report["all_ok"] else 1

    if args.command in ("gui", "web"):
        run_web_server(args.host, args.port, args.output.expanduser().resolve(), not args.no_open, args.token)
        return 0

    if args.command == "install-desktop":
        try:
            if args.uninstall:
                removed = uninstall_desktop_entry()
                print("Removed: " + ", ".join(str(p) for p in removed) if removed else "Nothing to remove.")
            else:
                path = install_desktop_entry(args.gui_exec)
                print(f"Installed desktop entry: {path}")
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command in ("preview", "info"):
        opts = DownloadOptions(
            output_dir=default_download_dir(),
            single=args.single,
            cookies_file=args.cookies,
            cookies_from_browser=args.cookies_from_browser,
            proxy=args.proxy,
        )
        try:
            info = preview_url(args.url, opts)
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            _print_preview(info)
        return 0

    if args.command in ("single", "one"):
        opts = _opts(args, single=True)
        if args.preview:
            try:
                _print_preview(preview_url(args.url, opts))
                print("")
            except Exception as exc:
                print(f"[warn] Preview failed: {exc}", file=sys.stderr)
        try:
            item, warnings = download_one(args.url, opts, on_progress=_on_progress, idx=1, total=1)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        for w in warnings:
            print(f"[warn] {w}", file=sys.stderr)
        if item.status == "error":
            print(f"ERROR: {item.error}", file=sys.stderr)
            return 1
        print(f"{item.status.upper()}: {item.title}" + (f" -> {item.file_path}" if item.file_path else ""))
        return 0

    if args.command == "get":
        try:
            res = download_urls(args.urls, _opts(args), on_progress=_on_progress)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        _print_summary(res)
        return 0 if res.failed == 0 else 1

    if args.command == "search":
        media = args.media or infer_media(args.format)
        try:
            found = smart_search(args.query, count=max(1, min(200, args.count)), media=media, sources=args.sources, llm_provider=args.llm)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

        if args.dry_run:
            if args.json:
                print(json.dumps(found.to_dict(), indent=2))
            else:
                print(f"Query: {found.query} | Media: {found.media} | Sources: {', '.join(found.sources)}")
                if len(found.expanded_queries) > 1:
                    print(f"Expanded: {' | '.join(found.expanded_queries)}")
                for w in found.warnings:
                    print(f"[warn] {w}", file=sys.stderr)
                for idx, c in enumerate(found.candidates, start=1):
                    print(f"{idx:2d}. [{c.source:9s}] score={c.score:5.1f}  {_fmt_dur(c.duration)}  {c.title}\n    {c.url}")
            return 0

        for w in found.warnings:
            print(f"[warn] {w}", file=sys.stderr)
        if not found.candidates:
            print("No matching media found.", file=sys.stderr)
            return 1

        print(f"Downloading {len(found.candidates)} ranked {found.media} item(s) from {', '.join(found.sources)}...")
        targets = [{"url": c.url, "title": c.title, "source": c.source} for c in found.candidates]
        res = download_batch(targets, _opts(args), on_progress=_on_progress)
        _print_summary(res)
        return 0 if res.failed == 0 else 1

    return 2
