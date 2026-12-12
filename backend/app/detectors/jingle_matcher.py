from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from app.audio_utils import (
    compute_log_spec_features,
    load_wav_mono,
    normalized_2d_cross_correlation,
)
from app.config import settings
from app.models import IntroDetection, VideoMetadata

logger = logging.getLogger(__name__)


@dataclass
class JingleTemplate:
    name: str
    features: np.ndarray
    frame_sec: float
    duration_sec: float


class JingleMatcher:
    """
    Matches known Indian music label intro jingles (T-Series, Zee Music, YRF,
    Sony Music India, Tips, etc.) against the first 35s of an audio clip.
    Drop any 8kHz mono WAV jingle into `backend/jingles/` (or use `scripts/add_jingle.py`).
    """

    def __init__(self, jingles_dir: Path) -> None:
        self.jingles_dir = jingles_dir
        self.templates: list[JingleTemplate] = []
        self.reload()

    def reload(self) -> int:
        self.templates.clear()
        self.jingles_dir.mkdir(parents=True, exist_ok=True)
        for wav_path in sorted(self.jingles_dir.glob("*.wav")):
            try:
                sr, audio = load_wav_mono(wav_path)
                if len(audio) < sr:  # Ignore clips shorter than 1s
                    continue
                feats, frame_sec = compute_log_spec_features(audio, sr=sr)
                dur = len(audio) / float(sr)
                self.templates.append(
                    JingleTemplate(
                        name=wav_path.stem,
                        features=feats,
                        frame_sec=frame_sec,
                        duration_sec=dur,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to load jingle template %s: %s", wav_path.name, exc)
        logger.info("Loaded %d jingle template(s) from %s", len(self.templates), self.jingles_dir)
        return len(self.templates)

    def detect(self, meta: VideoMetadata, omv_wav_path: Path) -> Optional[IntroDetection]:
        if not self.templates:
            return None

        try:
            sr, audio = load_wav_mono(omv_wav_path)
            # Only search the first 35 seconds for label stings
            max_samples = min(len(audio), int(35.0 * sr))
            omv_feat, frame_sec = compute_log_spec_features(audio[:max_samples], sr=sr)
        except Exception as exc:
            logger.debug("Jingle matcher failed loading %s: %s", omv_wav_path, exc)
            return None

        best_match: Optional[tuple[JingleTemplate, float, float]] = None  # (template, end_sec, score)

        for tmpl in self.templates:
            best_frame, score = normalized_2d_cross_correlation(omv_feat, tmpl.features)
            match_start_sec = best_frame * frame_sec
            match_end_sec = match_start_sec + tmpl.duration_sec

            if score >= 0.62 and match_start_sec <= 20.0:
                if best_match is None or score > best_match[2]:
                    best_match = (tmpl, match_end_sec, score)

        if best_match is None:
            return None

        tmpl, end_sec, score = best_match
        if end_sec < settings.min_intro_sec:
            return None

        conf = min(0.97, 0.65 + (score - 0.62) * 0.9)
        return IntroDetection(
            video_id=meta.video_id,
            has_intro=True,
            start_sec=0.0,
            end_sec=max(0.0, end_sec - settings.intro_safety_margin_sec),
            category="selfpromo",
            confidence=round(conf, 3),
            detector=f"jingle:{tmpl.name}",
            reason=f"Matched label jingle '{tmpl.name}' (sim={score:.2f}, ends at {end_sec:.2f}s)",
        )
