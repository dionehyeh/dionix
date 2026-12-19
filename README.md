# Dionix

Unified media downloader for **Linux**, **Windows**, and **Android**.  
One lightweight Python core and one monochrome **White / Dark** interface power the CLI, the beginner-friendly desktop GUI, and the standalone Android app.

Built on [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) and [`gallery-dl`](https://github.com/gallery-dl/gallery-dl) — no fragile custom scrapers, no Electron or Node bloat.

---

## Features

- **Beginner GUI (`dionix-gui`) + Power CLI (`dionix`)** — same engine, zero divergence.
- **White & Dark Modes** — clean monochrome UI with one-tap theme switching, first-run walkthrough, and starter presets (`Party Songs`, `Chill Lofi`, `Playlist Rip`, `Insta & FB`, `Pinterest`).
- **Multi-Platform Support** — YouTube, YouTube Music, Instagram (Reels, videos, and image carousels), Pinterest (pins, boards, search), Facebook, SoundCloud, TikTok, Reddit, X, and 1000+ other sites.
- **Smart Bulk Search (`dionix search`)** — tell Dionix what you need and how many (`"party songs"`, count `20`):
  - Searches `ytmusic`, `yt`, `sc`, or `pinterest` (or auto-picks by media type).
  - Ranks relevance, filters reactions/covers/hour-long mixes in song mode, deduplicates across sources, and prevents one channel from flooding results.
  - Optional AI query expansion (`--llm ollama | gemini | openai`) with clean fallback to heuristics.
- **Fast Parallel Downloads** — flat-extracts playlists and downloads tracks concurrently (`-j 4` default, up to `16`) with resume and duplicate skipping via archive tracking.
- **Desktop Menu Integration** — `dionix install-desktop` adds Dionix + icon to Linux app menus (**rofi**, GNOME, KDE, XFCE) and Windows Start Menu.
- **Standalone Android App** — thin Kotlin `WebView` + Chaquopy shell running the exact same Python core on-device, with **Share → Dionix** support and one-tap saves to `Downloads/Dionix`.

---

## Installation

All local release outputs live in `releases/` (gitignored):

```text
releases/
  linux/     Standalone tarball, unpacked binary bundle, quick-install.sh, README.txt
  windows/   install.bat, install.ps1, README.txt (CI builds .exe / setup.exe)
  android/   dionix-android.apk, README.txt
```

### Linux (Newbies & CLI)

#### Option 1 — Prebuilt standalone binary (no Python required)
```bash
tar -xzf releases/linux/dionix-linux-x86_64.tar.gz
cd dionix
./install.sh
```
Installs `dionix` and `dionix-gui` into `~/.local/bin` and adds **Dionix** to your app menu / **rofi**.

#### Option 2 — Run portable without installing
```bash
./releases/linux/dionix/dionix-gui
./releases/linux/dionix/dionix --help
```

#### Option 3 — Universal source installer (any distro / ARM64)
Uses `uv`, `pipx`, or a private venv automatically:
```bash
./packaging/quick-install.sh
```

#### Option 4 — Manual (`uv` or `pip`)
```bash
uv tool install .
# or
pipx install .
# or
pip install .

dionix install-desktop
```

### Windows (Newbies & CLI)

#### Option 1 — One-click installer script
Double-click `releases\windows\install.bat` (or run `packaging\install.ps1` in PowerShell).  
It installs `uv` if missing, installs `dionix` + `dionix-gui`, offers optional `ffmpeg` via `winget`, and creates a Start Menu shortcut.

#### Option 2 — Manual (`uv` or `pip`)
```powershell
uv tool install .
dionix install-desktop
```

#### Option 3 — Standalone `dionix-setup.exe` & portable zip
Native Windows `.exe` bundles cannot be cross-compiled from Linux. Push a `v*` tag (or run **Actions → Release → Run workflow**) on GitHub to build `dionix-setup.exe` and `dionix-windows-x86_64-portable.zip` automatically via `.github/workflows/release.yml`, or run locally on Windows:
```powershell
pip install -e . pyinstaller
pyinstaller --noconfirm packaging\dionix.spec
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\dionix.iss
```

### Android (Newbies & Termux)

#### Option 1 — Standalone APK (no PC needed)
1. Copy `releases/android/dionix-android.apk` to your Android phone.
2. Open it and allow *Install unknown apps* if prompted.
3. Launch **Dionix**, or share any link from YouTube / Instagram / Pinterest / Facebook via **Share → Dionix**.

> **Android ffmpeg:** Bundled directly via `io.github.junkfood02.youtubedl-android:ffmpeg` (`arm64-v8a` + `armeabi-v7a`), unpacked on first launch so on-device MP3 conversion, video merging, and cover art work offline.

#### Option 2 — Termux CLI + Mobile PWA
```bash
pkg update && pkg install -y python ffmpeg
termux-setup-storage
pip install .
dionix-gui
```
Open `http://127.0.0.1:8765` in Chrome and tap **Add to Home screen**.

### Optional: Install `ffmpeg`

`ffmpeg` is optional (without it, Dionix saves native streams instead of failing), but recommended for `mp3`/`flac`/`m4a`/`opus`/`wav` conversion, cover art embedding, and merging high-res `mp4`/`mkv`.

| OS / Distro | Command |
| --- | --- |
| Debian / Ubuntu | `sudo apt update && sudo apt install -y ffmpeg` |
| Arch / CachyOS | `sudo pacman -S ffmpeg` |
| Fedora | `sudo dnf install -y ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |
| macOS | `brew install ffmpeg` |
| Android (Termux) | `pkg install -y ffmpeg` |

Run `dionix doctor` anytime to verify dependencies.

---

## Usage

### Beginner GUI

Launch from terminal, **Start Menu**, or **rofi / app menu**:
```bash
dionix-gui
```

- **Home**: live progress bar, starter presets, and quick links to **Paste Link** or **Smart Bulk**.
- **White / Dark button**: toggles monochrome light and dark modes (saved locally and synced with Android system bars).
- **Link**: paste one or more URLs, pick a preset (`MP4 Video`, `MP3 Music`, `Best Video`, `Images`), and expand *Advanced options* only if needed.
- **Bulk**: describe what you want + count, tap **Preview Picks** to inspect/uncheck items before downloading, or tap **Download All**.
- **Files**: monitor active jobs, cancel anytime, and tap **Save** to download files to your browser or Android `Downloads/Dionix`.

### CLI Cookbook

#### URLs & Playlists (`dionix get`)
```bash
# Single video (1080p MP4)
dionix get "https://www.youtube.com/watch?v=..." -f mp4 -q 1080

# Parallel playlist download (320kbps MP3, 6 workers)
dionix get "https://music.youtube.com/playlist?list=..." -f mp3 -q 320 -j 6

# Instagram Reel or image post (with browser cookies if login required)
dionix get "https://www.instagram.com/p/..." --cookies-from-browser firefox

# Pinterest pin or board (capped to 50 items)
dionix get "https://www.pinterest.com/..." --limit 50

# Facebook video
dionix get "https://www.facebook.com/..." -f mp4
```

#### Smart Bulk Search (`dionix search`)
```bash
# Top 20 deduplicated party songs as MP3
dionix search "party songs" -n 20 -f mp3 -j 6

# Preview ranked matches without downloading
dionix search "chill lofi" -n 15 --dry-run

# Pick one or multiple sources: auto, yt, ytmusic, sc, pinterest
dionix search "gym phonk" -n 15 --sources ytmusic,sc -f mp3
dionix search "minimalist desk setup" -n 25 -m image --sources pinterest

# Optional AI query expansion (falls back cleanly to heuristics)
dionix search "90s road trip vibe" -n 25 --llm ollama
GEMINI_API_KEY=... dionix search "90s road trip vibe" -n 25 --llm gemini
OPENAI_API_KEY=... dionix search "90s road trip vibe" -n 25 --llm openai
```

#### LAN Web Hosting (`dionix web`)
```bash
dionix web --host 0.0.0.0 --token mysecret
```

#### Common Flags

| Flag | Description |
| --- | --- |
| `-o, --output DIR` | Output folder (default: `~/Downloads/dionix`) |
| `-f, --format FMT` | `mp3`, `m4a`, `flac`, `opus`, `wav`, `aac`, `bestaudio`, `mp4`, `mkv`, `webm`, `best`, `original` |
| `-q, --quality VAL` | `best`, `1080`, `720`, `480`, `320`, `192`, `128` |
| `-m, --media TYPE` | Force `audio`, `video`, or `image` |
| `-j, --jobs N` | Parallel download workers (`1`–`16`, default `4`) |
| `--cookies FILE` | Netscape `cookies.txt` path |
| `--cookies-from-browser NAME` | `chrome`, `firefox`, `edge`, `brave`, `opera` |
| `--no-archive` | Re-download items already stored in `.dionix_archive.txt` |
| `--rate-limit SPEED` | Per-worker speed cap (e.g. `5M`, `500K`) |

#### Optional LLM Environment Variables

| Provider | Variables |
| --- | --- |
| **Ollama** | `OLLAMA_URL` (default `http://127.0.0.1:11434`), `OLLAMA_MODEL` (default `llama3.2`) |
| **Gemini** | `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-2.0-flash`) |
| **OpenAI-compatible** | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` (default `gpt-4o-mini`) |

---

## Project Structure

```text
src/dionix/          Single shared core + REST API + White/Dark UI
  cli.py             `dionix` CLI (get, search, gui, web, doctor, install-desktop)
  gui.py             `dionix-gui` launcher
  desktop.py         Linux `.desktop` + Windows Start Menu `.lnk` installer
  router.py          URL & source routing (yt-dlp vs gallery-dl)
  downloader.py      Parallel downloader, playlist expansion, archive/resume
  search.py          Multi-source search, ranking, dedup, optional LLM expansion
  doctor.py          Dependency checks and install hints
  server.py          Stdlib HTTP server + `start_embedded()` for Android
  web/               Shared responsive UI (index.html, manifest.json, icon.svg)
packaging/           PyInstaller spec, install.sh, quick-install.sh, install.ps1, dionix.iss
android/             Thin Kotlin WebView + Chaquopy app reusing ../../src
releases/            Local build outputs (gitignored: linux/, windows/, android/)
tests/               Unit tests
.github/workflows/   GitHub Actions CI/CD release pipeline
```

## Development & Tests

```bash
uv venv
uv pip install -e .
.venv/bin/python -m unittest discover -s tests -v
```

## Legal

Respect platform terms of service and copyright law. Only download media you have permission to save.
