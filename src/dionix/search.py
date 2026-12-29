"""Multi-source smart search with Unicode scoring, heuristic expansion, YouTube API v3, and optional LLM."""

from __future__ import annotations

import json
import math
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Any

from .config import get_setting
from .doctor import detect_js_runtimes, ensure_ca_bundle, format_error, has_gallery_dl, has_ytdlp_ejs
from .downloader import gallery_dl_session, is_rate_limit_error
from .router import normalize_sources

_NOISE_TAGS = re.compile(
    r"[\(\[\{]\s*(?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?(?:\s*video)?|visualizer|hd|4k|mv)|"
    r"lyric(?:s)?(?:\s*video)?|hd|hq|4k|8k|remastered(?:\s*\d{4})?|explicit|clean|audio|video|"
    r"full\s*(?:song|hd|video)|music\s*video|m/v|mv|ft\.?[^\)\]\}]*|feat\.?[^\)\]\}]*)\s*[\)\]\}]",
    re.IGNORECASE,
)

_STOP_WORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "for", "to", "in", "on",
    "best", "top", "songs", "song", "music", "tracks", "track", "videos", "video",
})

_AUDIO_PENALTIES = (
    ("reaction", -12.0), ("review", -10.0), ("karaoke", -10.0), ("instrumental", -7.0),
    ("cover", -6.0), ("sped up", -8.0), ("slowed", -8.0), ("reverb", -6.0), ("8d", -8.0),
    ("tutorial", -12.0), ("teaser", -10.0), ("trailer", -10.0), ("behind the scenes", -12.0),
    ("full album", -9.0), ("nonstop", -8.0), ("jukebox", -8.0), ("compilation", -9.0),
    ("1 hour", -12.0), ("hour version", -12.0),
)

_LONG_HINTS = ("mix", "nonstop", "compilation", "podcast", "set", "hour", "loop", "lofi", "jukebox", "album", "playlist", "dj")


@dataclass
class Candidate:
    id: str
    title: str
    url: str
    source: str
    uploader: str = ""
    duration: float | None = None
    view_count: int | None = None
    thumbnail: str | None = None
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchResponse:
    query: str
    media: str
    sources: list[str]
    expanded_queries: list[str]
    candidates: list[Candidate]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "media": self.media,
            "sources": self.sources,
            "expanded_queries": self.expanded_queries,
            "warnings": self.warnings,
            "candidates": [c.to_dict() for c in self.candidates],
        }


def normalize_title(title: str) -> str:
    """Unicode-safe title normalization (preserves Malayalam, Syriac, Hindi, Arabic, CJK, etc.)."""
    cleaned = _NOISE_TAGS.sub(" ", title)
    cleaned = re.sub(r"\b(?:official\s+(?:video|audio|music\s+video)|lyrics?)\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned.lower(), flags=re.UNICODE).replace("_", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _tokens(query: str) -> list[str]:
    words = re.findall(r"[^\W_]+", query.lower(), flags=re.UNICODE)
    return [w for w in words if len(w) > 1 and w not in _STOP_WORDS] or words


def _allow_long(query_lower: str) -> bool:
    return any(h in query_lower for h in _LONG_HINTS)


def heuristic_expand(query: str, count: int, media: str) -> list[str]:
    """Generate simple fallback sub-queries when asking for larger batches without an LLM."""
    base = query.strip()
    if count < 10:
        return [base]
    low = base.lower()
    variants = [base]
    if media == "audio":
        extras = ("songs", "audio", "classic", "collection")
        for word in extras:
            if word not in low:
                variants.append(f"{base} {word}")
            if len(variants) >= 3:
                break
    elif media == "video":
        for word in ("official", "hd", "best"):
            if word not in low:
                variants.append(f"{base} {word}")
            if len(variants) >= 2:
                break
    return variants


def score_candidate(cand: Candidate, query: str, media: str, *, subquery: str | None = None) -> Candidate:
    q_low = query.lower()
    haystack = f"{normalize_title(cand.title)} {cand.uploader.lower()}"
    score = 0.0
    reasons: list[str] = []

    q_toks = _tokens(q_low)
    if q_toks:
        hits = sum(t in haystack for t in q_toks)
        score += hits * 4.0 + (4.0 if hits == len(q_toks) else 0.0)
        if hits == len(q_toks):
            reasons.append("exact-terms")
    if subquery and subquery != query:
        score += sum(t in haystack for t in _tokens(subquery)) * 2.5

    if cand.view_count and cand.view_count > 0:
        score += min(math.log10(cand.view_count + 1) * 1.4, 12.0)

    if media == "audio":
        if cand.source == "ytmusic":
            score += 2.5
        if any(tag in cand.uploader.lower() for tag in (" - topic", "vevo", "official")):
            score += 2.0
        if cand.duration is not None:
            if cand.duration < 45:
                score -= 25.0
            elif 120 <= cand.duration <= 360:
                score += 4.0
            elif 60 <= cand.duration <= 480:
                score += 1.5
            elif cand.duration > 900 and not _allow_long(q_low):
                score -= 25.0
        title_low = cand.title.lower()
        for term, penalty in _AUDIO_PENALTIES:
            if term in title_low and term not in q_low:
                score += penalty
    elif media == "video":
        if cand.duration is not None and cand.duration < 10 and "short" not in q_low and "clip" not in q_low:
            score -= 8.0
        elif cand.duration is not None and 60 <= cand.duration <= 1800:
            score += 2.0
    elif media == "image" and cand.source == "pinterest":
        score += 2.0

    cand.score = round(score, 2)
    cand.reasons = reasons
    return cand


def filter_and_deduplicate(candidates: list[Candidate], count: int, media: str, query: str) -> list[Candidate]:
    q_low = query.lower()
    allow_long = _allow_long(q_low)
    filtered = [
        c for c in candidates
        if not (
            media == "audio"
            and c.duration is not None
            and ((c.duration < 45 and "short" not in q_low) or (c.duration > 900 and not allow_long))
        )
    ]
    pool = sorted(filtered or candidates, key=lambda c: (c.score, c.view_count or 0), reverse=True)

    seen_urls: set[str] = set()
    seen_ids: set[tuple[str, str]] = set()
    seen_titles: set[str] = set()
    unique: list[Candidate] = []
    for c in pool:
        key = normalize_title(c.title)
        if c.url in seen_urls or (c.id and (c.source, c.id) in seen_ids) or (key and key in seen_titles):
            continue
        seen_urls.add(c.url)
        if c.id:
            seen_ids.add((c.source, c.id))
        if key:
            seen_titles.add(key)
        unique.append(c)

    if count <= 0 or len(unique) <= count or len(_tokens(query)) > 2:
        return unique[: max(0, count)]

    selected: list[Candidate] = []
    deferred: list[Candidate] = []
    counts: dict[str, int] = {}
    for c in unique:
        up = c.uploader.strip().lower()
        if up and counts.get(up, 0) >= 2:
            deferred.append(c)
            continue
        selected.append(c)
        if up:
            counts[up] = counts.get(up, 0) + 1
        if len(selected) >= count:
            return selected
    return selected + deferred[: count - len(selected)]


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 12) -> dict[str, Any]:
    ensure_ca_bundle()
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_query_list(text: str) -> list[str]:
    match = re.search(r"\[.*\]", text.strip(), flags=re.DOTALL)
    if match:
        data = json.loads(match.group(0))
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    return [ln.strip(" -*\t0123456789.\"") for ln in text.splitlines() if ln.strip(" -*\t0123456789.\"")]


def expand_query_with_llm(query: str, count: int, media: str, provider: str = "auto") -> tuple[list[str], str | None]:
    target = max(3, min(6, (count // 5) + 2))
    prompt = (
        f"Generate {target} diverse YouTube/SoundCloud search queries to find {count} distinct {media} items.\n"
        f"Request: {query}\nReturn ONLY a JSON array of strings."
    )
    chosen = provider.strip().lower()
    gemini_key = get_setting("gemini_api_key", "GEMINI_API_KEY")
    openai_key = get_setting("openai_api_key", "OPENAI_API_KEY")

    if chosen == "auto":
        chosen = "gemini" if gemini_key else ("openai" if openai_key else "ollama")

    try:
        if chosen == "gemini":
            if not gemini_key:
                return [query], "Gemini API key not set (add it in Doctor / API Keys); using heuristic search."
            model = get_setting("gemini_model", "GEMINI_MODEL") or "gemini-2.0-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(gemini_key)}"
            raw = _http_post_json(url, {"contents": [{"parts": [{"text": prompt}]}]}, {})
            queries = _parse_query_list(raw["candidates"][0]["content"]["parts"][0]["text"])
        elif chosen == "openai":
            if not openai_key:
                return [query], "OpenAI API key not set (add it in Doctor / API Keys); using heuristic search."
            base = (get_setting("openai_base_url", "OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
            model = get_setting("openai_model", "OPENAI_MODEL") or "gpt-4o-mini"
            raw = _http_post_json(
                f"{base}/chat/completions",
                {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.7},
                {"Authorization": f"Bearer {openai_key}"},
            )
            queries = _parse_query_list(raw["choices"][0]["message"]["content"])
        elif chosen == "ollama":
            base = (get_setting("ollama_url", "OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
            model = get_setting("ollama_model", "OLLAMA_MODEL") or "llama3.2"
            raw = _http_post_json(f"{base}/api/generate", {"model": model, "prompt": prompt, "stream": False}, {}, timeout=15)
            queries = _parse_query_list(raw.get("response", ""))
        else:
            return [query], f"Unknown LLM provider '{provider}'; using heuristic search."
    except (urllib.error.URLError, KeyError, IndexError, ValueError, TimeoutError, OSError) as exc:
        return [query], f"LLM expansion ({chosen}) failed ({exc}); using heuristic search."

    out = [query]
    for q in queries:
        if q.lower() != query.lower() and q not in out:
            out.append(q)
    return out[: target + 1], None


def _search_youtube_api(source: str, query: str, limit: int, api_key: str) -> list[Candidate]:
    """Search YouTube via official Data API v3 when user configures youtube_api_key."""
    ensure_ca_bundle()
    q_text = query if (source != "ytmusic" or "audio" in query.lower()) else f"{query} official audio"
    params = urllib.parse.urlencode({
        "part": "snippet",
        "type": "video",
        "q": q_text,
        "maxResults": str(max(1, min(50, limit))),
        "key": api_key,
    })
    url = f"https://www.googleapis.com/youtube/v3/search?{params}"
    with urllib.request.urlopen(url, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    items: list[Candidate] = []
    for entry in data.get("items") or []:
        vid_id = str((entry.get("id") or {}).get("videoId") or "")
        snippet = entry.get("snippet") or {}
        if not vid_id:
            continue
        thumbs = snippet.get("thumbnails") or {}
        thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url")
        items.append(Candidate(
            id=vid_id,
            title=str(snippet.get("title") or vid_id),
            url=f"https://www.youtube.com/watch?v={vid_id}",
            source=source,
            uploader=str(snippet.get("channelTitle") or ""),
            thumbnail=thumb,
        ))
    return items


def _search_ytdlp(source: str, query: str, limit: int) -> list[Candidate]:
    import yt_dlp

    ensure_ca_bundle()
    if source == "sc":
        spec = f"scsearch{limit}:{query}"
    elif source == "ytmusic":
        spec = f"ytsearch{limit}:{query if 'audio' in query.lower() else f'{query} official audio'}"
    else:
        spec = f"ytsearch{limit}:{query}"

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "socket_timeout": 25,
    }
    runtimes = detect_js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes
    if not has_ytdlp_ejs():
        opts["remote_components"] = ["ejs:github"]
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(spec, download=False)

    items: list[Candidate] = []
    for e in (info or {}).get("entries") or []:
        if not e:
            continue
        vid_id = str(e.get("id") or "")
        webpage = str(e.get("webpage_url") or "")
        raw_url = str(e.get("url") or "")
        url = webpage if webpage.startswith(("http://", "https://")) else raw_url
        if (not url or not url.startswith(("http://", "https://"))) and vid_id and source in ("yt", "ytmusic"):
            url = f"https://www.youtube.com/watch?v={vid_id}"
        if not url:
            continue
        thumbs = e.get("thumbnails") or []
        thumb = e.get("thumbnail") or (thumbs[-1].get("url") if thumbs and isinstance(thumbs[-1], dict) else None)
        if not thumb and vid_id and source in ("yt", "ytmusic"):
            thumb = f"https://i.ytimg.com/vi/{vid_id}/mqdefault.jpg"
        items.append(Candidate(
            id=vid_id or url,
            title=str(e.get("title") or url),
            url=url,
            source=source,
            uploader=str(e.get("uploader") or e.get("channel") or ""),
            duration=float(e["duration"]) if e.get("duration") is not None else None,
            view_count=int(e["view_count"]) if e.get("view_count") is not None else None,
            thumbnail=str(thumb) if thumb else None,
        ))
    return items


def _search_youtube_or_ytdlp(source: str, query: str, limit: int, yt_api_key: str) -> list[Candidate]:
    if source in ("yt", "ytmusic") and yt_api_key:
        try:
            return _search_youtube_api(source, query, limit, yt_api_key)
        except Exception:
            pass
    for attempt in range(2):
        try:
            return _search_ytdlp(source, query, limit)
        except Exception as exc:
            if attempt == 0 and is_rate_limit_error(format_error(exc)):
                time.sleep(1.5 + random.uniform(0.2, 0.8))
                continue
            raise
    return []


def _search_pinterest(query: str, limit: int) -> list[Candidate]:
    if not has_gallery_dl():
        raise RuntimeError("gallery-dl not installed. Run: pip install -U gallery-dl")
    ensure_ca_bundle()
    import gallery_dl.job as gjob

    url = f"https://www.pinterest.com/search/pins/?q={urllib.parse.quote_plus(query)}"
    with gallery_dl_session(limit=limit):
        job = gjob.DataJob(url, file=None, ensure_ascii=False)
        job.run()
    if job.exception is not None and not job.data:
        raise RuntimeError(format_error(job.exception))
    rows = job.data
    out: list[Candidate] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        meta = row[2] if len(row) >= 3 and isinstance(row[2], dict) else (row[1] if isinstance(row[1], dict) else {})
        img_url = row[1] if isinstance(row[1], str) and row[1].startswith("http") else meta.get("url") or meta.get("image")
        if not img_url:
            continue
        pin_id = str(meta.get("id") or img_url)
        pinner = meta.get("pinner") if isinstance(meta.get("pinner"), dict) else {}
        out.append(Candidate(
            id=pin_id,
            title=str(meta.get("title") or meta.get("description") or f"Pin {pin_id}")[:120],
            url=img_url,
            source="pinterest",
            uploader=str(pinner.get("username") or meta.get("username") or ""),
            thumbnail=img_url,
        ))
        if len(out) >= limit:
            break
    return out


def smart_search(
    query: str,
    *,
    count: int = 10,
    media: str = "audio",
    sources: str | list[str] | None = None,
    llm_provider: str | None = None,
) -> SearchResponse:
    clean = query.strip()
    if not clean:
        raise ValueError("Search query cannot be empty.")
    target_media = media.strip().lower()
    if target_media not in ("audio", "video", "image"):
        raise ValueError(f"Unsupported media type: {media}")

    source_list = normalize_sources(sources, target_media)
    warnings: list[str] = []
    provider = llm_provider if llm_provider is not None else get_setting("llm_provider")
    yt_api_key = get_setting("youtube_api_key", "YOUTUBE_API_KEY")

    if provider and provider.lower() != "none":
        expanded, warn = expand_query_with_llm(clean, count, target_media, provider)
        if warn:
            warnings.append(warn)
        if len(expanded) == 1:
            expanded = heuristic_expand(clean, count, target_media)
    else:
        expanded = heuristic_expand(clean, count, target_media)

    per_task = max(8, min(40, math.ceil((count * 2.5) / max(1, len(source_list) * len(expanded))) + 4))
    tasks = [(src, subq) for src in source_list for subq in expanded]
    raw: list[Candidate] = []

    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        futs = {
            pool.submit(
                _search_pinterest if src == "pinterest" else _search_youtube_or_ytdlp,
                *((subq, per_task) if src == "pinterest" else (src, subq, per_task, yt_api_key)),
            ): (src, subq)
            for src, subq in tasks
        }
        for fut in as_completed(futs):
            src, subq = futs[fut]
            try:
                for cand in fut.result():
                    raw.append(score_candidate(cand, clean, target_media, subquery=subq))
            except Exception as exc:
                warnings.append(f"{src} search failed for '{subq}': {format_error(exc)}")

    ranked = filter_and_deduplicate(raw, count, target_media, clean)
    if len(ranked) < count:
        warnings.append(f"Found {len(ranked)} unique match(es) out of requested {count}.")
    return SearchResponse(clean, target_media, source_list, expanded, ranked, warnings)
