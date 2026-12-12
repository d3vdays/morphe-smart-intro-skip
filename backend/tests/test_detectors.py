from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy.io import wavfile

from app.cache import IntroCache
from app.detectors.ai_audio import detect_via_acoustic_fallback
from app.detectors.atv_align import build_clean_song_query
from app.detectors.jingle_matcher import JingleMatcher
from app.detectors.metadata import (
    detect_from_captions,
    detect_from_chapters,
    detect_from_heatmap,
    is_indian_music_label,
)
from app.models import IntroDetection, VideoMetadata


def test_indian_music_label_recognition():
    assert is_indian_music_label("T-Series")
    assert is_indian_music_label("Zee Music Company")
    assert is_indian_music_label("Sony Music India")
    assert is_indian_music_label("YRF")
    assert not is_indian_music_label("Random Indie Channel")


def test_clean_song_query_strips_bollywood_noise():
    meta = VideoMetadata(
        video_id="abc12345678",
        title="Kesariya (Official Video) | Brahmastra | Ranbir Kapoor | Alia Bhatt | Arijit Singh | T-Series",
        channel="T-Series",
    )
    assert build_clean_song_query(meta) == "Kesariya Brahmastra"


def test_chapter_intro_detection():
    meta = VideoMetadata(
        video_id="vid_chap_01",
        title="Test Song",
        channel="T-Series",
        is_indian_label=True,
        chapters=[
            {"start_time": 0.0, "end_time": 14.0, "title": "T-Series Intro & Dialogue"},
            {"start_time": 14.0, "end_time": 210.0, "title": "Song Starts"},
        ],
    )
    det = detect_from_chapters(meta)
    assert det is not None
    assert det.has_intro is True
    assert 13.5 <= det.end_sec <= 14.5
    assert det.confidence >= 0.90


def test_heatmap_intro_detection():
    # Low engagement 0..15s, sharp spike at 16s where viewers scrub to the song
    heatmap = []
    for t in range(0, 60, 2):
        val = 0.12 if t < 16 else (0.85 if t == 16 else 0.55)
        heatmap.append({"start_time": float(t), "end_time": float(t + 2), "value": val})
    meta = VideoMetadata(
        video_id="vid_heat_01",
        channel="Zee Music Company",
        is_indian_label=True,
        heatmap=heatmap,
    )
    det = detect_from_heatmap(meta)
    assert det is not None
    assert det.has_intro is True
    assert 15.5 <= det.end_sec <= 16.5
    assert det.confidence >= 0.70


def test_caption_promo_detection():
    meta = VideoMetadata(
        video_id="vid_cap_01",
        captions_preview=[
            {"start": 1.0, "end": 5.0, "text": "Welcome to T-Series official channel"},
            {"start": 5.2, "end": 10.5, "text": "Subscribe and press the bell icon for latest songs"},
            {"start": 12.0, "end": 18.0, "text": "Tum hi ho ab tum hi ho"},
        ],
    )
    det = detect_from_captions(meta)
    assert det is not None
    assert det.has_intro is True
    assert 10.0 <= det.end_sec <= 11.0
    assert det.category == "selfpromo"


def test_jingle_matcher_synthetic_waveform(tmp_path: Path):
    sr = 8000
    rng = np.random.default_rng(42)

    # Create a distinctive 5-second chirp + chord "label jingle"
    t_j = np.linspace(0, 5.0, int(5.0 * sr), endpoint=False)
    jingle = (
        0.4 * np.sin(2 * np.pi * (300 + 180 * t_j) * t_j)
        + 0.3 * np.sin(2 * np.pi * 660 * t_j) * (0.5 + 0.5 * np.sin(2 * np.pi * 2 * t_j))
    ).astype(np.float32)

    jingles_dir = tmp_path / "jingles"
    jingles_dir.mkdir()
    wavfile.write(jingles_dir / "tseries_test.wav", sr, (jingle * 32767).astype(np.int16))

    # Build a 25s song: 2s silence/noise -> 5s jingle (ends at 7s) -> 18s song
    t_s = np.linspace(0, 18.0, int(18.0 * sr), endpoint=False)
    song = (0.3 * np.sin(2 * np.pi * 220 * t_s) + 0.1 * rng.standard_normal(len(t_s))).astype(np.float32)
    full = np.concatenate([np.zeros(2 * sr, dtype=np.float32), jingle, song])
    omv_wav = tmp_path / "omv.wav"
    wavfile.write(omv_wav, sr, (np.clip(full, -1, 1) * 32767).astype(np.int16))

    matcher = JingleMatcher(jingles_dir)
    meta = VideoMetadata(video_id="vid_jingle_01", channel="T-Series", is_indian_label=True)
    det = matcher.detect(meta, omv_wav)

    assert det is not None
    assert det.has_intro is True
    assert det.detector == "jingle:tseries_test"
    assert 6.3 <= det.end_sec <= 7.5


def test_acoustic_gap_fallback(tmp_path: Path):
    sr = 8000
    # 0..8s: logo sting -> 8..9.2s: silence gap -> 9.2..30s: sustained music
    t1 = np.linspace(0, 8.0, int(8.0 * sr), endpoint=False)
    sting = (0.35 * np.sin(2 * np.pi * 440 * t1)).astype(np.float32)
    gap = np.zeros(int(1.2 * sr), dtype=np.float32)
    t2 = np.linspace(0, 21.0, int(21.0 * sr), endpoint=False)
    music = (0.5 * np.sin(2 * np.pi * 260 * t2) + 0.2 * np.sin(2 * np.pi * 520 * t2)).astype(np.float32)
    full = np.concatenate([sting, gap, music])

    wav_path = tmp_path / "acoustic.wav"
    wavfile.write(wav_path, sr, (np.clip(full, -1, 1) * 32767).astype(np.int16))

    meta = VideoMetadata(video_id="vid_gap_01", channel="T-Series", is_indian_label=True)
    det = detect_via_acoustic_fallback(meta, wav_path)
    assert det is not None
    assert det.has_intro is True
    assert 8.5 <= det.end_sec <= 9.8


def test_sqlite_cache_roundtrip(tmp_path: Path):
    cache = IntroCache(tmp_path / "cache.db")
    assert cache.get("missing_id") is None

    det = IntroDetection(
        video_id="vid_cache_01",
        has_intro=True,
        start_sec=0.0,
        end_sec=12.4,
        category="music_offtopic",
        confidence=0.91,
        detector="atv_align",
        reason="Matched ATV",
    )
    cache.put(det)
    loaded = cache.get("vid_cache_01")
    assert loaded is not None
    assert loaded.cached is True
    assert loaded.end_sec == 12.4
    assert cache.stats()["intros_detected"] == 1
