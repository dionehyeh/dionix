# projectmem - dionix

_Last updated: 2026-12-19_

## Project purpose
Unified media downloader for **Linux**, **Windows**, and **Android**. One small Python core (`src/dionix/`) and one responsive UI (`src/dionix/web/`) power everything — CLI, beginner GUI, desktop installers, and standalone Android APK.

## Recent issues
- No issues logged yet.

## Decisions
- Use Python >=3.10 with yt-dlp + gallery-dl + stdlib HTTP/UI for zero-bloat cross-platform support (Linux, Windows, Android Termux). [pyproject.toml]
- Smart bulk search uses deterministic heuristic scoring/dedup by default, with optional stdlib HTTP LLM query expansion (Ollama/Gemini/OpenAI). [src/yt_ripper/smart_search.py]
- GUI wrapper is a responsive, zero-CDN, self-contained PWA served by stdlib ThreadingHTTPServer so it works on Linux, Windows, and Android browsers without GUI toolkits. [src/yt_ripper/web/]
- Rebranded package to dionix with unified scripts: dionix (CLI) and dionix-gui (GUI launcher). Removed src/yt_ripper/ to keep a single clean core. [pyproject.toml]
- Android app is a thin Kotlin WebView + Chaquopy shell referencing ../src/dionix directly (no duplicated Python code), built via GitHub Actions since local machine has no Java/Android SDK. [android/]
- Bundled Android ffmpeg/ffprobe via io.github.junkfood02.youtubedl-android:ffmpeg:0.18.1 (arm64-v8a + armeabi-v7a) with useLegacyPackaging=true, FFmpeg.getInstance().init() in MainActivity, and DIONIX_FFMPEG + LD_LIBRARY_PATH wired into doctor.py and downloader.py (ffmpeg_location). [android/app/build.gradle.kts]

## Notes
- Key files: cli.py (get/search/web/doctor), router.py (URL & source routing), downloader.py (parallel yt-dlp/gallery-dl), smart_search.py (heuristic rank/dedup + optional LLM), server.py + web/index.html (stdlib mobile PWA). [src/yt_ripper/]
- gotcha: Android APK build requires CI/GitHub Actions (no local Java/Android SDK) and currently omits ARM ffmpeg; native streams work, add ffmpeg jniLibs for on-device transcoding. [android/app/build.gradle.kts]
- Redesigned GUI in monochrome White/Dark mode with onboarding splash, starter presets, and AndroidBridge/shared_url hooks. Added Android Share-Sheet, launcher icons, and DownloadManager saving in MainActivity.kt. [src/dionix/web/index.html]
- Added pluginManagement and dependencyResolutionManagement repositories (google, mavenCentral, gradlePluginPortal) so Gradle 8.7 + Chaquopy 15 builds Android APK cleanly. [android/settings.gradle.kts]
- Built Linux PyInstaller bundle (34MB tar.gz) and real Android APK (39MB, arm64-v8a + armeabi-v7a, Python 3.11 + yt-dlp + gallery-dl + dionix UI) in user-space (~/.local/opt, ~/Android/Sdk, no sudo). Windows has install.bat/install.ps1; native .exe requires Windows or GitHub Actions CI. [releases/]

## Key files
- `pyproject.toml`
- `downloader.py`
- `android/app/build.gradle.kts`
- `src/yt_ripper/smart_search.py`
- `src/yt_ripper/web/`
- `server.py`
- `cli.py`
- `router.py`
- `web/index.html`
- `src/yt_ripper/`
- `smart_search.py`
- `android/`
- `MainActivity.kt`
- `src/dionix/web/index.html`
- `android/settings.gradle.kts`
- `install.bat/install.ps1`
- `releases/`
- `/.local`
- `doctor.py`

## Open questions
- None logged yet.
