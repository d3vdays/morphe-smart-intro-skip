from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse

from app.audio_utils import resolve_cookies_file
from app.config import settings
from app.models import IntroDetection, ManualOverrideRequest
from app.pipeline import SmartIntroPipeline

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

pipeline = SmartIntroPipeline()
http_client: Optional[httpx.AsyncClient] = None

INTRO_COVERING_CATEGORIES = {"music_offtopic", "selfpromo", "intro", "sponsor"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    global http_client
    http_client = httpx.AsyncClient(
        base_url=settings.sponsorblock_upstream_url,
        timeout=settings.sponsorblock_timeout_sec,
        follow_redirects=True,
    )
    yield
    if http_client is not None:
        await http_client.aclose()


app = FastAPI(
    title="Morphe Smart Intro Skipper API",
    description="Intelligent Indian music & self-promo intro detector + SponsorBlock-compatible proxy for Morphe YT & YT Music.",
    version="1.0.0",
    lifespan=lifespan,
)


def _has_existing_intro_segment(segments: list[dict]) -> bool:
    """Return True if SponsorBlock already covers an intro/promo near the start of the video."""
    for seg in segments:
        cat = seg.get("category", "")
        bounds = seg.get("segment")
        if cat in INTRO_COVERING_CATEGORIES and isinstance(bounds, list) and len(bounds) == 2:
            start = float(bounds[0])
            end = float(bounds[1])
            if start <= 12.0 and (end - start) >= 2.0:
                return True
    return False


def _pick_allowed_category(requested_categories_raw: Optional[str], detected_category: str) -> str:
    """
    Ensure the returned synthetic segment uses a category the client actually requested
    so Morphe's SponsorBlock client will auto-skip it.
    """
    if not requested_categories_raw:
        return detected_category if detected_category != "none" else settings.default_segment_category

    try:
        requested = json.loads(requested_categories_raw)
        if isinstance(requested, list) and requested:
            if detected_category in requested:
                return detected_category
            for preferred in ("music_offtopic", "selfpromo", "intro", "sponsor"):
                if preferred in requested:
                    return preferred
            return str(requested[0])
    except Exception:
        pass
    return settings.default_segment_category


@app.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict:
    return {
        "status": "ok",
        "gemini_enabled": bool(settings.gemini_api_key and settings.enable_gemini_audio),
        "cookies_loaded": bool(resolve_cookies_file()),
        "jingles_loaded": len(pipeline.jingle_matcher.templates),
        "cache": pipeline.cache.stats(),
    }


@app.get("/api/v1/intro", response_model=IntroDetection)
async def detect_intro(
    videoID: str = Query(..., min_length=6, max_length=20),
    force: bool = Query(False),
) -> IntroDetection:
    """
    Dedicated endpoint called by the custom Morphe `SmartIntroSkipPatch`.
    Only invoked by the Android client when official SponsorBlock has no intro segment.
    """
    return await pipeline.detect(videoID, force_refresh=force)


@app.post("/api/v1/override", response_model=IntroDetection)
async def manual_override(req: ManualOverrideRequest) -> IntroDetection:
    """Manually set/correct the intro segment for any video_id."""
    det = IntroDetection(
        video_id=req.video_id,
        has_intro=req.end_sec > req.start_sec,
        start_sec=req.start_sec,
        end_sec=req.end_sec,
        category=req.category,
        confidence=1.0,
        detector="manual",
        reason=req.reason,
        cached=False,
    )
    pipeline.cache.put(det, is_manual=True)
    return det


@app.post("/api/v1/jingles/reload")
async def reload_jingles() -> dict:
    count = pipeline.jingle_matcher.reload()
    return {"jingles_loaded": count}


@app.get("/api/skipSegments")
async def sponsorblock_proxy_skip_segments(
    request: Request,
    videoID: str = Query(...),
    categories: Optional[str] = Query(None),
) -> Response:
    """
    100% Drop-In SponsorBlock Proxy Endpoint!
    Configure in Morphe-patched YouTube / YouTube Music:
      Settings -> Morphe -> SponsorBlock -> Change API URL -> http://<your-host>:8787
    1. Queries official SponsorBlock first.
    2. If SponsorBlock already has an intro/music_offtopic/selfpromo segment, returns it untouched.
    3. Otherwise runs the Smart Intro Detector and seamlessly appends the detected segment!
    """
    assert http_client is not None

    upstream_segments: list[dict] = []
    try:
        upstream_resp = await http_client.get(
            "/api/skipSegments",
            params=dict(request.query_params),
        )
        if upstream_resp.status_code == 200:
            data = upstream_resp.json()
            if isinstance(data, list):
                upstream_segments = data
    except Exception as exc:
        logger.warning("Upstream SponsorBlock request failed for %s: %s", videoID, exc)

    # If official SponsorBlock already covers the intro, return immediately!
    if _has_existing_intro_segment(upstream_segments):
        return JSONResponse(content=upstream_segments, status_code=200)

    # Fallback: Run our intelligent intro detector
    detection = await pipeline.detect(videoID)
    if detection.has_intro and detection.confidence >= settings.min_confidence:
        cat = _pick_allowed_category(categories, detection.category)
        synthetic = detection.to_sponsorblock_segment(category_override=cat)
        upstream_segments.insert(0, synthetic)
        logger.info(
            "Injected smart intro for %s: [%.2f, %.2f] (%s, conf=%.2f)",
            videoID,
            detection.start_sec,
            detection.end_sec,
            detection.detector,
            detection.confidence,
        )

    if upstream_segments:
        return JSONResponse(content=upstream_segments, status_code=200)
    return Response(content="Not Found", status_code=404)


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def sponsorblock_passthrough(path: str, request: Request) -> Response:
    """Transparently proxy all other SponsorBlock endpoints (votes, submissions, userInfo, VIP)."""
    assert http_client is not None
    body = await request.body()
    try:
        upstream_resp = await http_client.request(
            method=request.method,
            url=f"/api/{path}",
            params=dict(request.query_params),
            content=body if body else None,
            headers={"content-type": request.headers.get("content-type", "application/json")},
        )
        return Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=upstream_resp.headers.get("content-type"),
        )
    except Exception as exc:
        logger.warning("Upstream proxy error on /api/%s: %s", path, exc)
        return Response(content="Upstream SponsorBlock unavailable", status_code=502)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
