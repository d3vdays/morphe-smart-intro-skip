from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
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
    description="Intelligent Indian music & self-promo intro detector + SponsorBlock-compatible proxy for Morphe YT, YT Music & TizenTube Cobalt.",
    version="1.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)

TIZENTUBE_UPSTREAM_JS = "https://cdn.jsdelivr.net/npm/@foxreis/tizentube/dist/userScript.js"
_tt_js_cache: dict = {"body": "", "fetched_at": 0.0}
_TT_JS_TTL_SEC = 60 * 60 * 6  # Refresh official TizenTube bundle every 6 hours

SMART_INTRO_TIZENTUBE_PRELUDE = r"""
/* === Smart Intro Skipper for TizenTube Cobalt === */
(function () {
  if (window.__smartIntroInstalled) return;
  window.__smartIntroInstalled = true;

  const BACKEND_BASE = 'https://morphe-smart-intro-skip.onrender.com';
  const MIN_CONF = 0.65;
  const MAX_START_MUTE_MS = 900;
  const INTRO_CATS = new Set(['music_offtopic', 'selfpromo', 'intro', 'sponsor']);
  const memCache = new Map();

  let weMuted = false;
  let muteTimer = null;
  let activeVideoId = null;
  let pendingIntroEnd = 0;

  function getCurrentVideoId() {
    try {
      if (window.sponsorblock && window.sponsorblock.videoID) {
        return window.sponsorblock.videoID;
      }
      if (location.hash && location.hash.includes('v=')) {
        const u = new URL(location.hash.substring(1), location.href);
        const v = u.searchParams.get('v');
        if (v) return v;
      }
      const u2 = new URL(location.href);
      return u2.searchParams.get('v') || '';
    } catch (_) {
      return '';
    }
  }

  function unmuteVideo() {
    if (muteTimer) {
      clearTimeout(muteTimer);
      muteTimer = null;
    }
    if (!weMuted) return;
    weMuted = false;
    try {
      const v = document.querySelector('video');
      if (v) v.muted = false;
    } catch (_) {}
  }

  function muteVideoBriefly() {
    try {
      const v = document.querySelector('video');
      if (!v || v.muted) return;
      v.muted = true;
      weMuted = true;
      if (muteTimer) clearTimeout(muteTimer);
      muteTimer = setTimeout(unmuteVideo, MAX_START_MUTE_MS);
    } catch (_) {}
  }

  window.addEventListener('hashchange', () => {
    const vid = getCurrentVideoId();
    if (!vid || vid === activeVideoId) return;
    activeVideoId = vid;
    pendingIntroEnd = 0;
    const cached = memCache.get(vid);
    if (cached && !cached.has_intro) {
      unmuteVideo();
      return;
    }
    if (cached && cached.has_intro) {
      pendingIntroEnd = cached.end_sec;
    }
    muteVideoBriefly();
  });

  setInterval(() => {
    if (!weMuted || !pendingIntroEnd) return;
    const v = document.querySelector('video');
    if (v && v.currentTime >= Math.max(0, pendingIntroEnd - 0.3)) {
      unmuteVideo();
    }
  }, 120);

  const origFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (!url.includes('sponsor.ajay.app/api/skipSegments')) {
      return origFetch(input, init);
    }

    const resp = await origFetch(input, init);
    const vid = getCurrentVideoId();
    if (!vid) return resp;

    let items = [];
    if (resp.ok) {
      try {
        const cloned = resp.clone();
        const data = await cloned.json();
        if (Array.isArray(data)) items = data;
      } catch (_) {}
    }

    const existingEntry = items.find((e) => e && e.videoID === vid);
    const existingIntro = existingEntry && Array.isArray(existingEntry.segments)
      ? existingEntry.segments.find(
          (s) => s && INTRO_CATS.has(s.category) && Array.isArray(s.segment) && s.segment[0] <= 12 && (s.segment[1] - s.segment[0]) >= 2
        )
      : null;

    if (existingIntro) {
      if (vid === activeVideoId) pendingIntroEnd = existingIntro.segment[1];
      return resp;
    }

    try {
      let det = memCache.get(vid);
      if (!det) {
        const r = await origFetch(`${BACKEND_BASE}/api/v1/intro?videoID=${encodeURIComponent(vid)}`);
        if (r.ok) {
          det = await r.json();
          if (det && det.detector !== 'timeout_pending') {
            memCache.set(vid, det);
          }
        }
      }

      if (!det || !det.has_intro || det.confidence < MIN_CONF || det.end_sec <= det.start_sec) {
        if (vid === activeVideoId) unmuteVideo();
        return resp;
      }

      if (vid === activeVideoId) pendingIntroEnd = det.end_sec;

      const synthetic = {
        category: det.category && det.category !== 'none' ? det.category : 'music_offtopic',
        actionType: 'skip',
        segment: [det.start_sec, det.end_sec],
        UUID: 'smart-intro-' + vid,
        locked: 0,
        votes: 1,
      };

      if (existingEntry && Array.isArray(existingEntry.segments)) {
        existingEntry.segments.unshift(synthetic);
      } else {
        items.push({ videoID: vid, segments: [synthetic] });
      }

      return new Response(JSON.stringify(items), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    } catch (err) {
      if (vid === activeVideoId) unmuteVideo();
      return resp;
    }
  };
})();
/* === End Smart Intro Skipper === */
"""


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


@app.api_route("/tt.js", methods=["GET", "HEAD"])
async def tizentube_smart_userscript(request: Request) -> Response:
    """
    Serves the latest official TizenTube userScript.js prepended with Smart Intro Skipper.
    Used by patched TizenTube Cobalt on Android TV / Google TV.
    """
    if request.method == "HEAD":
        return Response(
            status_code=200,
            headers={
                "Content-Type": "application/javascript; charset=utf-8",
                "Cache-Control": "public, max-age=300",
            },
        )

    now = time.time()
    if not _tt_js_cache["body"] or (now - _tt_js_cache["fetched_at"]) > _TT_JS_TTL_SEC:
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                r = await client.get(TIZENTUBE_UPSTREAM_JS)
                if r.status_code == 200 and len(r.text) > 1000:
                    _tt_js_cache["body"] = r.text
                    _tt_js_cache["fetched_at"] = now
        except Exception as exc:
            logger.warning("Failed refreshing upstream TizenTube userScript.js: %s", exc)

    if not _tt_js_cache["body"]:
        return Response(content="Upstream TizenTube JS unavailable", status_code=502)

    combined = SMART_INTRO_TIZENTUBE_PRELUDE + "\n" + _tt_js_cache["body"]
    return Response(
        content=combined,
        status_code=200,
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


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
