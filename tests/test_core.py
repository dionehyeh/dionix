"""Unit tests for dionix core routing, search ranking, options, desktop entry, and HTTP API."""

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
from unittest.mock import patch

from dionix.config import load_config, public_config, save_config
from dionix.desktop import install_desktop_entry, uninstall_desktop_entry
from dionix.downloader import DownloadOptions, build_ytdlp_options
from dionix.router import normalize_sources, route_url
from dionix.search import (
    Candidate,
    expand_query_with_llm,
    filter_and_deduplicate,
    format_error,
    heuristic_expand,
    normalize_title,
    score_candidate,
)
from dionix.server import create_server, pick_free_port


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
        # Preserve non-Latin scripts so distinct songs do not collapse together.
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

    def test_ffmpeg_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_ff = Path(tmp) / "libffmpeg.so"
            fake_ff.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {"DIONIX_FFMPEG": str(fake_ff)}):
                opts = DownloadOptions(output_dir=Path(tmp), fmt="mp3", quality="192", media="audio")
                ydl_opts, warn = build_ytdlp_options(opts)
                self.assertEqual(warn, [])
                self.assertEqual(ydl_opts["ffmpeg_location"], str(fake_ff))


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
                # Empty update preserves existing secret; clear flag wipes it.
                save_config({"gemini_api_key": ""})
                self.assertEqual(load_config()["gemini_api_key"], "AIzaSecret1234")
                save_config({"clear_gemini_api_key": True})
                self.assertEqual(load_config()["gemini_api_key"], "")

    def test_token_auth_icon_and_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            secret = out_dir.parent / "secret.txt"
            (out_dir / "hello.txt").write_text("hi", encoding="utf-8")
            server, _ = create_server("127.0.0.1", 0, output_dir=out_dir, access_token="s3cr3t")
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                    html = resp.read()
                    self.assertIn(b"Dionix", html)
                    self.assertIn(b"theme-toggle", html)
                    self.assertIn(b"shared_url", html)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/icon.svg") as resp:
                    self.assertEqual(resp.headers.get("Content-Type"), "image/svg+xml")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/doctor")
                self.assertEqual(ctx.exception.code, 401)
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
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
