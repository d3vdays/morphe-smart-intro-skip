from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from app.audio_utils import (
    compute_log_spec_features,
    download_audio_clip,
    load_wav_mono,
    normalized_2d_cross_correlation,
    resolve_binary,
    subprocess_env,
)
from app.config import settings
from app.models import IntroDetection, VideoMetadata

logger = logging.getLogger(__name__)

# Patterns commonly stuffed into Indian music video titles that hurt clean Topic/ATV search
TITLE_NOISE_RE = re.compile(
    r"(\b(official\s*(music\s*)?video|full\s*(video\s*)?song|lyrical\s*video|lyric\s*video|"
    r"audio\s*song|hd\s*video|4k\s*video|video\s*song|new\s*song\s*\d{4}|latest\s*song|"
    r"t-series|zee\s*music\s*company|sony\s*music\s*india|tips\s*official|yrf)\b|"
    r"[\(\[\{][^\)\]\}]*(official|video|song|4k|hd|lyric|feat\.?|ft\.?|full)[^\)\]\}]*[\)\]\}])",
    re.IGNORECASE,
)


def build_clean_song_query(meta: VideoMetadata) -> str:
    """Strip Bollywood/Indian music video title noise to find the clean Art Track (ATV)."""
    title = meta.title or ""
    # Often Indian MV titles use pipes: "Song Name | Movie | Actor | Singer | Label"
    # Keep first 1-2 segments (usually Song Name + Movie/Artist)
    parts = [p.strip() for p in re.split(r"[|•]", title) if p.strip()]
    base = " ".join(parts[:2]) if parts else title
    cleaned = TITLE_NOISE_RE.sub(" ", base)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—:")
    return cleaned


async def find_clean_atv_video_id(meta: VideoMetadata) -> Optional[str]:
    """
    Search YouTube for the clean 'Provided to YouTube by' Art Track (Topic channel)
    matching this Official Music Video.
    """
    ytdlp_bin = resolve_binary("yt-dlp")
    if ytdlp_bin is None:
        return None

    query = build_clean_song_query(meta)
    if len(query) < 3:
        return None

    search_expr = f"ytsearch5:{query} topic"
    cmd = [
        ytdlp_bin,
        "--no-warnings",
        "--flat-playlist",
        "--dump-single-json",
        search_expr,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=subprocess_env(),
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
        if proc.returncode != 0 or not stdout.strip():
            return None

        data = json.loads(stdout.decode("utf-8", errors="ignore"))
        entries = data.get("entries") or []
        for entry in entries:
            cand_id = entry.get("id")
            if not cand_id or cand_id == meta.video_id:
                continue
            cand_channel = (entry.get("channel") or entry.get("uploader") or "").lower()
            cand_title = (entry.get("title") or "").lower()
            # Prefer auto-generated Topic channels ("- Topic") or "Release - Topic"
            if " - topic" in cand_channel or "auto-generated" in cand_title:
                return cand_id
        return None
    except Exception as exc:
        logger.debug("ATV search failed for %s: %s", meta.video_id, exc)
        return None


async def detect_via_atv_alignment(
    meta: VideoMetadata,
    omv_wav_path: Path,
) -> Optional[IntroDetection]:
    """
    Cross-correlate the first 12 seconds of the clean Audio Track (ATV)
    against the first 55 seconds of the Music Video (OMV).
    If the ATV's start appears at offset Δt inside the OMV, then [0, Δt] is the exact intro!
    """
    atv_id = await find_clean_atv_video_id(meta)
    if not atv_id:
        return None

    with tempfile.TemporaryDirectory(prefix="atv_align_") as tmpdir:
        atv_wav = await download_audio_clip(
            atv_id,
            max_seconds=16,
            sample_rate=settings.audio_sample_rate,
            output_dir=Path(tmpdir),
        )
        if not atv_wav:
            return None

        try:
            sr_omv, omv_audio = load_wav_mono(omv_wav_path)
            sr_atv, atv_audio = load_wav_mono(atv_wav)
            if sr_omv != sr_atv:
                return None

            # Use a 10-second needle starting 1.0s into the ATV (skips any tiny leading silence)
            atv_lead_sec = 1.0
            atv_needle_sec = 10.0
            start_sample = int(atv_lead_sec * sr_atv)
            end_sample = int((atv_lead_sec + atv_needle_sec) * sr_atv)
            if len(atv_audio) < end_sample or len(omv_audio) < int(15.0 * sr_omv):
                return None

            omv_feat, frame_sec = compute_log_spec_features(omv_audio, sr=sr_omv)
            atv_feat, _ = compute_log_spec_features(atv_audio[start_sample:end_sample], sr=sr_atv)

            best_frame, similarity = normalized_2d_cross_correlation(omv_feat, atv_feat)
            matched_time_sec = best_frame * frame_sec
            # Subtract the 1.0s lead-in we skipped from the ATV
            song_start_sec = max(0.0, matched_time_sec - atv_lead_sec)

            logger.info(
                "ATV alignment for %s vs %s: song_start=%.2fs, similarity=%.3f",
                meta.video_id,
                atv_id,
                song_start_sec,
                similarity,
            )

            if similarity >= 0.38 and settings.min_intro_sec <= song_start_sec <= settings.max_intro_sec:
                conf = min(0.98, 0.68 + (similarity - 0.38) * 1.1)
                return IntroDetection(
                    video_id=meta.video_id,
                    has_intro=True,
                    start_sec=0.0,
                    end_sec=max(0.0, song_start_sec - settings.intro_safety_margin_sec),
                    category="music_offtopic",
                    confidence=round(conf, 3),
                    detector="atv_align",
                    reason=f"Aligned with clean Art Track {atv_id} (sim={similarity:.2f}, offset={song_start_sec:.2f}s)",
                )

            # High similarity right at t ≈ 0 means this track ALREADY starts cleanly!
            if similarity >= 0.42 and song_start_sec < settings.min_intro_sec:
                return IntroDetection(
                    video_id=meta.video_id,
                    has_intro=False,
                    start_sec=0.0,
                    end_sec=0.0,
                    category="none",
                    confidence=round(min(0.95, similarity + 0.2), 3),
                    detector="atv_align",
                    reason=f"Aligned with clean Art Track {atv_id} at t={song_start_sec:.2f}s (no intro)",
                )
        except Exception as exc:
            logger.debug("ATV alignment computation failed for %s: %s", meta.video_id, exc)

    return None
