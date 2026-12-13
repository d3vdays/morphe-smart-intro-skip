from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

import httpx

from app.audio_utils import YTDLP_CLIENT_ARGS, resolve_binary, resolve_cookies_file, subprocess_env
from app.config import settings
from app.models import IntroDetection, VideoMetadata

logger = logging.getLogger(__name__)

# Major Indian music labels notorious for 5-35s intro stings, promos, and movie dialogue teasers
INDIAN_MUSIC_LABELS = {
    "t-series",
    "t-series telugu",
    "t-series tamil",
    "t-series apna punjab",
    "t-series bhakti sagar",
    "zee music company",
    "zee music south",
    "zee music marathi",
    "sony music india",
    "sony music south",
    "sony music marathi",
    "yrf",
    "yash raj films",
    "tips official",
    "tips films",
    "saregama music",
    "saregama tamil",
    "saregama telugu",
    "saregama punjabi",
    "speed records",
    "desi melodies",
    "white hill music",
    "aditya music",
    "lahari music",
    "junglee music",
    "dharma productions",
    "think music india",
    "times music",
    "panorama music",
    "geetha arts",
    "eros now music",
    "venus",
    "shemaroo filmi gaane",
    "ishtar music",
    "silly monks music",
    "muzic247",
    "manorama music songs",
    "anand audio",
    "svf music",
    "hombale films",
}

INTRO_CHAPTER_KEYWORDS = re.compile(
    r"\b(intro|promo|promotion|sponsor|logo|credits|teaser|dialogue|opening|disclaimer|subscribe|t-series|zee\s*music|sony\s*music)\b",
    re.IGNORECASE,
)

SONG_CHAPTER_KEYWORDS = re.compile(
    r"\b(song|music|track|verse|chorus|melody|start|gaana|audio|lyrics)\b",
    re.IGNORECASE,
)

PROMO_CAPTION_PATTERNS = re.compile(
    r"(subscribe|bell\s*icon|hit\s*the\s*like|like\s*and\s*share|t-series|zee\s*music|sony\s*music|"
    r"presenting|official\s*(music\s*)?video|in\s*cinemas|streaming\s*now|download\s*(the\s*)?app|"
    r"watch\s*full\s*movie|channel\s*ko\s*subscribe|press\s*the\s*bell|produced\s*by|directed\s*by|"
    r"releasing\s*on|book\s*your\s*tickets)",
    re.IGNORECASE,
)


def is_indian_music_label(channel: str) -> bool:
    norm = (channel or "").strip().lower()
    if norm in INDIAN_MUSIC_LABELS:
        return True
    return any(label in norm for label in ("t-series", "zee music", "sony music india", "saregama", "tips official", "aditya music", "lahari music"))


async def _fetch_oembed_metadata(video_id: str) -> Optional[VideoMetadata]:
    """
    Lightweight YouTube watch-page + oEmbed fetch (never bot-blocked on datacenter IPs).
    Reliably extracts YouTube's <meta itemprop="genre"> (e.g. 'Music'), title, and channel
    even when oEmbed returns 401 (embedding disabled).
    """
    title = ""
    channel = ""
    genre = ""

    try:
        async with httpx.AsyncClient(
            timeout=5.0,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SmartIntro/1.0)"},
        ) as client:
            resp = await client.get(f"https://www.youtube.com/watch?v={video_id}")
            if resp.status_code == 200:
                html = resp.text
                m_genre = re.search(r'<meta\s+itemprop="genre"\s+content="([^"]+)"', html)
                m_title = re.search(r'<meta\s+name="title"\s+content="([^"]+)"', html)
                m_chan = re.search(r'<link\s+itemprop="name"\s+content="([^"]+)"', html)
                if m_genre:
                    genre = m_genre.group(1).strip()
                if m_title:
                    title = m_title.group(1).strip()
                if m_chan:
                    channel = m_chan.group(1).strip()

            if not title:
                oresp = await client.get(
                    "https://www.youtube.com/oembed",
                    params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
                )
                if oresp.status_code == 200:
                    data = oresp.json()
                    title = str(data.get("title") or "")
                    channel = channel or str(data.get("author_name") or "")
    except Exception as exc:
        logger.debug("Fast metadata fetch failed for %s: %s", video_id, exc)

    if title or channel or genre:
        return VideoMetadata(
            video_id=video_id,
            title=title,
            channel=channel,
            genre=genre,
            is_indian_label=is_indian_music_label(channel),
        )
    return None


async def fetch_video_metadata(video_id: str) -> Optional[VideoMetadata]:
    """Fetch YouTube video metadata (chapters, heatmap, channel, title) via yt-dlp with oEmbed fallback."""
    ytdlp_bin = resolve_binary("yt-dlp")
    if ytdlp_bin is None:
        return await _fetch_oembed_metadata(video_id)

    url = f"https://www.youtube.com/watch?v={video_id}"
    cookies = resolve_cookies_file()
    cmd = [
        ytdlp_bin,
        "--no-playlist",
        "--no-warnings",
    ]
    if cookies:
        cmd.extend(["--cookies", cookies])
    else:
        cmd.extend(YTDLP_CLIENT_ARGS)
    cmd.extend([
        "--skip-download",
        "--dump-single-json",
        url,
    ])

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=subprocess_env(),
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=12.0)
        if proc.returncode == 0 and stdout.strip():
            info = json.loads(stdout.decode("utf-8", errors="ignore"))
            channel = info.get("channel") or info.get("uploader") or ""
            return VideoMetadata(
                video_id=video_id,
                title=info.get("title") or "",
                channel=channel,
                channel_id=info.get("channel_id") or "",
                duration_sec=float(info.get("duration") or 0.0),
                is_indian_label=is_indian_music_label(channel),
                chapters=info.get("chapters") or [],
                heatmap=info.get("heatmap") or [],
                categories=info.get("categories") or [],
                tags=info.get("tags") or [],
            )
        logger.info("yt-dlp metadata failed for %s, falling back to oEmbed", video_id)
    except Exception as exc:
        logger.debug("Metadata fetch error for %s: %s", video_id, exc)

    return await _fetch_oembed_metadata(video_id)


def detect_from_chapters(meta: VideoMetadata) -> Optional[IntroDetection]:
    """Detect non-music intro from explicit YouTube chapters."""
    if not meta.chapters or len(meta.chapters) < 2:
        return None

    first = meta.chapters[0]
    second = meta.chapters[1]
    start = float(first.get("start_time", 0.0))
    end = float(first.get("end_time", 0.0))
    title0 = str(first.get("title", ""))
    title1 = str(second.get("title", ""))

    if start > 2.0 or end < settings.min_intro_sec or end > settings.max_intro_sec:
        return None

    if INTRO_CHAPTER_KEYWORDS.search(title0):
        conf = 0.92 if SONG_CHAPTER_KEYWORDS.search(title1) else 0.85
        return IntroDetection(
            video_id=meta.video_id,
            has_intro=True,
            start_sec=0.0,
            end_sec=max(0.0, end - settings.intro_safety_margin_sec),
            category="music_offtopic",
            confidence=conf,
            detector="chapters",
            reason=f"Chapter 0 '{title0}' ends at {end:.1f}s (followed by '{title1}')",
        )
    return None


def detect_from_heatmap(meta: VideoMetadata) -> Optional[IntroDetection]:
    """
    Detect intro skip point from YouTube's Most Replayed heatmap.
    On Indian music videos with 10-35s label/dialogue intros, viewers scrub
    straight to where the song starts, creating a strong local peak right after
    a low-engagement intro valley.
    """
    if not meta.heatmap or len(meta.heatmap) < 15:
        return None

    # Only examine the first 60 seconds
    early = [pt for pt in meta.heatmap if float(pt.get("start_time", 0.0)) <= settings.max_intro_sec]
    if len(early) < 4:
        return None

    values = [float(pt.get("value", 0.0)) for pt in early]
    starts = [float(pt.get("start_time", 0.0)) for pt in early]

    # Check if t=0 starts low and there's a sharp jump between 5s and 50s
    peak_idx = max(range(1, len(values)), key=lambda i: values[i])
    peak_time = starts[peak_idx]
    peak_val = values[peak_idx]

    if peak_time < max(5.0, settings.min_intro_sec) or peak_time > 50.0:
        return None

    intro_avg = sum(values[:peak_idx]) / max(1, peak_idx)
    # Require a clear jump: peak significantly higher than intro valley
    if peak_val >= 0.45 and (peak_val - intro_avg) >= 0.25:
        base_conf = 0.62 + min(0.20, (peak_val - intro_avg) * 0.4)
        if meta.is_indian_label:
            base_conf = min(0.85, base_conf + 0.08)

        return IntroDetection(
            video_id=meta.video_id,
            has_intro=True,
            start_sec=0.0,
            end_sec=max(0.0, peak_time - settings.intro_safety_margin_sec),
            category="music_offtopic",
            confidence=round(base_conf, 3),
            detector="heatmap",
            reason=f"Most-replayed spike at {peak_time:.1f}s (val={peak_val:.2f} vs intro_avg={intro_avg:.2f})",
        )
    return None


def detect_from_captions(meta: VideoMetadata) -> Optional[IntroDetection]:
    """Scan preview caption cues (if provided) for spoken self-promo phrases."""
    if not meta.captions_preview:
        return None

    last_promo_end = 0.0
    matched_text = ""
    for cue in meta.captions_preview:
        start = float(cue.get("start", 0.0))
        end = float(cue.get("end", start + 2.0))
        text = str(cue.get("text", ""))
        if start > 40.0:
            break
        if PROMO_CAPTION_PATTERNS.search(text):
            last_promo_end = max(last_promo_end, end)
            matched_text = text[:60]

    if settings.min_intro_sec <= last_promo_end <= settings.max_intro_sec:
        return IntroDetection(
            video_id=meta.video_id,
            has_intro=True,
            start_sec=0.0,
            end_sec=max(0.0, last_promo_end - settings.intro_safety_margin_sec),
            category="selfpromo",
            confidence=0.80,
            detector="captions",
            reason=f"Promo caption detected ('{matched_text}') ending at {last_promo_end:.1f}s",
        )
    return None


def run_metadata_detectors(meta: VideoMetadata) -> Optional[IntroDetection]:
    """Run all fast metadata-based detectors and return the highest-confidence match."""
    candidates = [
        detect_from_chapters(meta),
        detect_from_captions(meta),
        detect_from_heatmap(meta),
    ]
    valid = [c for c in candidates if c is not None and c.has_intro]
    if not valid:
        return None
    return max(valid, key=lambda c: c.confidence)
