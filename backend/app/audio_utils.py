from __future__ import annotations

import asyncio
import base64
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

import httpx
import numpy as np
from scipy.io import wavfile
from scipy.signal import stft

from app.config import settings

logger = logging.getLogger(__name__)

# Public Piped & Invidious instances used as fallback if YouTube blocks datacenter IPs
PIPED_API_INSTANCES = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.private.coffee",
]

INVIDIOUS_API_INSTANCES = [
    "https://inv.nadeko.net",
    "https://invidious.nerdvpn.de",
    "https://yewtu.be",
]

YTDLP_CLIENT_ARGS = ["--extractor-args", "youtube:player_client=android_vr,ios,tv,web"]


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


def resolve_cookies_file() -> Optional[str]:
    """Return path to yt-dlp cookies file (supports YTDLP_COOKIES_FILE or base64 YTDLP_COOKIES_B64)."""
    if settings.ytdlp_cookies_file and Path(settings.ytdlp_cookies_file).exists():
        return settings.ytdlp_cookies_file
    b64 = os.environ.get("YTDLP_COOKIES_B64", "").strip()
    if b64:
        target = Path("/tmp/smart_intro_yt_cookies.txt")
        if not target.exists():
            try:
                target.write_bytes(base64.b64decode(b64))
            except Exception as exc:
                logger.warning("Failed to decode YTDLP_COOKIES_B64: %s", exc)
                return None
        return str(target)
    return None


def has_audio_tools() -> bool:
    return resolve_binary("yt-dlp") is not None and resolve_binary("ffmpeg") is not None


async def _fetch_audio_stream_via_public_api(video_id: str) -> Optional[str]:
    """Fallback: resolve direct audio stream URL via public Piped/Invidious APIs."""
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=True) as client:
        for base in PIPED_API_INSTANCES:
            try:
                resp = await client.get(f"{base}/streams/{video_id}")
                if resp.status_code == 200:
                    data = resp.json()
                    streams = data.get("audioStreams") or []
                    if streams:
                        best = max(streams, key=lambda s: int(s.get("bitrate") or 0))
                        if best.get("url"):
                            logger.info("Resolved audio stream for %s via Piped (%s)", video_id, base)
                            return str(best["url"])
            except Exception:
                continue

        for base in INVIDIOUS_API_INSTANCES:
            try:
                resp = await client.get(f"{base}/api/v1/videos/{video_id}")
                if resp.status_code == 200:
                    data = resp.json()
                    formats = data.get("adaptiveFormats") or []
                    audio_only = [f for f in formats if str(f.get("type", "")).startswith("audio/")]
                    if audio_only:
                        best = max(audio_only, key=lambda f: int(f.get("bitrate") or 0))
                        if best.get("url"):
                            logger.info("Resolved audio stream for %s via Invidious (%s)", video_id, base)
                            return str(best["url"])
            except Exception:
                continue
    return None


async def _slice_stream_with_ffmpeg(
    ffmpeg_bin: str,
    stream_url: str,
    max_seconds: int,
    sample_rate: int,
    wav_path: Path,
) -> Optional[Path]:
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-t",
        str(max_seconds),
        "-i",
        stream_url,
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "wav",
        str(wav_path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=subprocess_env(),
        )
        await asyncio.wait_for(proc.communicate(), timeout=14.0)
        if proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 1024:
            return wav_path
    except Exception as exc:
        logger.debug("ffmpeg stream slice failed: %s", exc)
    return None


async def download_audio_clip(
    video_id: str,
    max_seconds: int = 55,
    sample_rate: int = 8000,
    output_dir: Optional[Path] = None,
) -> Optional[Path]:
    """
    Download only the first `max_seconds` of a YouTube video's audio as mono WAV.
    1. Primary: yt-dlp (with android_vr/ios/tv/web client fallback + optional cookies).
    2. Fallback: public Piped/Invidious audio stream + ffmpeg slice (bypasses datacenter IP blocks).
    """
    ytdlp_bin = resolve_binary("yt-dlp")
    ffmpeg_bin = resolve_binary("ffmpeg")
    if not ffmpeg_bin:
        logger.warning("ffmpeg not found in PATH; skipping audio download")
        return None

    target_dir = output_dir or Path(tempfile.mkdtemp(prefix="smart_intro_"))
    target_dir.mkdir(parents=True, exist_ok=True)
    wav_path = target_dir / f"{video_id}_{max_seconds}s.wav"
    if wav_path.exists() and wav_path.stat().st_size > 1024:
        return wav_path

    url = f"https://www.youtube.com/watch?v={video_id}"
    out_template = str(target_dir / f"{video_id}_{max_seconds}s.%(ext)s")

    # Attempt 1: yt-dlp (use default cookie-capable clients when cookies are provided;
    # mobile/VR clients like android_vr/ios do not support cookies)
    if ytdlp_bin:
        cookies = resolve_cookies_file()
        ytdlp_cmd = [
            ytdlp_bin,
            "--no-playlist",
            "--no-warnings",
        ]
        if cookies:
            ytdlp_cmd.extend(["--cookies", cookies])
        else:
            ytdlp_cmd.extend(YTDLP_CLIENT_ARGS)

        ytdlp_cmd.extend([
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
        ])

        try:
            proc = await asyncio.create_subprocess_exec(
                *ytdlp_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=subprocess_env(),
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=22.0)
            if proc.returncode == 0 and wav_path.exists() and wav_path.stat().st_size > 1024:
                return wav_path
            logger.info(
                "yt-dlp audio download failed for %s (trying public API fallback): %s",
                video_id,
                stderr.decode(errors="ignore").strip().splitlines()[-1] if stderr else "unknown",
            )
        except Exception as exc:
            logger.info("yt-dlp audio download error for %s: %s", video_id, exc)

    # Attempt 2: Piped / Invidious audio stream + ffmpeg slice
    stream_url = await _fetch_audio_stream_via_public_api(video_id)
    if stream_url:
        return await _slice_stream_with_ffmpeg(ffmpeg_bin, stream_url, max_seconds, sample_rate, wav_path)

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

    f_min = 80.0
    f_max = sr / 2.0
    edges = np.geomspace(f_min, f_max, n_bands + 1)
    bands = np.zeros((n_bands, power.shape[1]), dtype=np.float32)
    for b in range(n_bands):
        mask = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if np.any(mask):
            bands[b] = power[mask].mean(axis=0)

    log_bands = np.log1p(bands * 1000.0)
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
