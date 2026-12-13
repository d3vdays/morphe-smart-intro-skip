from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Dict

from app.audio_utils import download_audio_clip
from app.cache import IntroCache
from app.config import settings
from app.detectors.ai_audio import (
    detect_via_acoustic_fallback,
    detect_via_gemini_audio,
    detect_via_gemini_youtube_url,
)
from app.detectors.atv_align import detect_via_atv_alignment
from app.detectors.jingle_matcher import JingleMatcher
from app.detectors.metadata import _fetch_oembed_metadata, fetch_video_metadata, run_metadata_detectors
from app.models import IntroDetection, VideoMetadata

logger = logging.getLogger(__name__)


class SmartIntroPipeline:
    """
    Cascading multi-signal intro/self-promo detection pipeline:
      0. SQLite Cache (<1ms)
      1. Fast Metadata (Chapters, Captions, YouTube Most-Replayed Heatmap)
      2. Audio Download (first 55s, 8kHz mono WAV)
      3. Indian Label Jingle Fingerprinting (sub-second, exact)
      4. OMV <-> Clean ATV Audio Track Cross-Correlation Alignment (millisecond exact)
      5. Gemini Multimodal Audio Analysis (spoken promos, movie dialogues, stings)
      6. Offline Acoustic Gap / Energy Transition Fallback (works with zero API keys)
    """

    def __init__(self) -> None:
        self.cache = IntroCache(settings.cache_db_path)
        self.jingle_matcher = JingleMatcher(settings.jingles_dir)
        self._inflight: Dict[str, asyncio.Task[IntroDetection]] = {}

    async def detect(self, video_id: str, force_refresh: bool = False) -> IntroDetection:
        if not force_refresh:
            cached = self.cache.get(video_id)
            if cached is not None:
                return cached

        # Deduplicate concurrent requests for the same video_id
        task = self._inflight.get(video_id)
        if task is None or task.done():
            task = asyncio.create_task(self._run_pipeline(video_id))
            self._inflight[video_id] = task
            task.add_done_callback(lambda _: self._inflight.pop(video_id, None))

        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=settings.analysis_timeout_sec)
        except asyncio.TimeoutError:
            # Let the task finish in background and populate cache for next play
            logger.info("Analysis for %s exceeded %.1fs timeout; continuing in background", video_id, settings.analysis_timeout_sec)
            return IntroDetection(
                video_id=video_id,
                has_intro=False,
                category="none",
                confidence=0.0,
                detector="timeout_pending",
                reason="Analysis running in background; will be cached for next play",
            )

    async def _run_pipeline(self, video_id: str) -> IntroDetection:
        fast_meta = await _fetch_oembed_metadata(video_id) or VideoMetadata(video_id=video_id)

        # Gate: only analyze YouTube Music videos (genre == "Music") to save Gemini quota
        # and avoid skipping talking intros on vlogs, news, tutorials, or podcasts.
        if settings.require_music_genre and fast_meta.genre and fast_meta.genre.lower() != "music":
            logger.info("Skipping %s: YouTube genre is '%s' (not Music)", video_id, fast_meta.genre)
            skipped = IntroDetection(
                video_id=video_id,
                has_intro=False,
                start_sec=0.0,
                end_sec=0.0,
                category="none",
                confidence=1.0,
                detector="skipped_non_music",
                reason=f"Skipped: YouTube genre is '{fast_meta.genre}' (Music only)",
            )
            self.cache.put(skipped)
            return skipped

        # Fast path: when Gemini API key is configured, use Gemini's native YouTube URL
        # video+audio understanding on the first 40s FIRST (fast ~3-5s, zero yt-dlp/cookie blocks!).
        if settings.enable_gemini_audio and settings.gemini_api_key:
            yt_ai_hit = await detect_via_gemini_youtube_url(fast_meta)
            if yt_ai_hit is not None:
                if yt_ai_hit.has_intro and yt_ai_hit.confidence >= settings.min_confidence:
                    self.cache.put(yt_ai_hit)
                    return yt_ai_hit
                if not yt_ai_hit.has_intro and yt_ai_hit.confidence >= 0.70:
                    self.cache.put(yt_ai_hit)
                    return yt_ai_hit

        meta = await fetch_video_metadata(video_id)
        if meta is None:
            meta = VideoMetadata(video_id=video_id)

        best_candidate: IntroDetection | None = None

        # Stage 1: Fast Metadata (Chapters / Heatmap / Captions)
        if settings.enable_metadata_detector:
            meta_hit = run_metadata_detectors(meta)
            if meta_hit is not None:
                best_candidate = meta_hit
                # Chapters are explicit author/community timestamps -> trust immediately!
                if meta_hit.detector == "chapters" and meta_hit.confidence >= 0.85:
                    self.cache.put(meta_hit)
                    return meta_hit

        # Stage 2: Download tiny audio clip (first ~55s, 8kHz mono)
        with tempfile.TemporaryDirectory(prefix=f"intro_{video_id}_") as tmpdir:
            wav_path = await download_audio_clip(
                video_id,
                max_seconds=settings.audio_clip_seconds,
                sample_rate=settings.audio_sample_rate,
                output_dir=Path(tmpdir),
            )

            if wav_path is not None:
                # Stage 3: Indian Label Jingle Fingerprinting (instant on local audio)
                if settings.enable_jingle_matcher:
                    jingle_hit = self.jingle_matcher.detect(meta, wav_path)
                    if jingle_hit is not None and jingle_hit.confidence >= 0.80:
                        self.cache.put(jingle_hit)
                        return jingle_hit
                    if jingle_hit and (best_candidate is None or jingle_hit.confidence > best_candidate.confidence):
                        best_candidate = jingle_hit

                # Stage 4: OMV <-> Clean ATV Audio Alignment (millisecond exact for songs)
                if settings.enable_atv_alignment and meta.title:
                    atv_hit = await detect_via_atv_alignment(meta, wav_path)
                    if atv_hit is not None:
                        if atv_hit.has_intro and atv_hit.confidence >= settings.min_confidence:
                            self.cache.put(atv_hit)
                            return atv_hit
                        # If ATV alignment strongly confirms NO intro (t ≈ 0), trust it!
                        if not atv_hit.has_intro and atv_hit.confidence >= 0.78:
                            self.cache.put(atv_hit)
                            return atv_hit

                # Stage 5: Gemini Multimodal Audio Analysis (spoken promos, movie dialogue, stings)
                if settings.enable_gemini_audio and settings.gemini_api_key:
                    ai_hit = await detect_via_gemini_audio(meta, wav_path)
                    if ai_hit is not None:
                        if ai_hit.has_intro and ai_hit.confidence >= settings.min_confidence:
                            self.cache.put(ai_hit)
                            return ai_hit
                        if not ai_hit.has_intro and ai_hit.confidence >= 0.75:
                            self.cache.put(ai_hit)
                            return ai_hit
                        if ai_hit.has_intro and (best_candidate is None or ai_hit.confidence > best_candidate.confidence):
                            best_candidate = ai_hit

                # Stage 6: Offline Acoustic Gap Fallback
                if settings.enable_acoustic_fallback:
                    acoustic_hit = detect_via_acoustic_fallback(meta, wav_path)
                    if acoustic_hit and (best_candidate is None or acoustic_hit.confidence > best_candidate.confidence):
                        best_candidate = acoustic_hit

        if best_candidate is not None and best_candidate.has_intro and best_candidate.confidence >= settings.min_confidence:
            self.cache.put(best_candidate)
            return best_candidate

        negative = IntroDetection(
            video_id=video_id,
            has_intro=False,
            start_sec=0.0,
            end_sec=0.0,
            category="none",
            confidence=0.5,
            detector="none",
            reason="No high-confidence non-music intro detected",
        )
        self.cache.put(negative)
        return negative
