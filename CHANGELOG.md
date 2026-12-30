# Changelog

All notable changes to Dionix are documented in this file.

## v0.4.0 - 2026-12-30

### Fixed
- **Android `ffmpeg not found` postprocessing error:** `doctor.py` now probes `ffmpeg -version` before claiming `ffmpeg` is available, `MainActivity.kt` dynamically locates `libavcodec.so*` inside `noBackupFilesDir/youtubedl-android`, appends `nativeLibraryDir` to `LD_LIBRARY_PATH`, verifies `libffmpeg.so -version`, and logs any exact linker/init error into `DIONIX_FFMPEG_ERROR`. `downloader.py` also retries without postprocessing when ffmpeg fails, saving native audio/video instead of failing every item.
- **Noisy JS runtime warning walls:** Compacted the verbose multi-line `yt-dlp` JS runtime warning into a single clear hint.
- **Saved Files temp artifacts:** Excluded `.ytdl`, `.temp`, and `.temp.*` files from the Saved Files listing.
- **Mobile UI overflow:** Fixed long Android folder paths overflowing past card edges (`overflow-wrap: anywhere`), added safe-area insets and `overflow-x: hidden`, and cleaned up header spacing on narrow screens.

### Changed
- **Complete UI & logo redesign:** Rebuilt the interface in a warm tactile editorial aesthetic — Warm Cream light mode (`#faf3ea`), Espresso dark mode (`#11100e`), signature honey-butter hero card (`#fbd887`) with crisp progress blocks, pastel trio stat tiles (`Saved` / `Active` / `Checks OK`), activity heatmap grid, rounded-square icon rows, floating espresso bottom dock with centered Link button, and 5 solid accent palettes (`Tangerine`, `Honey`, `Sage`, `Sky`, `Berry`).
- **New brand mark & Android onboarding:** Updated `icon.svg`, Android adaptive launcher icon, splash screen, and Android 3-step onboarding card to match the new warm editorial theme.

## v0.3.0 - 2026-12-29

### Fixed
- **YouTube and YouTube Music HTTP 403 errors:** Auto-detect installed JavaScript runtimes (`deno`, `node`, `bun`, `quickjs`, or `DIONIX_JS_RUNTIME`), bundle `yt-dlp-ejs` (48 KB pure Python), fall back to `remote_components: ["ejs:github"]` when EJS is absent, and surface actionable runtime/rate-limit warnings.
- **Packaged `gallery-dl` failures (Linux tarball, Windows `.exe`, Android APK):** Replaced `[sys.executable, "-m", "gallery_dl"]` subprocess calls with a locked in-process `gallery_dl.job.DownloadJob` / `DataJob` runner so Pinterest and gallery downloads work without a separate Python binary.
- **Hidden download errors and playlist SSL:** Unwrap `NoSupportingHandlers` details via `format_error()` in `_run_ytdlp` and ensure `ensure_ca_bundle()` runs in `expand_playlist()` and `preview_url()`.
- **Android Downloads saving:** Save downloaded files straight to `Downloads/Dionix` via `MediaStore.Downloads` on Android 10+ instead of relying on `DownloadManager` over cleartext `127.0.0.1`.
- **Android update conflicts ("App already exists / package conflicts"):** Added release signing config via GitHub Actions secrets (`ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`) so releases share one consistent signature. (Note: uninstall any previous debug-signed APK once before moving to consistently signed releases.)

### Added
- **In-app GitHub updater (all platforms):** Checks the latest GitHub release, picks the matching asset (Linux tarball, Windows setup/zip, or Android ABI APK), and installs updates on desktop (`frozen`, `uv`, `pipx`, `pip`) or via `FileProvider` + `REQUEST_INSTALL_PACKAGES` on Android.
- **CLI revamp:**
  - `dionix single <url>` (alias `one`) for individual item downloads (`--no-playlist`, optional `--preview`).
  - `dionix preview <url>` (alias `info`) to inspect title, creator, duration, views, qualities, size estimate, and thumbnail (`--json`).
  - `dionix update` (also `dionix -update` and `dionix --update`) with `--check` and `--deps`.
  - `--safe`, `--sleep`, and `--proxy` flags for rate-limit handling.
  - `doctor` now checks `yt-dlp-ejs` and available JS runtimes.
- **Media preview and single mode in GUI:** Single Item vs Batch/Playlist toggle, thumbnail/metadata preview card with clickable quality pills, and thumbnails in smart bulk search picks.
- **Rate-limit workarounds:** Safe Mode (`--safe` / GUI toggle) with pacing (`sleep_interval`), proxy support, reduced concurrency (max 2 workers), exponential backoff with jitter retries, and alternate YouTube client retry fallback on 403.
- **Android download progress notifications:** Live progress bar, item count, completion, and error notifications (`POST_NOTIFICATIONS` + background poller).
- **Android 3-step first-time setup:** Theme/accent choice, notification permission + live engine check, and default format/safe-mode selection. Desktop/web now opens straight into Home with no onboarding overlay.

### Changed
- **New logo & eye-strain-friendly UI:** Redesigned geometric gradient "D" icon (SVG + Android adaptive vector icon), Soft Dark (`#14171d`, no pure black) and Paper White (`#f4f2ec`) themes, 6 switchable accent palettes (`Iris`, `Emerald`, `Coral`, `Amber`, `Ocean`, `Slate`), and GPU-composited animations respecting `prefers-reduced-motion`.
- **Smaller Android APKs:** Enabled ABI splits (`arm64-v8a` and `armeabi-v7a`, distinct `versionCode` offsets `42`/`41`) and R8 minification/resource shrinking for release builds, cutting each APK roughly in half compared to the ~95 MB universal build.
- **Automated GitHub Releases:** Workflow publishes Linux, Windows, and split Android APKs with changelog notes on `v*` tags.

## v0.2.1 - 2026-12-19

- Smart search upgrades, Unicode title normalization, YouTube Data API v3 support, GUI API keys panel, and Android SSL/`certifi` fix.

## v0.2.0 - 2026-12-19

- Android CI build fixes and initial release packaging.
