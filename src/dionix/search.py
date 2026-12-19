"""Multi-source smart search with heuristic ranking, dedup, and optional LLM expansion."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from typing import Any

from .doctor import has_gallery_dl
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
    cleaned = _NOISE_TAGS.sub(" ", title)
    cleaned = re.sub(r"\b(?:official\s+(?:video|audio|music\s+video)|lyrics?)\b", " ", cleaned, flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", cleaned.lower())).strip()


def _tokens(query: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", query.lower())
    return [w for w in words if len(w) > 1 and w not in _STOP_WORDS] or words


def _allow_long(query_lower: str) -> bool:
    return any(h in query_lower for h in _LONG_HINTS)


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

    # Soft uploader cap on broad queries so one channel doesn't hog every slot.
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
        f"Generate {target} diverse search queries for downloading {count} {media} items.\n"
        f"Request: {query}\nReturn ONLY a JSON array of strings."
    )
    chosen = provider.strip().lower()
    if chosen == "auto":
        chosen = "gemini" if os.environ.get("GEMINI_API_KEY") else ("openai" if os.environ.get("OPENAI_API_KEY") else "ollama")

    try:
        if chosen == "gemini":
            key = os.environ.get("GEMINI_API_KEY")
            if not key:
                return [query], "GEMINI_API_KEY not set; using heuristic search."
            model = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(key)}"
            raw = _http_post_json(url, {"contents": [{"parts": [{"text": prompt}]}]}, {})
            queries = _parse_query_list(raw["candidates"][0]["content"]["parts"][0]["text"])
        elif chosen == "openai":
            key = os.environ.get("OPENAI_API_KEY")
            if not key:
                return [query], "OPENAI_API_KEY not set; using heuristic search."
            base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
            raw = _http_post_json(
                f"{base}/chat/completions",
                {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.7},
                {"Authorization": f"Bearer {key}"},
            )
            queries = _parse_query_list(raw["choices"][0]["message"]["content"])
        elif chosen == "ollama":
            base = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
            model = os.environ.get("OLLAMA_MODEL", "llama3.2")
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


def _search_ytdlp(source: str, query: str, limit: int) -> list[Candidate]:
    import yt_dlp

    if source == "sc":
        spec = f"scsearch{limit}:{query}"
    elif source == "ytmusic":
        spec = f"ytsearch{limit}:{query if 'audio' in query.lower() else f'{query} official audio'}"
    else:
        spec = f"ytsearch{limit}:{query}"

    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "skip_download": True, "socket_timeout": 20}) as ydl:
        info = ydl.extract_info(spec, download=False)

    items: list[Candidate] = []
    for e in (info or {}).get("entries") or []:
        if not e:
            continue
        vid_id = str(e.get("id") or "")
        url = e.get("url") or e.get("webpage_url") or ""
        if (not url or not url.startswith(("http://", "https://"))) and vid_id and source in ("yt", "ytmusic"):
            url = f"https://www.youtube.com/watch?v={vid_id}"
        if not url:
            continue
        items.append(Candidate(
            id=vid_id or url,
            title=str(e.get("title") or url),
            url=url,
            source=source,
            uploader=str(e.get("uploader") or e.get("channel") or ""),
            duration=float(e["duration"]) if e.get("duration") is not None else None,
            view_count=int(e["view_count"]) if e.get("view_count") is not None else None,
        ))
    return items


def _search_pinterest(query: str, limit: int) -> list[Candidate]:
    if not has_gallery_dl():
        raise RuntimeError("gallery-dl not installed. Run: pip install -U gallery-dl")
    exe = shutil.which("gallery-dl")
    url = f"https://www.pinterest.com/search/pins/?q={urllib.parse.quote_plus(query)}"
    cmd = ([exe] if exe else [sys.executable, "-m", "gallery_dl"]) + ["--range", f"1-{limit}", "--dump-json", url]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    if proc.returncode != 0 and not proc.stdout.strip():
        err = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(err[-1] if err else "Pinterest search failed.")
    try:
        rows = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    out: list[Candidate] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, list) or len(row) < 2:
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
    expanded = [clean]
    if llm_provider and llm_provider.lower() != "none":
        expanded, warn = expand_query_with_llm(clean, count, target_media, llm_provider)
        if warn:
            warnings.append(warn)

    per_task = max(8, min(40, math.ceil((count * 2.5) / max(1, len(source_list) * len(expanded))) + 4))
    tasks = [(src, subq) for src in source_list for subq in expanded]
    raw: list[Candidate] = []

    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        futs = {
            pool.submit(_search_pinterest if src == "pinterest" else _search_ytdlp, *( (subq, per_task) if src == "pinterest" else (src, subq, per_task) )): (src, subq)
            for src, subq in tasks
        }
        for fut in as_completed(futs):
            src, subq = futs[fut]
            try:
                for cand in fut.result():
                    raw.append(score_candidate(cand, clean, target_media, subquery=subq))
            except Exception as exc:
                warnings.append(f"{src} search failed for '{subq}': {exc}")

    ranked = filter_and_deduplicate(raw, count, target_media, clean)
    if len(ranked) < count:
        warnings.append(f"Found {len(ranked)} unique match(es) out of requested {count}.")
    return SearchResponse(clean, target_media, source_list, expanded, ranked, warnings)
