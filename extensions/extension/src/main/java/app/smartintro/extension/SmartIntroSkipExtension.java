package app.smartintro.extension;

import android.content.Context;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Array;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Runtime extension injected into Morphe-patched YouTube & YouTube Music.
 *
 * 1. Hooks SBRequester.getSegments(String, List) to query the Smart Intro Skipper backend
 *    whenever official SponsorBlock has no intro/non-music/self-promo segment.
 * 2. Hooks SegmentPlaybackController.setCurrentVideoId(String) & setVideoTime(long) to apply
 *    a fail-safe brief start-of-track auto-mute (default 900ms max) so the initial ~0.5s
 *    promo blip before SponsorBlock seeks is completely silent.
 */
@SuppressWarnings("unused")
public final class SmartIntroSkipExtension {

    private static final String TAG = "MorpheSmartIntro";
    private static final String SPONSOR_SEGMENT_CLASS =
            "app.morphe.extension.shared.sponsorblock.objects.SponsorSegment";
    private static final String SEGMENT_CATEGORY_CLASS =
            "app.morphe.extension.shared.sponsorblock.objects.SegmentCategory";
    private static final String MORPHE_UTILS_CLASS =
            "app.morphe.extension.shared.Utils";

    private static final int CONNECT_TIMEOUT_MS = 3500;
    private static final int READ_TIMEOUT_MS = 8500;
    private static final int MAX_CACHE_ENTRIES = 500;

    private static final CachedIntro NO_INTRO_SENTINEL = new CachedIntro(false, 0L, 0L, "none");

    private static final Map<String, CachedIntro> MEMORY_CACHE =
            Collections.synchronizedMap(new LinkedHashMap<String, CachedIntro>(64, 0.75f, true) {
                @Override
                protected boolean removeEldestEntry(Map.Entry<String, CachedIntro> eldest) {
                    return size() > MAX_CACHE_ENTRIES;
                }
            });

    private static final Handler MAIN_HANDLER = new Handler(Looper.getMainLooper());
    private static final Object MUTE_LOCK = new Object();
    private static volatile boolean weMuted = false;
    private static volatile String activeVideoId = null;
    private static volatile long pendingIntroEndMs = 0L;

    private static final Runnable FAILSAFE_UNMUTE = SmartIntroSkipExtension::unmuteNow;

    private static final class CachedIntro {
        final boolean hasIntro;
        final long startMs;
        final long endMs;
        final String category;

        CachedIntro(boolean hasIntro, long startMs, long endMs, String category) {
            this.hasIntro = hasIntro;
            this.startMs = startMs;
            this.endMs = endMs;
            this.category = category;
        }
    }

    private SmartIntroSkipExtension() {
    }

    /** Replaced at patch time by SmartIntroSkipPatch. */
    private static String getBackendUrl() {
        return "https://ttskip.onrender.com";
    }

    /** Replaced at patch time by SmartIntroSkipPatch. */
    private static double getMinConfidence() {
        return 0.65;
    }

    /** Replaced at patch time by SmartIntroSkipPatch. */
    private static String getFallbackCategory() {
        return "music_offtopic";
    }

    /** Replaced at patch time by SmartIntroSkipPatch. */
    private static long getStartMuteMs() {
        return 900L;
    }

    /**
     * Hooked into SegmentPlaybackController.setCurrentVideoId(String).
     * Briefly mutes STREAM_MUSIC at track start so the ~0.5s promo blip before SponsorBlock
     * seeks is silent. Always protected by a hard failsafe timer.
     */
    public static void onVideoChanged(String videoId) {
        try {
            long muteMs = getStartMuteMs();
            if (muteMs <= 0L) {
                return;
            }
            if (videoId == null || videoId.isEmpty()) {
                unmuteNow();
                activeVideoId = null;
                pendingIntroEndMs = 0L;
                return;
            }
            if (videoId.equals(activeVideoId)) {
                return;
            }
            activeVideoId = videoId;
            pendingIntroEndMs = 0L;

            // If we already know this track has NO intro, skip muting entirely!
            CachedIntro cached = MEMORY_CACHE.get(videoId);
            if (cached != null && !cached.hasIntro) {
                unmuteNow();
                return;
            }
            if (cached != null && cached.hasIntro) {
                pendingIntroEndMs = cached.endMs;
            }

            muteBriefly(muteMs);
        } catch (Throwable t) {
            unmuteNow();
            Log.w(TAG, "onVideoChanged error: " + t.getMessage());
        }
    }

    /**
     * Hooked into SegmentPlaybackController.setVideoTime(long).
     * Unmutes immediately once playback jumps past the intro end timestamp.
     */
    public static void onVideoTime(long millis) {
        if (!weMuted) {
            return;
        }
        try {
            long targetEnd = pendingIntroEndMs;
            if (targetEnd > 0L && millis >= Math.max(0L, targetEnd - 300L)) {
                unmuteNow();
            }
        } catch (Throwable ignored) {
            unmuteNow();
        }
    }

    /**
     * Returns true when audio is routed to a Bluetooth / car stereo device.
     * Over Bluetooth AVRCP Absolute Volume, ADJUST_MUTE can drop car head-unit volume to 0
     * and ignore ADJUST_UNMUTE, so we skip start-muting whenever Bluetooth audio is active.
     */
    private static boolean isBluetoothAudioActive(AudioManager am) {
        try {
            if (am.isBluetoothA2dpOn() || am.isBluetoothScoOn()) {
                return true;
            }
            AudioDeviceInfo[] outputs = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS);
            if (outputs != null) {
                for (AudioDeviceInfo dev : outputs) {
                    int type = dev.getType();
                    // 7 = BLUETOOTH_SCO, 8 = BLUETOOTH_A2DP, 26 = BLE_HEADSET, 27 = BLE_SPEAKER
                    if (type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
                            || type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                            || type == 26
                            || type == 27) {
                        return true;
                    }
                }
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private static void muteBriefly(long maxMuteMs) {
        AudioManager am = getAudioManager();
        if (am == null || isBluetoothAudioActive(am)) {
            return;
        }
        synchronized (MUTE_LOCK) {
            MAIN_HANDLER.removeCallbacks(FAILSAFE_UNMUTE);
            if (!weMuted) {
                // Never override if the user already muted their device.
                if (am.isStreamMute(AudioManager.STREAM_MUSIC)) {
                    return;
                }
                am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_MUTE, 0);
                weMuted = true;
            }
            MAIN_HANDLER.postDelayed(FAILSAFE_UNMUTE, maxMuteMs);
        }
    }

    private static void unmuteNow() {
        synchronized (MUTE_LOCK) {
            MAIN_HANDLER.removeCallbacks(FAILSAFE_UNMUTE);
            if (!weMuted) {
                return;
            }
            weMuted = false;
            try {
                AudioManager am = getAudioManager();
                if (am != null) {
                    am.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_UNMUTE, 0);
                }
            } catch (Throwable t) {
                Log.w(TAG, "unmuteNow error: " + t.getMessage());
            }
        }
    }

    private static AudioManager getAudioManager() {
        try {
            Class<?> utilsClass = Class.forName(MORPHE_UTILS_CLASS);
            Method getContext = utilsClass.getMethod("getContext");
            Context ctx = (Context) getContext.invoke(null);
            if (ctx == null) {
                return null;
            }
            return (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
        } catch (Throwable ignored) {
            return null;
        }
    }

    /**
     * Entry point hooked into SBRequester.getSegments(String, List).
     */
    public static Object[] augmentSegments(String videoId, Object[] existingSegments) {
        if (videoId == null || videoId.isEmpty() || existingSegments == null) {
            return existingSegments;
        }

        try {
            // 1. If official SponsorBlock already covers an intro, record its end for unmute and return!
            long existingIntroEnd = findExistingIntroEndMs(existingSegments);
            if (existingIntroEnd > 0L) {
                if (videoId.equals(activeVideoId)) {
                    pendingIntroEndMs = existingIntroEnd;
                }
                return existingSegments;
            }

            // 2. Check in-memory LRU cache.
            CachedIntro cached = MEMORY_CACHE.get(videoId);
            if (cached == null) {
                cached = fetchFromSmartBackend(videoId);
                if (cached != null) {
                    MEMORY_CACHE.put(videoId, cached);
                }
            }

            if (cached == null || !cached.hasIntro || cached.endMs <= cached.startMs) {
                // Confirmed no intro -> unmute immediately so zero audio is lost!
                if (videoId.equals(activeVideoId)) {
                    unmuteNow();
                }
                return existingSegments;
            }

            if (videoId.equals(activeVideoId)) {
                pendingIntroEndMs = cached.endMs;
            }

            // 3. Construct a native Morphe SponsorSegment via reflection and prepend it.
            Object syntheticSegment = createSponsorSegment(
                    cached.category,
                    "smart-intro-" + videoId,
                    cached.startMs,
                    cached.endMs
            );
            if (syntheticSegment == null) {
                if (videoId.equals(activeVideoId)) {
                    unmuteNow();
                }
                return existingSegments;
            }

            Class<?> segmentClass = Class.forName(SPONSOR_SEGMENT_CLASS);
            Object[] augmented = (Object[]) Array.newInstance(segmentClass, existingSegments.length + 1);
            augmented[0] = syntheticSegment;
            System.arraycopy(existingSegments, 0, augmented, 1, existingSegments.length);
            Log.i(TAG, "Injected smart intro for " + videoId + ": " + cached.startMs + "ms -> " + cached.endMs + "ms");
            return augmented;
        } catch (Throwable t) {
            if (videoId.equals(activeVideoId)) {
                unmuteNow();
            }
            Log.w(TAG, "augmentSegments error for " + videoId + ": " + t.getMessage());
            return existingSegments;
        }
    }

    private static long findExistingIntroEndMs(Object[] segments) {
        if (segments.length == 0) {
            return 0L;
        }
        try {
            Class<?> segmentClass = Class.forName(SPONSOR_SEGMENT_CLASS);
            Field startField = segmentClass.getField("start");
            Field endField = segmentClass.getField("end");
            Field categoryField = segmentClass.getField("category");

            for (Object seg : segments) {
                if (seg == null) continue;
                long start = startField.getLong(seg);
                long end = endField.getLong(seg);
                if (start <= 12_000L && (end - start) >= 2_000L) {
                    Object cat = categoryField.get(seg);
                    if (cat != null) {
                        String catName = cat.toString();
                        if ("MUSIC_OFFTOPIC".equals(catName)
                                || "SELF_PROMO".equals(catName)
                                || "INTRO".equals(catName)
                                || "SPONSOR".equals(catName)) {
                            return end;
                        }
                    }
                }
            }
        } catch (Throwable ignored) {
        }
        return 0L;
    }

    private static CachedIntro fetchFromSmartBackend(String videoId) {
        String baseUrl = getBackendUrl();
        if (baseUrl == null || baseUrl.isEmpty()) {
            return null;
        }

        HttpURLConnection conn = null;
        try {
            String encodedId = URLEncoder.encode(videoId, StandardCharsets.UTF_8.name());
            URL url = new URL(baseUrl + "/api/v1/intro?videoID=" + encodedId);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setRequestProperty("Accept", "application/json");
            conn.setRequestProperty("User-Agent", "MorpheSmartIntro/1.1");

            int code = conn.getResponseCode();
            if (code != HttpURLConnection.HTTP_OK) {
                return null;
            }

            StringBuilder sb = new StringBuilder();
            try (BufferedReader reader = new BufferedReader(
                    new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    sb.append(line);
                }
            }

            JSONObject json = new JSONObject(sb.toString());
            boolean hasIntro = json.optBoolean("has_intro", false);
            double confidence = json.optDouble("confidence", 0.0);
            String detector = json.optString("detector", "none");

            if ("timeout_pending".equals(detector)) {
                return null;
            }

            if (!hasIntro || confidence < getMinConfidence()) {
                return NO_INTRO_SENTINEL;
            }

            long startMs = (long) (json.optDouble("start_sec", 0.0) * 1000.0);
            long endMs = (long) (json.optDouble("end_sec", 0.0) * 1000.0);
            String category = json.optString("category", getFallbackCategory());
            if (category == null || category.isEmpty() || "none".equals(category)) {
                category = getFallbackCategory();
            }

            return new CachedIntro(true, Math.max(0L, startMs), Math.max(0L, endMs), category);
        } catch (Throwable t) {
            Log.d(TAG, "Backend lookup failed for " + videoId + ": " + t.getMessage());
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static Object createSponsorSegment(String categoryKey, String uuid, long startMs, long endMs) {
        try {
            Class<?> categoryClass = Class.forName(SEGMENT_CATEGORY_CLASS);
            Method byKey = categoryClass.getMethod("byCategoryKey", String.class);
            Object category = byKey.invoke(null, categoryKey);
            if (category == null) {
                category = byKey.invoke(null, getFallbackCategory());
            }
            if (category == null) {
                category = byKey.invoke(null, "music_offtopic");
            }
            if (category == null) {
                return null;
            }

            Class<?> segmentClass = Class.forName(SPONSOR_SEGMENT_CLASS);
            Constructor<?> ctor = segmentClass.getConstructor(
                    categoryClass,
                    String.class,
                    long.class,
                    long.class,
                    boolean.class,
                    int.class
            );
            return ctor.newInstance(category, uuid, startMs, endMs, false, 1);
        } catch (Throwable t) {
            Log.w(TAG, "Failed to construct SponsorSegment: " + t.getMessage());
            return null;
        }
    }
}
