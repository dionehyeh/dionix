"""URL and search-source routing across yt-dlp and gallery-dl."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

AUDIO_FORMATS = ("mp3", "m4a", "flac", "opus", "wav", "aac", "bestaudio")
VIDEO_FORMATS = ("mp4", "mkv", "webm", "best")
IMAGE_FORMATS = ("original", "jpg", "png")

SOURCE_ALIASES = {
    "auto": "auto",
    "yt": "yt",
    "youtube": "yt",
    "ytm": "ytmusic",
    "ytmusic": "ytmusic",
    "music": "ytmusic",
    "sc": "sc",
    "soundcloud": "sc",
    "pin": "pinterest",
    "pinterest": "pinterest",
}

DEFAULT_SOURCES = {
    "audio": ["ytmusic", "yt", "sc"],
    "video": ["yt"],
    "image": ["pinterest"],
}

GALLERY_HOSTS = (
    "pinterest.",
    "pin.it",
    "deviantart.com",
    "pixiv.net",
    "flickr.com",
    "imgur.com",
    "danbooru.donmai.us",
    "tumblr.com",
)

MIXED_MEDIA_HOSTS = (
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "reddit.com",
    "redd.it",
    "twitter.com",
    "x.com",
    "threads.net",
)

PLATFORM_MATCHES = (
    ("music.youtube.com", "ytmusic"),
    ("youtube.com", "youtube"),
    ("youtu.be", "youtube"),
    ("instagram.com", "instagram"),
    ("pinterest.", "pinterest"),
    ("pin.it", "pinterest"),
    ("facebook.com", "facebook"),
    ("fb.watch", "facebook"),
    ("soundcloud.com", "soundcloud"),
    ("tiktok.com", "tiktok"),
    ("twitter.com", "x"),
    ("x.com", "x"),
    ("reddit.com", "reddit"),
    ("redd.it", "reddit"),
    ("vimeo.com", "vimeo"),
    ("twitch.tv", "twitch"),
)


@dataclass(frozen=True)
class Route:
    engine: str  # "yt-dlp" | "gallery-dl" | "yt-dlp-fallback-gallery-dl"
    platform: str
    url: str


def is_http_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    for needle, label in PLATFORM_MATCHES:
        if needle in host:
            return label
    return "generic"


def route_url(url: str, prefer_media: str | None = None) -> Route:
    clean = url.strip()
    if not is_http_url(clean):
        raise ValueError(f"Unsupported URL (expected http/https): {url}")

    host = (urlparse(clean).hostname or "").lower()
    platform = detect_platform(clean)

    if prefer_media == "image" or any(h in host for h in GALLERY_HOSTS):
        return Route("gallery-dl", platform, clean)
    if any(h in host for h in MIXED_MEDIA_HOSTS):
        return Route("yt-dlp-fallback-gallery-dl", platform, clean)
    return Route("yt-dlp", platform, clean)


def normalize_sources(raw: str | list[str] | None, media: str) -> list[str]:
    if not raw:
        return list(DEFAULT_SOURCES.get(media, ["yt"]))

    tokens = raw.split(",") if isinstance(raw, str) else raw
    cleaned = [str(t).strip().lower() for t in tokens if str(t).strip()]
    if not cleaned or "auto" in cleaned:
        return list(DEFAULT_SOURCES.get(media, ["yt"]))

    sources: list[str] = []
    unknown: list[str] = []
    for token in cleaned:
        canonical = SOURCE_ALIASES.get(token)
        if canonical is None:
            unknown.append(token)
        elif canonical not in sources:
            sources.append(canonical)
    if unknown:
        valid = ", ".join(sorted(SOURCE_ALIASES))
        raise ValueError(f"Unknown source(s): {', '.join(unknown)}. Valid: {valid}")
    return sources


def infer_media(fmt: str) -> str:
    key = fmt.strip().lower()
    if key in AUDIO_FORMATS:
        return "audio"
    if key in IMAGE_FORMATS:
        return "image"
    return "video"
