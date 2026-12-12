from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
from scipy.io import wavfile
from scipy.signal import stft

from app.config import settings

logger = logging.getLogger(__name__)


def subprocess_env() -> dict[str, str]:
    """Ensure Homebrew and venv bin directories are on PATH (needed by yt-dlp for deno & ffmpeg)."""
    env = os.environ.copy()
    extra = ["/opt/homebrew/bin", "/usr/local/bin", str(Path(sys.executable).parent)]
    current = env.get("PATH", "")
    env["PATH"] = ":".join(extra + ([current] if current else []))
    return env


def resolve_binary(name: str) -> Optional[str]:
    """Find a CLI binary in Homebrew bin directories, current venv, or PATH."""
    for extra_dir in ("/opt/homebrew/bin", "/usr/local/bin"):
        candidate = Path(extra_dir) / name
        if candidate.exists():
            return str(candidate)
    venv_candidate = Path(sys.executable).parent / name
    if venv_candidate.exists():
        return str(venv_candidate)
    return shutil.which(name)


def has_audio_tools() -> bool:
    return resolve_binary("yt-dlp") is not None and resolve_binary("ffmpeg") is not None


async def download_audio_clip(
    video_id: str,
    max_seconds: int = 55,
    sample_rate: int = 8000,
    output_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Download only the first `max_seconds` of a YouTube video's audio as mono WAV.
    Uses yt-dlp + ffmpeg so we only transfer a tiny slice (~200-400 KB).
    """
    ytdlp_bin = resolve_binary("yt-dlp")
    ffmpeg_bin = resolve_binary("ffmpeg")
    if not ytdlp_bin or not ffmpeg_bin:
        logger.warning("yt-dlp or ffmpeg not found in PATH; skipping audio download")
        return None

    target_dir = output_dir or Path(tempfile.mkdtemp(prefix="smart_intro_"))
    target_dir.mkdir(parents=True, exist_ok=True)
    wav_path = target_dir / f"{video_id}_{max_seconds}s.wav"
    if wav_path.exists() and wav_path.stat().st_size > 1024:
        return wav_path

    url = f"https://www.youtube.com/watch?v={video_id}"
    out_template = str(target_dir / f"{video_id}_{max_seconds}s.%(ext)s")

    ytdlp_cmd = [
        ytdlp_bin,
        "--no-playlist",
        "--no-warnings",
        "-f",
        "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio",
        "--download-sections",
        f"*0:00-{max_seconds}",
        "-x",
        "--audio-format",
        "wav",
        "--postprocessor-args",
        f"ffmpeg:-ac 1 -ar {sample_rate}",
        "-o",
        out_template,
        url,
    ]
    if settings.ytdlp_cookies_file:
        ytdlp_cmd.extend(["--cookies", settings.ytdlp_cookies_file])

    try:
        proc = await asyncio.create_subprocess_exec(
            *ytdlp_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=subprocess_env(),
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=22.0)
        if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 1024:
            logger.debug("yt-dlp audio download failed for %s: %s", video_id, stderr.decode(errors="ignore")[:300])
            return None

        return wav_path
    except asyncio.TimeoutError:
        logger.debug("Audio download timed out for %s", video_id)
        return None
    except Exception as exc:
        logger.debug("Audio download error for %s: %s", video_id, exc)
        return None


def load_wav_mono(path: Path) -> Tuple[int, np.ndarray]:
    """Load mono WAV file as float32 in [-1.0, 1.0]."""
    sr, data = wavfile.read(str(path))
    if data.ndim > 1:
        data = data.mean(axis=1)
    if np.issubdtype(data.dtype, np.integer):
        max_val = float(np.iinfo(data.dtype).max)
        audio = data.astype(np.float32) / max_val
    else:
        audio = data.astype(np.float32)
    return sr, audio


def compute_log_spec_features(
    audio: np.ndarray,
    sr: int = 8000,
    nperseg: int = 512,
    hop_length: int = 256,
    n_bands: int = 24,
) -> Tuple[np.ndarray, float]:
    """
    Compute compact log-compressed spectral band features (shape: [n_bands, n_frames])
    and return (features, frame_duration_sec).
    Fast, pure NumPy/SciPy (no librosa/PyTorch dependency).
    """
    noverlap = nperseg - hop_length
    freqs, _, Zxx = stft(audio, fs=sr, nperseg=nperseg, noverlap=noverlap)
    power = np.abs(Zxx) ** 2 + 1e-10

    # Group FFT bins into `n_bands` log-spaced frequency bands (80 Hz .. sr/2)
    f_min = 80.0
    f_max = sr / 2.0
    edges = np.geomspace(f_min, f_max, n_bands + 1)
    bands = np.zeros((n_bands, power.shape[1]), dtype=np.float32)
    for b in range(n_bands):
        mask = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if np.any(mask):
            bands[b] = power[mask].mean(axis=0)

    log_bands = np.log1p(bands * 1000.0)
    # Per-frame zero-mean normalization for robustness against volume differences
    mean = log_bands.mean(axis=0, keepdims=True)
    std = log_bands.std(axis=0, keepdims=True) + 1e-6
    norm_bands = (log_bands - mean) / std
    frame_sec = hop_length / float(sr)
    return norm_bands, frame_sec


def normalized_2d_cross_correlation(
    haystack: np.ndarray,
    needle: np.ndarray,
) -> Tuple[int, float]:
    """
    Slide `needle` (shape [F, T_n]) across `haystack` (shape [F, T_h]) along time axis.
    Returns (best_frame_offset, best_cosine_similarity in [-1, 1]).
    """
    t_h = haystack.shape[1]
    t_n = needle.shape[1]
    if t_n == 0 or t_h < t_n:
        return 0, 0.0

    needle_flat = needle.reshape(-1)
    needle_norm = float(np.linalg.norm(needle_flat)) + 1e-8

    best_score = -1.0
    best_idx = 0
    for idx in range(0, t_h - t_n + 1):
        window = haystack[:, idx : idx + t_n].reshape(-1)
        denom = (float(np.linalg.norm(window)) + 1e-8) * needle_norm
        score = float(np.dot(window, needle_flat)) / denom
        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx, best_score
