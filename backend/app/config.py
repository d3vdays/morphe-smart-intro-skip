from __future__ import annotations

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 8787
    log_level: str = "INFO"

    # Upstream official SponsorBlock API
    sponsorblock_upstream_url: str = "https://sponsor.ajay.app"
    sponsorblock_timeout_sec: float = 4.0

    # Detection behavior
    min_confidence: float = 0.65
    min_intro_sec: float = 3.0
    max_intro_sec: float = 65.0
    # End-time offset subtracted from detected intro end.
    # Negative values add a small pad (e.g. -0.30 adds 0.30s) so trailing promo audio is fully skipped.
    intro_safety_margin_sec: float = -0.30
    default_segment_category: str = "music_offtopic"  # music_offtopic | selfpromo | intro
    analysis_timeout_sec: float = 8.0

    # Feature toggles
    require_music_genre: bool = True  # Only analyze videos with YouTube genre == "Music"
    enable_metadata_detector: bool = True
    enable_atv_alignment: bool = True
    enable_jingle_matcher: bool = True
    enable_gemini_audio: bool = True
    enable_acoustic_fallback: bool = True

    # Gemini AI (optional — dramatically improves spoken promo & dialogue detection)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Optional persistent L2 cache (Upstash Redis REST — survives Render restarts forever)
    upstash_redis_rest_url: str = ""
    upstash_redis_rest_token: str = ""

    # Storage paths
    data_dir: Path = Path(__file__).resolve().parent.parent / "data"
    jingles_dir: Path = Path(__file__).resolve().parent.parent / "jingles"

    # Audio extraction
    audio_sample_rate: int = 8000
    audio_clip_seconds: int = 55
    ytdlp_cookies_file: str = ""

    @property
    def cache_db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / "cache.db"


settings = Settings()
