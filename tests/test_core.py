"""Unit tests for dionix core routing, search ranking, options, preview, updater, CLI, and HTTP API."""

from __future__ import annotations

import json
import os
import platform
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

from dionix.cli import _normalize_argv, build_parser
from dionix.config import load_config, public_config, save_config
from dionix.desktop import install_desktop_entry, uninstall_desktop_entry
from dionix.doctor import _FFMPEG_CACHE, detect_js_runtimes, ffmpeg_bin, ffmpeg_error, format_error
from dionix.downloader import DownloadOptions, _compact_warning, _is_ffmpeg_missing_error, build_ytdlp_options, is_rate_limit_error, preview_url
from dionix.router import normalize_sources, route_url
from dionix.search import (
    Candidate,
    expand_query_with_llm,
    filter_and_deduplicate,
    heuristic_expand,
    normalize_title,
    score_candidate,
)
from dionix.server import create_server, pick_free_port
from dionix.updater import is_newer_version, parse_version, pick_release_asset


class RouterTests(unittest.TestCase):
    def test_route_pinterest_to_gallery_dl(self) -> None:
        route = route_url("https://www.pinterest.com/pin/123456/")
        self.assertEqual((route.engine, route.platform), ("gallery-dl", "pinterest"))

    def test_route_instagram_has_gallery_fallback(self) -> None:
        route = route_url("https://www.instagram.com/p/ABC123/")
        self.assertEqual((route.engine, route.platform), ("yt-dlp-fallback-gallery-dl", "instagram"))

    def test_route_ytmusic_to_ytdlp(self) -> None:
        route = route_url("https://music.youtube.com/playlist?list=PL123")
        self.assertEqual((route.engine, route.platform), ("yt-dlp", "ytmusic"))

    def test_reject_non_http_url(self) -> None:
        with self.assertRaises(ValueError):
            route_url("file:///etc/passwd")

    def test_normalize_sources(self) -> None:
        self.assertEqual(normalize_sources("auto", "audio"), ["ytmusic", "yt", "sc"])
        self.assertEqual(normalize_sources("auto", "image"), ["pinterest"])
        self.assertEqual(normalize_sources("ytm,sc,yt", "audio"), ["ytmusic", "sc", "yt"])
        with self.assertRaises(ValueError):
            normalize_sources("bogus", "audio")


class SearchTests(unittest.TestCase):
    def test_normalize_title(self) -> None:
        self.assertEqual(
            normalize_title("Daft Punk - One More Time (Official Video) [4K]"),
            normalize_title("Daft Punk - One More Time (Lyrics)"),
        )
        self.assertNotEqual(
            normalize_title("നന്മനിറഞ്ഞ മറിയമേ"),
            normalize_title("അത്യുന്നതനുടെ മറവിൽ"),
        )

    def test_heuristic_expand_and_format_error(self) -> None:
        self.assertGreaterEqual(len(heuristic_expand("syriac malayalam hymns", 20, "audio")), 2)
        self.assertEqual(heuristic_expand("syriac malayalam hymns", 5, "audio"), ["syriac malayalam hymns"])

        class FakeErr(Exception):
            unexpected_errors = [OSError("bad cert"), RuntimeError("boom")]

        msg = format_error(FakeErr("Unable to handle request: 2 unexpected error(s)"))
        self.assertIn("OSError: bad cert", msg)
        self.assertIn("RuntimeError: boom", msg)

    def test_score_prefers_song_over_reaction_and_mix(self) -> None:
        good = score_candidate(Candidate("1", "Party Rock Anthem (Official Audio)", "https://x/1", "ytmusic", "LMFAO - Topic", 260, 5_000_000), "party songs", "audio")
        reaction = score_candidate(Candidate("2", "Party Rock Anthem REACTION", "https://x/2", "yt", "Reactor", 600, 20_000), "party songs", "audio")
        mix = score_candidate(Candidate("3", "Party Songs 1 Hour Mix", "https://x/3", "yt", "DJ", 3600, 9_000_000), "party songs", "audio")
        self.assertGreater(good.score, reaction.score)
        self.assertGreater(good.score, mix.score)

    def test_dedup_and_filter_long_mix(self) -> None:
        c1 = score_candidate(Candidate("a", "Blinding Lights (Official Video)", "https://yt/a", "yt", duration=200, view_count=1000), "blinding lights", "audio")
        c2 = score_candidate(Candidate("b", "Blinding Lights (Lyrics)", "https://ytm/b", "ytmusic", duration=200, view_count=100000), "blinding lights", "audio")
        c3 = score_candidate(Candidate("c", "Blinding Lights 1 Hour Loop", "https://yt/c", "yt", duration=3600, view_count=500000), "blinding lights", "audio")
        ranked = filter_and_deduplicate([c1, c2, c3], count=5, media="audio", query="blinding lights")
        self.assertEqual([c.id for c in ranked], ["b"])

    def test_llm_expansion_and_fallback(self) -> None:
        with patch("dionix.search._http_post_json", return_value={"response": '["upbeat pop hits", "dance anthems"]'}):
            queries, warn = expand_query_with_llm("party songs", 10, "audio", provider="ollama")
            self.assertIsNone(warn)
            self.assertIn("upbeat pop hits", queries)

        with patch("dionix.search._http_post_json", side_effect=OSError("refused")):
            queries, warn = expand_query_with_llm("party songs", 10, "audio", provider="ollama")
            self.assertEqual(queries, ["party songs"])
            self.assertIsNotNone(warn)


class DownloaderOptionsTests(unittest.TestCase):
    def test_audio_ffmpeg_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opts = DownloadOptions(output_dir=Path(tmp), fmt="mp3", quality="320", media="audio")
            ydl_ok, warn_ok = build_ytdlp_options(opts, ffmpeg_available=True)
            self.assertEqual(warn_ok, [])
            self.assertTrue(any(pp["key"] == "FFmpegExtractAudio" for pp in ydl_ok["postprocessors"]))

            ydl_no, warn_no = build_ytdlp_options(opts, ffmpeg_available=False)
            self.assertTrue(warn_no)
            self.assertNotIn("postprocessors", ydl_no)

    def test_video_quality_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opts = DownloadOptions(output_dir=Path(tmp), fmt="mp4", quality="720", media="video")
            ydl_ok, _ = build_ytdlp_options(opts, ffmpeg_available=True)
            self.assertIn("height<=720", ydl_ok["format"])
            self.assertEqual(ydl_ok["merge_output_format"], "mp4")

    def test_js_runtime_single_safe_mode_and_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            opts = DownloadOptions(
                output_dir=Path(tmp),
                fmt="mp3",
                media="audio",
                single=True,
                safe_mode=True,
                proxy="http://127.0.0.1:8080",
            )
            ydl_opts, _ = build_ytdlp_options(
                opts,
                ffmpeg_available=True,
                js_runtimes_override={"node": {"path": "/usr/bin/node"}},
            )
            self.assertEqual(ydl_opts["js_runtimes"], {"node": {"path": "/usr/bin/node"}})
            self.assertTrue(ydl_opts["noplaylist"])
            self.assertEqual(ydl_opts["proxy"], "http://127.0.0.1:8080")
            self.assertGreaterEqual(ydl_opts["sleep_interval"], 1.5)
            self.assertIn("retry_sleep_functions", ydl_opts)

    def test_detect_js_runtime_env_override(self) -> None:
        with patch.dict(os.environ, {"DIONIX_JS_RUNTIME": "node:/opt/node/bin/node"}):
            self.assertEqual(detect_js_runtimes(), {"node": {"path": "/opt/node/bin/node"}})

    def test_rate_limit_detection(self) -> None:
        self.assertTrue(is_rate_limit_error("ERROR: HTTP Error 429: Too Many Requests"))
        self.assertTrue(is_rate_limit_error("Sign in to confirm you're not a bot"))
        self.assertFalse(is_rate_limit_error("Unsupported URL"))

    def test_ffmpeg_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_ff = Path(tmp) / "libffmpeg.so"
            fake_ff.write_text("", encoding="utf-8")
            ok_proc = MagicMock(returncode=0, stdout="ffmpeg version test\n", stderr="")
            bad_proc = MagicMock(returncode=1, stdout="", stderr="CANNOT LINK EXECUTABLE\n")
            _FFMPEG_CACHE.clear()
            with patch.dict(os.environ, {"DIONIX_FFMPEG": str(fake_ff)}), patch("dionix.doctor.subprocess.run", return_value=ok_proc):
                opts = DownloadOptions(output_dir=Path(tmp), fmt="mp3", quality="192", media="audio")
                ydl_opts, warn = build_ytdlp_options(opts)
                self.assertEqual(warn, [])
                self.assertEqual(ydl_opts["ffmpeg_location"], str(fake_ff))
            _FFMPEG_CACHE.clear()
            with patch.dict(os.environ, {"DIONIX_FFMPEG": str(fake_ff)}), patch("dionix.doctor.subprocess.run", return_value=bad_proc), patch("shutil.which", return_value=None):
                self.assertIsNone(ffmpeg_bin())
                self.assertIn("CANNOT LINK", ffmpeg_error() or "")
                opts = DownloadOptions(output_dir=Path(tmp), fmt="mp3", quality="192", media="audio")
                ydl_opts, warn = build_ytdlp_options(opts)
                self.assertTrue(warn)
                self.assertNotIn("postprocessors", ydl_opts)

    def test_compact_warnings_and_ffmpeg_error_match(self) -> None:
        self.assertTrue(_is_ffmpeg_missing_error("ERROR: Postprocessing: ffmpeg not found. Please install"))
        self.assertIn("No JS runtime", _compact_warning("[youtube] No supported JavaScript runtime could be found. Only deno..."))

    def test_preview_url_single_metadata(self) -> None:
        fake_info = {
            "title": "Demo Song",
            "uploader": "Artist",
            "duration": 185,
            "view_count": 42000,
            "thumbnail": "https://img/thumb.jpg",
            "formats": [
                {"vcodec": "avc1", "acodec": "none", "height": 1080, "filesize": 50_000_000},
                {"vcodec": "avc1", "acodec": "none", "height": 720, "filesize": 25_000_000},
                {"vcodec": "none", "acodec": "opus", "ext": "webm", "filesize": 3_000_000},
            ],
        }
        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value.extract_info.return_value = fake_info
        with patch("yt_dlp.YoutubeDL", return_value=fake_ydl):
            res = preview_url("https://www.youtube.com/watch?v=abc123")
        self.assertEqual(res["title"], "Demo Song")
        self.assertEqual(res["video_heights"], [1080, 720])
        self.assertEqual(res["audio_formats"], ["webm"])
        self.assertEqual(res["best_size_bytes"], 50_000_000)


class UpdaterAndCliTests(unittest.TestCase):
    def test_version_compare(self) -> None:
        self.assertEqual(parse_version("v0.3.0"), (0, 3, 0))
        self.assertTrue(is_newer_version("v0.3.0", "0.2.1"))
        self.assertFalse(is_newer_version("0.2.1", "0.2.1"))
        self.assertFalse(is_newer_version("0.2.0", "0.3.0"))

    def test_pick_release_asset_android_abi(self) -> None:
        assets = [
            {"name": "dionix-android-armeabi-v7a.apk", "size": 10, "browser_download_url": "https://x/v7a.apk"},
            {"name": "dionix-android-arm64-v8a.apk", "size": 20, "browser_download_url": "https://x/arm64.apk"},
            {"name": "dionix-linux-x86_64.tar.gz", "size": 30, "browser_download_url": "https://x/linux.tar.gz"},
            {"name": "dionix-setup.exe", "size": 40, "browser_download_url": "https://x/setup.exe"},
        ]
        self.assertEqual(pick_release_asset(assets, platform_name="android", abi="arm64-v8a")["name"], "dionix-android-arm64-v8a.apk")
        self.assertEqual(pick_release_asset(assets, platform_name="android", abi="armeabi-v7a")["name"], "dionix-android-armeabi-v7a.apk")
        self.assertEqual(pick_release_asset(assets, platform_name="linux")["name"], "dionix-linux-x86_64.tar.gz")
        self.assertEqual(pick_release_asset(assets, platform_name="windows")["name"], "dionix-setup.exe")

    def test_cli_revamp_and_dash_update(self) -> None:
        self.assertEqual(_normalize_argv(["-update", "--check"]), ["update", "--check"])
        self.assertEqual(_normalize_argv(["--update"]), ["update"])
        parser = build_parser()
        self.assertEqual(parser.parse_args(_normalize_argv(["-update", "--check"])).command, "update")
        self.assertEqual(parser.parse_args(["single", "https://example.com/v"]).command, "single")
        self.assertEqual(parser.parse_args(["one", "https://example.com/v"]).command, "one")
        self.assertEqual(parser.parse_args(["preview", "https://example.com/v"]).command, "preview")


class DesktopAndServerTests(unittest.TestCase):
    def test_pick_free_port(self) -> None:
        port = pick_free_port("127.0.0.1", 0)
        self.assertGreater(port, 0)

    def test_linux_desktop_entry_install_and_remove(self) -> None:
        if platform.system() != "Linux":
            self.skipTest("Linux-specific desktop entry test")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                desktop_path = install_desktop_entry("/usr/local/bin/dionix-gui")
                self.assertTrue(desktop_path.exists())
                content = desktop_path.read_text(encoding="utf-8")
                self.assertIn("Exec=/usr/local/bin/dionix-gui", content)
                self.assertIn("Name=Dionix", content)
                removed = uninstall_desktop_entry()
                self.assertTrue(removed)
                self.assertFalse(desktop_path.exists())

    def test_config_store_masks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"DIONIX_CONFIG_DIR": tmp}):
                save_config({"llm_provider": "gemini", "gemini_api_key": "AIzaSecret1234", "youtube_api_key": "YTKey9999"})
                raw = load_config()
                self.assertEqual(raw["gemini_api_key"], "AIzaSecret1234")
                pub = public_config()
                self.assertTrue(pub["has_gemini_api_key"])
                self.assertEqual(pub["gemini_api_key_hint"], "...1234")
                self.assertNotIn("gemini_api_key", pub)
                save_config({"gemini_api_key": ""})
                self.assertEqual(load_config()["gemini_api_key"], "AIzaSecret1234")
                save_config({"clear_gemini_api_key": True})
                self.assertEqual(load_config()["gemini_api_key"], "")

    def test_token_auth_meta_preview_and_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            secret = out_dir.parent / "secret.txt"
            (out_dir / "hello.txt").write_text("hi", encoding="utf-8")
            (out_dir / "skip.temp.webm").write_text("tmp", encoding="utf-8")
            (out_dir / "skip.ytdl").write_text("tmp", encoding="utf-8")
            server, _ = create_server("127.0.0.1", 0, output_dir=out_dir, access_token="s3cr3t")
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                    html = resp.read()
                    self.assertIn(b"Dionix", html)
                    self.assertIn(b"theme-toggle", html)
                    self.assertIn(b"setup-overlay", html)
                    self.assertIn(b"preview-btn", html)
                    self.assertIn(b"apply-update-btn", html)
                    self.assertIn(b"shared_url", html)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/icon.svg") as resp:
                    self.assertEqual(resp.headers.get("Content-Type"), "image/svg+xml")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/doctor")
                self.assertEqual(ctx.exception.code, 401)
                req_meta = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/meta",
                    headers={"X-Access-Token": "s3cr3t"},
                )
                with urllib.request.urlopen(req_meta) as resp:
                    meta = json.loads(resp.read().decode())
                    self.assertEqual(meta["version"], "0.4.0")
                    self.assertIn(meta["platform"], ("desktop", "android"))
                req_bad = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/files/..%2F{secret.name}",
                    headers={"X-Access-Token": "s3cr3t"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(req_bad)
                self.assertEqual(ctx2.exception.code, 404)
                req_ok = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/files/hello.txt",
                    headers={"X-Access-Token": "s3cr3t"},
                )
                with urllib.request.urlopen(req_ok) as resp:
                    self.assertEqual(resp.read(), b"hi")
                req_files = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/files",
                    headers={"X-Access-Token": "s3cr3t"},
                )
                with urllib.request.urlopen(req_files) as resp:
                    names = [f["name"] for f in json.loads(resp.read().decode())["files"]]
                    self.assertEqual(names, ["hello.txt"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
