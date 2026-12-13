from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import numpy as np

from app.audio_utils import load_wav_mono
from app.config import settings
from app.models import IntroDetection, VideoMetadata

logger = logging.getLogger(__name__)

GEMINI_PROMPT = """You are an expert audio/video analyst for YouTube Music and Indian/Bollywood/regional music videos.
Watch and listen carefully to the first 60 seconds of this YouTube song/music video.

Determine if there is a NON-MUSIC INTRO or SELF-PROMOTION before the actual song begins, such as:
- Record label logo stings or channel intros (T-Series, Zee Music, Sony Music India, YRF, Tips, Saregama, Speed Records, Shemaroo, Asha Bhosle Hit Songs, etc.)
- Spoken self-promotions ("Subscribe to our channel", "Hit the bell icon", "Watch the full movie on...", "Presenting...")
- Movie trailer dialogues, cinematic sound effects, title cards, or disclaimers before the song's music starts.

IMPORTANT:
- First verify this video is actually a song / music video. If it is NOT a song or music video (e.g. a vlog, podcast, news clip, review, tutorial, or movie scene without a song), set has_intro to false.
- Do NOT mark actual musical intros (guitar, piano, synth buildup, alaap, beats, orchestral opening of the song itself) as non-music intro!
- If the song music starts immediately (within 0-3 seconds) with no promo/logo/dialogue, set has_intro to false.
- Be precise to 0.5 seconds for intro_end_sec (the exact timestamp when the actual song music begins).

Return ONLY valid JSON with this exact schema:
{
  "has_intro": boolean,
  "intro_end_sec": number,
  "category": "music_offtopic" | "selfpromo" | "intro" | "none",
  "confidence": number,
  "reason": string
}
"""


def _parse_gemini_intro_json(meta: VideoMetadata, raw: str, detector_name: str) -> Optional[IntroDetection]:
    parsed = json.loads(raw)
    has_intro = bool(parsed.get("has_intro", False))
    end_sec = float(parsed.get("intro_end_sec", 0.0))
    conf = float(parsed.get("confidence", 0.0))
    category = str(parsed.get("category", "none"))
    if category not in ("music_offtopic", "selfpromo", "intro", "none"):
        category = "music_offtopic" if has_intro else "none"
    reason = str(parsed.get("reason", "Gemini analysis"))

    if has_intro and settings.min_intro_sec <= end_sec <= settings.max_intro_sec:
        return IntroDetection(
            video_id=meta.video_id,
            has_intro=True,
            start_sec=0.0,
            end_sec=max(0.0, end_sec - settings.intro_safety_margin_sec),
            category=category,  # type: ignore[arg-type]
            confidence=round(min(1.0, max(0.0, conf)), 3),
            detector=detector_name,
            reason=reason[:200],
        )

    return IntroDetection(
        video_id=meta.video_id,
        has_intro=False,
        start_sec=0.0,
        end_sec=0.0,
        category="none",
        confidence=round(min(1.0, max(0.0, conf)), 3),
        detector=detector_name,
        reason=reason[:200],
    )


async def detect_via_gemini_youtube_url(meta: VideoMetadata) -> Optional[IntroDetection]:
    """
    Use Gemini 2.5 Flash's native YouTube URL understanding on the first 60s of the video.
    Requires ZERO yt-dlp downloads, ZERO ffmpeg, and ZERO cookies (immune to cloud IP blocks!).
    """
    if not settings.gemini_api_key:
        return None

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.gemini_api_key)
        youtube_url = f"https://www.youtube.com/watch?v={meta.video_id}"
        context = (
            f"Video Title: {meta.title}\n"
            f"Channel: {meta.channel}\n"
            f"Indian Music Label: {meta.is_indian_label}\n"
        )

        response = await client.aio.models.generate_content(
            model=settings.gemini_model,
            contents=[
                types.Part(
                    file_data=types.FileData(file_uri=youtube_url),
                    video_metadata=types.VideoMetadata(start_offset="0s", end_offset="40s"),
                ),
                context + "\n" + GEMINI_PROMPT,
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )

        raw = (response.text or "").strip()
        if not raw:
            return None
        det = _parse_gemini_intro_json(meta, raw, "gemini_youtube")
        if det:
            logger.info(
                "Gemini YouTube analysis for %s: has_intro=%s end=%.2fs conf=%.2f (%s)",
                meta.video_id,
                det.has_intro,
                det.end_sec,
                det.confidence,
                det.reason,
            )
        return det
    except Exception as exc:
        logger.warning("Gemini YouTube URL analysis failed for %s: %s", meta.video_id, exc)
        return None


async def detect_via_gemini_audio(
    meta: VideoMetadata,
    wav_path: Path,
) -> Optional[IntroDetection]:
    """Use Gemini multimodal audio understanding to pinpoint the exact end of spoken/jingle intros."""
    if not settings.gemini_api_key:
        return None

    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=settings.gemini_api_key)
        audio_bytes = wav_path.read_bytes()

        context = (
            f"Video Title: {meta.title}\n"
            f"Channel: {meta.channel}\n"
            f"Indian Music Label: {meta.is_indian_label}\n"
        )

        response = await client.aio.models.generate_content(
            model=settings.gemini_model,
            contents=[
                types.Part.from_bytes(data=audio_bytes, mime_type="audio/wav"),
                context + "\n" + GEMINI_PROMPT,
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )

        raw = (response.text or "").strip()
        if not raw:
            return None

        return _parse_gemini_intro_json(meta, raw, "gemini_audio")
    except Exception as exc:
        logger.warning("Gemini audio analysis failed for %s: %s", meta.video_id, exc)
        return None


def detect_via_acoustic_fallback(
    meta: VideoMetadata,
    wav_path: Path,
) -> Optional[IntroDetection]:
    """
    100% offline DSP fallback (no API key needed):
    Detects the classic Indian music label pattern:
      [0..t1: Logo sting / spoken promo] -> [t1..t2: Brief silence gap >= 0.4s] -> [t2..: Sustained music]
    """
    try:
        sr, audio = load_wav_mono(wav_path)
        frame_len = int(0.1 * sr)  # 100ms frames
        n_frames = len(audio) // frame_len
        if n_frames < 120:  # Need at least 12s
            return None

        frames = audio[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
        global_med = float(np.median(rms)) + 1e-6

        # Normalize RMS relative to the sustained music loudness (70th percentile after 20s)
        music_ref = float(np.percentile(rms[min(200, n_frames // 2) :], 70)) + 1e-6
        norm_rms = rms / music_ref

        # Look for a clear silence valley (norm_rms < 0.12 for >= 4 consecutive 100ms frames = 0.4s)
        # occurring between 4.0s (frame 40) and 35.0s (frame 350), preceded by non-silent intro audio
        # and followed by sustained musical energy (mean norm_rms >= 0.45 for next 4 seconds).
        silence_thresh = 0.12
        min_gap_frames = 4
        search_start = 40
        search_end = min(350, n_frames - 45)

        best_transition_sec: Optional[float] = None
        best_gap_len = 0

        i = search_start
        while i < search_end:
            if norm_rms[i] < silence_thresh:
                j = i
                while j < search_end and norm_rms[j] < silence_thresh:
                    j += 1
                gap_len = j - i
                if gap_len >= min_gap_frames:
                    # Verify there was actual audio (logo sting/speech) BEFORE the gap
                    pre_energy = float(np.percentile(norm_rms[5:i], 80)) if i > 10 else 0.0
                    # Verify sustained music AFTER the gap (next 4 seconds)
                    post_energy = float(np.mean(norm_rms[j : j + 40]))
                    if pre_energy >= 0.20 and post_energy >= 0.45:
                        if gap_len >= best_gap_len:
                            best_gap_len = gap_len
                            best_transition_sec = j * 0.1
                i = j
            else:
                i += 1

        if best_transition_sec is not None and settings.min_intro_sec <= best_transition_sec <= settings.max_intro_sec:
            conf = 0.62 if meta.is_indian_label else 0.55
            if best_gap_len >= 8:  # >= 0.8s clean pause between logo sting and song
                conf += 0.10
            return IntroDetection(
                video_id=meta.video_id,
                has_intro=True,
                start_sec=0.0,
                end_sec=max(0.0, best_transition_sec - settings.intro_safety_margin_sec),
                category="music_offtopic",
                confidence=round(min(0.82, conf), 3),
                detector="acoustic_gap",
                reason=f"Detected {best_gap_len * 0.1:.1f}s silence gap after intro sting; song starts at {best_transition_sec:.1f}s (med_rms={global_med:.4f})",
            )
    except Exception as exc:
        logger.debug("Acoustic fallback failed for %s: %s", meta.video_id, exc)

    return None
