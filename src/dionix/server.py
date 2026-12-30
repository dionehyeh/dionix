"""Zero-dependency HTTP server and REST API shared by desktop GUI and Android WebView."""

from __future__ import annotations

import hmac
import json
import mimetypes
import socket
import threading
import time
import urllib.parse
import uuid
import webbrowser
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .config import public_config, save_config
from .doctor import check_environment, default_download_dir, is_android_app
from .downloader import BatchResult, DownloadOptions, download_batch, download_urls, preview_url
from .router import AUDIO_FORMATS, IMAGE_FORMATS, VIDEO_FORMATS, is_http_url
from .search import smart_search
from .updater import REPO, check_update, detect_install_mode, update_desktop

_WEB_DIR = Path(__file__).parent / "web"


@dataclass
class Job:
    id: str
    kind: str
    label: str
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    total: int = 0
    done: int = 0
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    current_title: str = ""
    current_percent: float | None = None
    warnings: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self, include_events: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "status": self.status,
            "created_at": self.created_at,
            "total": self.total,
            "done": self.done,
            "succeeded": self.succeeded,
            "skipped": self.skipped,
            "failed": self.failed,
            "current_title": self.current_title,
            "current_percent": self.current_percent,
            "warnings": self.warnings,
            "error": self.error,
        }
        if include_events:
            data["events"] = self.events[-80:]
        return data


class AppState:
    def __init__(self, output_dir: Path, access_token: str | None = None) -> None:
        self.output_dir = output_dir.expanduser().resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.access_token = access_token or None
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def create_job(self, kind: str, label: str) -> Job:
        job = Job(id=uuid.uuid4().hex[:10], kind=kind, label=label)
        with self.lock:
            self.jobs[job.id] = job
            finished = [j for j in sorted(self.jobs.values(), key=lambda x: x.created_at) if j.status not in ("queued", "running")]
            for old in finished[: max(0, len(self.jobs) - 50)]:
                self.jobs.pop(old.id, None)
        return job

    def get_job(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self.lock:
            return [j.to_dict() for j in sorted(self.jobs.values(), key=lambda x: x.created_at, reverse=True)]

    def on_progress(self, job: Job, ev: dict[str, Any]) -> None:
        with self.lock:
            stage = ev.get("stage")
            if ev.get("total"):
                job.total = max(job.total, int(ev["total"]))
            if ev.get("title"):
                job.current_title = str(ev["title"])
            if stage == "downloading":
                job.current_percent = ev.get("percent")
            elif stage == "item_done":
                job.done += 1
                job.current_percent = None
                status = ev.get("status")
                if status == "ok":
                    job.succeeded += 1
                elif status == "skipped":
                    job.skipped += 1
                elif status == "error":
                    job.failed += 1
                job.events.append({k: ev.get(k) for k in ("stage", "status", "title", "url", "error", "file_path")})
            elif stage in ("expanding", "fallback", "info"):
                msg = ev.get("message") or ev.get("title") or ev.get("url")
                job.events.append({"stage": stage, "message": msg})
            job.events = job.events[-120:]

    def finish(self, job: Job, res: BatchResult) -> None:
        with self.lock:
            job.total = max(job.total, res.total)
            job.succeeded, job.skipped, job.failed = res.succeeded, res.skipped, res.failed
            job.done = res.succeeded + res.skipped + res.failed + res.cancelled
            job.warnings = list(dict.fromkeys(job.warnings + res.warnings))
            job.current_percent = None
            if job.cancel_event.is_set():
                job.status = "cancelled"
            elif res.total > 0 and res.succeeded == 0 and res.skipped == 0 and res.failed > 0:
                job.status = "error"
                job.error = next((i.error for i in res.items if i.error), "All downloads failed.")
            else:
                job.status = "done"


def _download_opts(state: AppState, body: dict[str, Any]) -> DownloadOptions:
    raw_dir = body.get("output_dir")
    out_dir = Path(raw_dir).expanduser().resolve() if isinstance(raw_dir, str) and raw_dir.strip() else state.output_dir
    try:
        jobs = max(1, min(16, int(body.get("jobs", 4))))
    except (TypeError, ValueError):
        jobs = 4
    limit = body.get("playlist_limit")
    try:
        playlist_limit = max(1, int(limit)) if limit not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        playlist_limit = None
    try:
        sleep_interval = max(0.0, min(60.0, float(body.get("sleep_interval") or 0.0)))
    except (TypeError, ValueError):
        sleep_interval = 0.0
    return DownloadOptions(
        output_dir=out_dir,
        fmt=str(body.get("format") or "best").strip().lower(),
        quality=str(body.get("quality") or "best").strip().lower(),
        media=str(body.get("media") or "").strip().lower() or None,
        jobs=jobs,
        embed_metadata=bool(body.get("embed_metadata", True)),
        embed_thumbnail=bool(body.get("embed_thumbnail", True)),
        archive=bool(body.get("archive", True)),
        cookies_from_browser=str(body.get("cookies_from_browser") or "").strip() or None,
        playlist_limit=playlist_limit,
        single=bool(body.get("single", False)),
        safe_mode=bool(body.get("safe_mode", False)),
        proxy=str(body.get("proxy") or "").strip() or None,
        sleep_interval=sleep_interval,
    )


def _list_files(root: Path, limit: int = 120) -> list[dict[str, Any]]:
    if not root.exists():
        return []
    files = [
        (p.stat().st_mtime, p)
        for p in root.rglob("*")
        if p.is_file()
        and not p.name.startswith(".")
        and not p.name.endswith((".sqlite3", ".part", ".ytdl", ".temp"))
        and ".temp." not in p.name
    ]
    files.sort(key=lambda item: item[0], reverse=True)
    return [
        {
            "name": p.name,
            "path": (rel := p.relative_to(root).as_posix()),
            "size": p.stat().st_size,
            "mtime": mtime,
            "url": f"/api/files/{urllib.parse.quote(rel)}",
        }
        for mtime, p in files[:limit]
    ]


def _make_handler(state: AppState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _static(self, filename: str, content_type: str) -> None:
            raw = (_WEB_DIR / filename).read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self, parsed: urllib.parse.ParseResult) -> bool:
            if not state.access_token:
                return True
            token = self.headers.get("X-Access-Token") or urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
            return bool(token) and hmac.compare_digest(token, state.access_token)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 2 * 1024 * 1024:
                raise ValueError("Request body too large.")
            if length <= 0:
                return {}
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def _spawn(self, job: Job, fn: Any) -> None:
            def run() -> None:
                job.status = "running"
                try:
                    state.finish(job, fn())
                except Exception as exc:
                    job.status = "error"
                    job.error = str(exc)

            threading.Thread(target=run, daemon=True).start()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            static_routes = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/index.html": ("index.html", "text/html; charset=utf-8"),
                "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),
                "/icon.svg": ("icon.svg", "image/svg+xml"),
            }
            if path in static_routes:
                self._static(*static_routes[path])
                return
            if not self._authorized(parsed):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing access token."})
                return
            if path == "/api/meta":
                self._json(HTTPStatus.OK, {
                    "version": __version__,
                    "repo": REPO,
                    "platform": "android" if is_android_app() else "desktop",
                    "install_mode": detect_install_mode(),
                    "output_dir": str(state.output_dir),
                    "formats": {"audio": list(AUDIO_FORMATS), "video": list(VIDEO_FORMATS), "image": list(IMAGE_FORMATS)},
                    "auth_required": bool(state.access_token),
                })
            elif path == "/api/update":
                abi = qs.get("abi", [None])[0]
                self._json(HTTPStatus.OK, check_update(abi=abi))
            elif path == "/api/config":
                self._json(HTTPStatus.OK, public_config())
            elif path == "/api/doctor":
                self._json(HTTPStatus.OK, check_environment(state.output_dir))
            elif path == "/api/jobs":
                self._json(HTTPStatus.OK, {"jobs": state.list_jobs()})
            elif path.startswith("/api/jobs/"):
                job = state.get_job(path[len("/api/jobs/"):].strip("/"))
                self._json(HTTPStatus.OK, job.to_dict(include_events=True)) if job else self._json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
            elif path == "/api/files":
                self._json(HTTPStatus.OK, {"output_dir": str(state.output_dir), "files": _list_files(state.output_dir)})
            elif path.startswith("/api/files/"):
                root = state.output_dir.resolve()
                target = (root / urllib.parse.unquote(path[len("/api/files/"):])).resolve()
                if not target.is_relative_to(root) or not target.is_file():
                    self._json(HTTPStatus.NOT_FOUND, {"error": "File not found."})
                    return
                mime, _ = mimetypes.guess_type(target.name)
                safe = target.name.replace('"', "")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(target.stat().st_size))
                self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
                self.end_headers()
                with target.open("rb") as fh:
                    while chunk := fh.read(65536):
                        self.wfile.write(chunk)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if not self._authorized(parsed):
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing access token."})
                return
            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                job = state.get_job(path[len("/api/jobs/"):-len("/cancel")].strip("/"))
                if not job:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                    return
                job.cancel_event.set()
                if job.status == "queued":
                    job.status = "cancelled"
                self._json(HTTPStatus.OK, {"ok": True, "job": job.to_dict()})
                return
            try:
                body = self._body()
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/config":
                save_config(body)
                self._json(HTTPStatus.OK, public_config())
            elif path == "/api/update":
                if is_android_app():
                    info = check_update(abi=str(body.get("abi") or "").strip() or None)
                    self._json(HTTPStatus.OK, info)
                else:
                    res = update_desktop(include_deps=bool(body.get("include_deps", False)))
                    self._json(HTTPStatus.OK, res)
            elif path == "/api/preview":
                url = str(body.get("url") or "").strip()
                if not url or not is_http_url(url):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "Provide a valid http/https URL to preview."})
                    return
                try:
                    opts = _download_opts(state, body)
                    self._json(HTTPStatus.OK, preview_url(url, opts))
                except Exception as exc:
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
            elif path == "/api/search":
                try:
                    res = smart_search(
                        str(body.get("query") or ""),
                        count=max(1, min(100, int(body.get("count", 10)))),
                        media=str(body.get("media") or "audio"),
                        sources=body.get("sources") or "auto",
                        llm_provider=body.get("llm") or None,
                    )
                    self._json(HTTPStatus.OK, res.to_dict())
                except (ValueError, TypeError) as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            elif path == "/api/jobs/url":
                raw = body.get("urls")
                urls = [u.strip() for u in (raw.splitlines() if isinstance(raw, str) else raw or []) if str(u).strip()]
                if not urls or any(not is_http_url(u) for u in urls):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "Provide valid http/https URL(s)."})
                    return
                opts = _download_opts(state, body)
                if opts.single:
                    urls = urls[:1]
                job = state.create_job("url", urls[0] if len(urls) == 1 else f"{len(urls)} URLs")
                self._spawn(job, lambda: download_urls(urls, opts, cancel_event=job.cancel_event, on_progress=lambda ev: state.on_progress(job, ev)))
                self._json(HTTPStatus.ACCEPTED, {"job": job.to_dict()})
            elif path == "/api/jobs/search":
                opts = _download_opts(state, body)
                items = body.get("items")
                query = str(body.get("query") or "").strip()
                if isinstance(items, list) and items:
                    targets = [
                        {"url": str(i["url"]), "title": str(i.get("title") or i["url"]), "source": str(i.get("source") or "")}
                        for i in items if isinstance(i, dict) and is_http_url(str(i.get("url") or ""))
                    ]
                    if not targets:
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "No valid URLs selected."})
                        return
                    job = state.create_job("search", f"{query or 'Selected'} ({len(targets)})")
                    job.total = len(targets)
                    self._spawn(job, lambda: download_batch(targets, opts, cancel_event=job.cancel_event, on_progress=lambda ev: state.on_progress(job, ev)))
                    self._json(HTTPStatus.ACCEPTED, {"job": job.to_dict()})
                    return
                if not query:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "Provide a query or selected items."})
                    return
                count = max(1, min(100, int(body.get("count", 10))))
                media = str(body.get("media") or "audio")
                sources = body.get("sources") or "auto"
                llm = body.get("llm") or None
                job = state.create_job("search", f"{query} ({count} {media})")

                def search_and_dl() -> BatchResult:
                    state.on_progress(job, {"stage": "info", "message": f"Searching for {count} {media} items..."})
                    found = smart_search(query, count=count, media=media, sources=sources, llm_provider=llm)
                    with state.lock:
                        job.warnings.extend(found.warnings)
                    targets = [{"url": c.url, "title": c.title, "source": c.source} for c in found.candidates]
                    job.total = len(targets)
                    if not targets:
                        raise RuntimeError("No matching media found.")
                    return download_batch(targets, opts, cancel_event=job.cancel_event, on_progress=lambda ev: state.on_progress(job, ev))

                self._spawn(job, search_and_dl)
                self._json(HTTPStatus.ACCEPTED, {"job": job.to_dict()})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    return Handler


def pick_free_port(host: str = "127.0.0.1", preferred: int = 8765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, preferred))
        except OSError:
            sock.bind((host, 0))
        return int(sock.getsockname()[1])


def create_server(host: str = "127.0.0.1", port: int = 8765, output_dir: Path | None = None, access_token: str | None = None) -> tuple[ThreadingHTTPServer, AppState]:
    state = AppState(output_dir or default_download_dir(), access_token=access_token)
    server = ThreadingHTTPServer((host, port), _make_handler(state))
    server.daemon_threads = True
    return server, state


def start_embedded(output_dir: str | None = None, host: str = "127.0.0.1", preferred_port: int = 8765) -> int:
    """Start server in a daemon thread and return the bound port (used by Android Chaquopy)."""
    port = pick_free_port(host, preferred_port)
    target = Path(output_dir) if output_dir else default_download_dir()
    server, _ = create_server(host=host, port=port, output_dir=target)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return port


def run_web_server(host: str = "127.0.0.1", port: int = 8765, output_dir: Path | None = None, open_browser: bool = True, access_token: str | None = None) -> None:
    actual_port = port if port != 8765 else pick_free_port(host, port)
    server, state = create_server(host, actual_port, output_dir=output_dir, access_token=access_token)
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{actual_port}"
    print(f"dionix v{__version__} GUI running at {url}")
    print(f"Output directory: {state.output_dir}")
    if host in ("0.0.0.0", "::") and not access_token:
        print("WARNING: Exposed on LAN without --token. Pass --token <secret> on shared Wi-Fi.")
    if access_token:
        print(f"Open with token: {url}/?token={access_token}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(f"{url}/?token={access_token}" if access_token else url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
