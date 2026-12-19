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
from .downloader import BatchResult, DownloadOptions, download_batch, download_urls
from .router import infer_media
from .search import smart_search
from .server import run_web_server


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


def _add_dl_flags(parser: argparse.ArgumentParser, default_format: str) -> None:
    parser.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory.")
    parser.add_argument("-f", "--format", default=default_format, help="mp3, m4a, flac, opus, wav, aac, mp4, mkv, webm, best, original.")
    parser.add_argument("-q", "--quality", default="best", help="best, 1080, 720, 480, 320, 192, 128.")
    parser.add_argument("-m", "--media", choices=("audio", "video", "image"), default=None, help="Force media type.")
    parser.add_argument("-j", "--jobs", type=int, default=4, help="Parallel workers (1-16).")
    parser.add_argument("--cookies", default=None, help="Path to cookies.txt.")
    parser.add_argument("--cookies-from-browser", default=None, help="chrome, firefox, edge, brave, opera.")
    parser.add_argument("--no-archive", action="store_true", help="Re-download previously archived IDs.")
    parser.add_argument("--no-meta", action="store_true", help="Skip embedding metadata.")
    parser.add_argument("--no-thumb", action="store_true", help="Skip embedding cover art.")
    parser.add_argument("--rate-limit", default=None, help="Speed cap per worker (e.g. 5M, 500K).")


def _opts(args: argparse.Namespace) -> DownloadOptions:
    return DownloadOptions(
        output_dir=args.output.expanduser().resolve(),
        fmt=args.format,
        quality=args.quality,
        media=args.media or infer_media(args.format),
        jobs=max(1, min(16, args.jobs)),
        embed_metadata=not args.no_meta,
        embed_thumbnail=not args.no_thumb,
        archive=not args.no_archive,
        cookies_file=args.cookies,
        cookies_from_browser=args.cookies_from_browser,
        playlist_limit=getattr(args, "limit", None),
        rate_limit=args.rate_limit,
    )


def _fmt_dur(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    mins, secs = divmod(int(round(seconds)), 60)
    return f"{mins}:{secs:02d}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dionix", description="Unified cross-platform bulk media downloader.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_get = sub.add_parser("get", help="Download URL(s) or playlists.")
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

    for name, help_text in (("gui", "Launch the beginner GUI."), ("web", "Alias for gui (supports LAN hosting for phones).")):
        p_web = sub.add_parser(name, help=help_text)
        p_web.add_argument("--host", default="127.0.0.1", help="Bind address (use 0.0.0.0 for LAN).")
        p_web.add_argument("--port", type=int, default=8765, help="Port number (default: 8765).")
        p_web.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory.")
        p_web.add_argument("--no-open", action="store_true", help="Do not auto-open browser.")
        p_web.add_argument("--token", default=None, help="Access token for LAN mode.")

    p_doc = sub.add_parser("doctor", help="Check yt-dlp, gallery-dl, ffmpeg, and install hints.")
    p_doc.add_argument("-o", "--output", type=Path, default=default_download_dir(), help="Output directory to check.")
    p_doc.add_argument("--json", action="store_true", help="Output diagnostics as JSON.")

    p_desk = sub.add_parser("install-desktop", help="Add Dionix to Linux app menu/rofi or Windows Start Menu.")
    p_desk.add_argument("--uninstall", action="store_true", help="Remove installed menu entry.")
    p_desk.add_argument("--exec", dest="gui_exec", default=None, help="Override path to dionix-gui executable.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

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
