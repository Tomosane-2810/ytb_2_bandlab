# ytb_2_bandlab

Windows CLI tool (pure Python) that downloads a YouTube video, pitch-shifts its audio through BandLab (default: `-2` semitones / -1 whole tone), and muxes the rendered audio back onto the original video without re-encoding the video stream.

## What It Does

1. **YouTube download & WAV extraction** ([pipeline.py](pipeline.py))
   - Validates the input URL against allowed YouTube hosts (`youtube.com`, `youtu.be`, `m.youtube.com`, `music.youtube.com`).
   - Downloads H.264 (`avc1`) + AAC MP4 via `yt-dlp` (compatible with Windows and iOS Photos).
   - Extracts `44.1 kHz` stereo 16-bit PCM WAV (`original.wav`) using bundled `ffmpeg` (`imageio-ffmpeg`).
2. **Automated BandLab pitch shift** ([bandlab.py](bandlab.py))
   - Uploads `original.wav` to BandLab, creates a private revision (`isPublic: false`) with `pitchShift` (default `-2`), waits for BandLab's server-side mixdown render, and downloads the processed audio.
3. **Lossless video muxing** ([pipeline.py](pipeline.py))
   - Replaces the original audio track using `-c:v copy -c:a aac -b:a 256k -shortest -movflags +faststart` so video quality is untouched and muxing completes in ~1 second.
4. **CLI & fallback modes** ([main.py](main.py))
   - Supports full automation, `--manual` handoff (no BandLab token required), and direct `--video` + `--audio` muxing.

## Project Structure

- `pipeline.py` — YouTube URL validation, `yt-dlp` download, WAV extraction, and FFmpeg muxing.
- `bandlab.py` — Pure Python BandLab API client (`BandLabClient`) and revision builder (`build_pitched_revision`).
- `main.py` — CLI entry point.
- `tests/test_pipeline.py` — Offline unit & end-to-end FFmpeg tests (`pytest`).

## Ported BandLab API Protocol

BandLab does not publish an official developer API. The BandLab client in `bandlab.py` is a pure-Python (`httpx`) port of the private web API protocol documented and verified by [**BerkantACUN/bandlab-mcp**](https://github.com/BerkantACUN/bandlab-mcp) (MIT License) — removing the need for Node.js, MCP, or an LLM when only a fixed pitch shift is required.

### How the ported flow works

1. **OAuth token refresh & rotation** (ported from `src/auth.ts`)
   - Exchanges `BANDLAB_REFRESH_TOKEN` at `POST https://accounts.bandlab.com/oauth/connect/token` (`grant_type=refresh_token`, `client_id=bandlab_web`).
   - Persists the rotated `refresh_token`, `access_token`, and expiry to `.bandlab_session.json` so sessions self-renew without losing the latest token.
   - Spaces requests by `BANDLAB_MIN_INTERVAL_MS` (default `1200 ms`) to stay at human pace.
2. **WAV upload via v2.0** (ported from `scripts/upload-audio.mjs` & `docs/effects-reference.md`)
   - Fetches user ID from `GET /api/v1.3/me`.
   - Requests a presigned S3 upload URL via `PUT /api/v2.0/uploads/samples/{sampleId}?format=wav` with web client headers (`x-client-id: BandLab-Web`, `x-client-version: 10.3.22`, `X-Amz-Meta-User-Id`).
   - Uploads raw WAV bytes (`Content-Type: audio/wav`) to the presigned URL.
   - Computes audio duration locally with Python's stdlib `wave` module instead of polling `GET /api/v2.0/uploads/{sampleId}` (which returns HTTP `404` until a revision references the sample).
3. **Template revision cloning & pitch shift** (ported from `src/types.ts` & `src/mix.ts`)
   - Fetches an existing private template revision via `GET /api/v1.3/revisions/{BANDLAB_TEMPLATE_REVISION_ID}`.
   - Strips server-owned fields (`id`, `postId`, `createdOn`, `modifiedOn`, `counters`, `stamp`, `mixdown`, `spatialMixdown`, `latestRevisionId`, `post`, `canEdit`, `canPublish`, `canMaster`) so BandLab queues a fresh server-side render.
   - Clears stale `sampleId` / `regionsMix` references on `tracks[0]`, sets `parentId`, `isPublic: false`, `samples`, and replaces `tracks[0].regions` with a single region referencing the uploaded `sampleId`, `endPosition = duration` (seconds), and `pitchShift = semitones`.
   - Submits `POST /api/v1.3/revisions` with `x-client-id: BandLab-Web` and `x-client-version: 10.3.22` (required to avoid HTTP `400` client-version rejections on modern projects).
4. **Mixdown render polling & download**
   - Polls `GET /api/v1.3/revisions/{newId}` every `4s` until `mixdown.status == "Ready"`.
   - Handles BandLab's documented upload-to-render race: if `mixdown.status` stays `Empty` for 8 polls (~32s), re-POSTs the revision payload once.
   - Downloads the rendered audio URL from `mixdown.file` (with fallback to `audioUrl` / `url`).

> **Disclaimer:** Calling BandLab's private web endpoints can break without notice and conflicts with BandLab's Terms of Use (§4.2.7). Use a **secondary** BandLab account.

## Windows Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

`ffmpeg` is bundled via `imageio-ffmpeg` — no manual FFmpeg installation or `PATH` changes required.

### Configure `.env` (for automatic mode)

1. Sign in to [bandlab.com](https://www.bandlab.com) on a secondary account and save one private draft project with an audio track.
2. Open DevTools → Application → Cookies → `https://www.bandlab.com`, copy `refreshToken` into `BANDLAB_REFRESH_TOKEN`.
3. From DevTools Network tab (a request to `/api/v1.3/revisions/<id>`), copy `<id>` into `BANDLAB_TEMPLATE_REVISION_ID`.

## Usage

```powershell
# Full auto (default: -2 semitones / -1 whole tone)
.\.venv\Scripts\python main.py "https://www.youtube.com/watch?v=..."

# Custom pitch shift (-12..12)
.\.venv\Scripts\python main.py "https://www.youtube.com/watch?v=..." --semitones -4

# Manual BandLab handoff (no BandLab token required)
.\.venv\Scripts\python main.py "https://www.youtube.com/watch?v=..." --manual

# Direct mux of existing video + audio files
.\.venv\Scripts\python main.py --video work\<job>\video.mp4 --audio edited.wav --out output\final.mp4
```

Output videos are saved in `output\`.

## Verification

```powershell
.\.venv\Scripts\python -m pytest -v
```

Tests cover YouTube URL validation, revision cloning (`pitchShift` & stripped server-owned fields), and offline end-to-end FFmpeg H.264/AAC muxing.

## Credits

- BandLab private API flow and field semantics ported from [BerkantACUN/bandlab-mcp](https://github.com/BerkantACUN/bandlab-mcp) (MIT License).
