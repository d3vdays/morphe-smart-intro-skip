#!/usr/bin/env python3
"""
Capture any Indian music label intro jingle (T-Series, Zee Music, YRF, Sony Music India, Tips, etc.)
from a YouTube URL and save it as an 8kHz mono WAV template in `backend/jingles/`.

Example:
  python3 scripts/add_jingle.py --name tseries_sting --url "https://www.youtube.com/watch?v=VIDEO_ID" --start 0 --end 7.5
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture a label intro jingle from YouTube into backend/jingles/")
    parser.add_argument("--name", required=True, help="Template name (e.g. tseries_sting, zee_music_logo)")
    parser.add_argument("--url", required=True, help="YouTube video URL or video ID")
    parser.add_argument("--start", type=float, default=0.0, help="Start time in seconds (default: 0.0)")
    parser.add_argument("--end", type=float, required=True, help="End time in seconds (e.g. 7.5)")
    args = parser.parse_args()

    if args.end <= args.start:
        print("Error: --end must be greater than --start", file=sys.stderr)
        return 1

    url = args.url if args.url.startswith("http") else f"https://www.youtube.com/watch?v={args.url}"
    jingles_dir = Path(__file__).resolve().parent.parent / "jingles"
    jingles_dir.mkdir(parents=True, exist_ok=True)
    out_wav = jingles_dir / f"{args.name}.wav"

    print(f"Resolving audio stream for {url} ...")
    stream_url = subprocess.check_output(
        ["yt-dlp", "--no-playlist", "--no-warnings", "-f", "bestaudio", "-g", url],
        text=True,
    ).strip().splitlines()[0]

    duration = args.end - args.start
    print(f"Extracting {duration:.2f}s jingle ({args.start:.2f}s -> {args.end:.2f}s) to {out_wav} ...")
    subprocess.check_call(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-ss",
            str(args.start),
            "-t",
            str(duration),
            "-i",
            stream_url,
            "-vn",
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "wav",
            str(out_wav),
        ]
    )
    print(f"Saved jingle template: {out_wav}")
    print("Tip: Call POST /api/v1/jingles/reload (or restart the server) to activate it immediately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
