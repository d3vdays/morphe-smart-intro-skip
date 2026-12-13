from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


CategoryType = Literal["music_offtopic", "selfpromo", "intro", "none"]


class IntroDetection(BaseModel):
    video_id: str
    has_intro: bool
    start_sec: float = 0.0
    end_sec: float = 0.0
    category: CategoryType = "none"
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    detector: str = "none"
    reason: str = ""
    cached: bool = False

    def to_sponsorblock_segment(self, category_override: Optional[str] = None) -> dict:
        cat = category_override or (self.category if self.category != "none" else "music_offtopic")
        return {
            "category": cat,
            "actionType": "skip",
            "segment": [round(self.start_sec, 3), round(self.end_sec, 3)],
            "UUID": f"smart-intro-{self.video_id}-{self.detector}",
            "videoDuration": 0,
            "locked": 0,
            "votes": 1,
            "description": f"SmartIntro ({self.detector}, conf={self.confidence:.2f}): {self.reason}",
        }


class ManualOverrideRequest(BaseModel):
    video_id: str
    start_sec: float = 0.0
    end_sec: float
    category: CategoryType = "music_offtopic"
    reason: str = "manual_override"


class VideoMetadata(BaseModel):
    video_id: str
    title: str = ""
    channel: str = ""
    channel_id: str = ""
    genre: str = ""
    duration_sec: float = 0.0
    is_indian_label: bool = False
    chapters: list[dict] = Field(default_factory=list)
    heatmap: list[dict] = Field(default_factory=list)
    captions_preview: list[dict] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
