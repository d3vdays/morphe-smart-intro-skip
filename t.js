/* === Smart Intro Skipper Loader for TizenTube Cobalt === */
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

  // Load official latest TizenTube userScript.js from jsDelivr
  const s = document.createElement('script');
  s.src = 'https://cdn.jsdelivr.net/npm/@foxreis/tizentube/dist/userScript.js?v=' + Date.now();
  (document.head || document.documentElement).appendChild(s);
})();
