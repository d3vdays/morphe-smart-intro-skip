# Morphe Smart Intro Skipper (YouTube Music & YouTube)

Automatically detects and skips unsubmitted **self-promotions, Indian music label intro jingles (T-Series, Zee Music, YRF, Sony Music India, Tips, etc.), and movie dialogue intros** on Morphe-patched **YouTube Music** and **YouTube** whenever SponsorBlock has no segment.

## Architecture

```
YouTube Music / YouTube (Morphe Patched)
   │
   ├─► Official SponsorBlock (always checked first)
   │      └─ If intro/non-music segment exists -> skip immediately (0ms overhead)
   │
   └─► Smart Intro Skipper Backend (fallback when SponsorBlock has no intro)
          ├─ Stage 0: SQLite Cache (<1ms)
          ├─ Stage 1: Metadata (YouTube Chapters, Captions, Most-Replayed Heatmap)
          ├─ Stage 2: Audio slice download (first 55s, 8kHz mono via yt-dlp + ffmpeg)
          ├─ Stage 3: Indian Label Jingle Fingerprinting (backend/jingles/*.wav)
          ├─ Stage 4: OMV ↔ Clean Art Track (ATV) Audio Cross-Correlation Alignment
          ├─ Stage 5: Gemini 2.5 Flash Multimodal Audio Analysis (spoken promos & dialogues)
          └─ Stage 6: Offline Acoustic Silence-Gap & Energy Transition Fallback
```

## Project Structure

- `backend/` — FastAPI server + cascading multi-signal intro detector + SQLite cache + SponsorBlock-compatible proxy.
- `morphe-patch/` — Custom Morphe Patcher 2.9.0 bundle (`.mpp`) targeting both `com.google.android.apps.youtube.music` and `com.google.android.youtube`, hooking `SBRequester.getSegments`.

---

## Quick Start (Backend)

### 1. Install dependencies
```bash
# macOS (Homebrew)
brew install ffmpeg yt-dlp

cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

*(Optional, highly recommended for spoken Hindi/English self-promos & movie dialogue intros)*:
Add a free Gemini API key in `backend/.env`:
```env
GEMINI_API_KEY=your_key_here
```

### 2. Run the server
```bash
cd backend
uvicorn app.main:app --host 0.0.0.0 --port 8787
```

Or with Docker:
```bash
cd backend
docker build -t morphe-smart-intro .
docker run -p 8787:8787 --env-file .env -v $(pwd)/data:/app/data -v $(pwd)/jingles:/app/jingles morphe-smart-intro
```

### 3. Capture Indian Label Intro Jingles (Optional — Instant Exact Matching)
Capture any recurring label logo sting (e.g. T-Series, Zee Music, YRF, Sony Music India) once:
```bash
python3 backend/scripts/add_jingle.py --name tseries_sting --url "https://www.youtube.com/watch?v=<VIDEO_ID>" --start 0 --end 7.5
curl -X POST http://localhost:8787/api/v1/jingles/reload
```

---

## Connecting to Morphe YouTube Music & YouTube

### Method A: Instant Drop-In Proxy Mode (Works right now — NO re-patching!)
Because Morphe's SponsorBlock client sends the raw `videoID` to `/api/skipSegments`, you can point your **existing** Morphe-patched YouTube Music & YouTube directly to the backend:

1. Open **YouTube Music** (or **YouTube**) patched with Morphe.
2. Go to **Settings → Morphe → SponsorBlock → Change API URL**.
3. Set it to your backend URL (e.g. `http://<your-mac-lan-ip>:8787` or your deployed HTTPS URL).
4. Ensure **Music: Non-Music Section (`music_offtopic`)** and **Unpaid / Self Promotion (`selfpromo`)** are set to **Skip automatically**.

All official SponsorBlock segments, voting, and submissions are transparently proxied; Smart Intro Skipper only kicks in when SponsorBlock has no intro segment!

### Method B: Custom Morphe Patch Bundle (`.mpp`)
If you want official SponsorBlock queried directly from the phone with Smart Intro Skipper strictly as an in-app fallback (with on-device LRU cache & configurable confidence):

1. Build the `.mpp` bundle (requires JDK 17+ & Android SDK, or simply push `morphe-patch/` to GitHub to let the included GitHub Actions workflow build and publish the `.mpp` automatically):
   ```bash
   cd morphe-patch
   ./gradlew buildAndroid
   ```
   The compiled bundle is generated in `morphe-patch/patches/build/libs/`.
2. In **Morphe Manager**, add your patch bundle (local `.mpp` or GitHub repo source).
3. Select **Smart Intro Skip** alongside Morphe's **SponsorBlock** patch, set your **Smart Intro Backend URL** in patch options, and patch!
