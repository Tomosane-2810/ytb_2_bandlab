# ytb_2_bandlab

Windows CLI tool (pure Python) that downloads a YouTube video, applies audio edits through BandLab (configured by default to a **sample** `-2` semitones / -1 whole tone pitch shift), and muxes the rendered audio back onto the original video without re-encoding the video stream.

> **Note:** The `-2` semitone pitch shift is just a sample default for this starter workflow — the pipeline sends a full BandLab DAW revision payload, so you can customize any mix/effect/mastering setting (see [Extending Audio Edits](#extending-audio-edits)).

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

## Extending Audio Edits

Because `build_pitched_revision()` in `bandlab.py` clones and submits a full BandLab revision tree, `-2` semitones is only a sample default — you can edit any audio property by modifying `payload`, `first_track`, or `region` inside `build_pitched_revision()` before `POST /api/v1.3/revisions`:

### 1. Region settings (`tracks[0]["regions"][0]`)

All positions and fades are in **seconds** (not beats):

```python
region.update({
    "pitchShift": -2,       # semitones (sample default; -12..12)
    "playbackRate": 1.0,    # speed multiplier (e.g. 0.9 slower, 1.1 faster)
    "gain": 1.0,            # linear clip gain
    "fadeIn": 0.0,          # fade-in duration (seconds)
    "fadeOut": 0.0,         # fade-out duration (seconds)
})
```

### 2. Track & master levels

```python
payload["volume"] = 1.0          # master fader (observed ~0..2 linear scale)
first_track["volume"] = 1.0      # track fader
first_track["pan"] = 0.0         # -1.0 (left) .. 1.0 (right)
```

### 3. BandLab Mastering (server-side)

Set `payload["mastering"]` to bake a mastering preset directly into the rendered mixdown:

```python
payload["mastering"] = {"preset": "cdMaster", "bypass": False}
```

Observed preset names (from `bandlab-mcp`):
- `cdMaster` (UI: "Universal")
- `tapeMaster`
- `naturalMastering`
- `punchMastering`
- `enhanceClarity`
- `bassBoostMastering`
- `spatialMastering`
- `cinematicMastering`

> Note: `bandlab-mcp` observed that BandLab's API appears to ignore the `intensity` field during rendering and pushes loudness to ~`-12` LUFS.

### 4. Track effects chain (`tracks[0]["effects"]`)

`effects` is the real signal chain in processing order (`effectsData` is only UI preset metadata). Example:

```python
first_track["effects"] = [
    {
        "slug": "threeBandEq",
        "bypass": False,
        "params": {"lowGain": 0, "midGain": -1.5, "highGain": 2.0, "midFreq": 2000},
        "automation": {},
    },
    {
        "slug": "compressor",
        "bypass": False,
        "params": {"attack": 0.001, "knee": 6, "ratio": 4, "release": 0.068, "threshold": -20.0},
        "automation": {},
    },
    {
        "slug": "simpleStudioReverb",
        "bypass": False,
        "params": {"color": 8.5, "mix": 2.0, "size": 2.0},
        "automation": {},
    },
]
```

Other verified slugs include `bossGE7`, `reverbHybrid`, `tapeSimulator`, `expGate`, and `deEsser` (note: `deEsser` acts like a broadband compressor on a full stereo mix — prefer vocal-only tracks).

> **Important:** BandLab accepts any JSON and **silently ignores unknown effect slugs** (still returns HTTP `200`). Always verify slug names and param schemas against [`docs/effects-catalogue.json`](https://github.com/BerkantACUN/bandlab-mcp/blob/main/docs/effects-catalogue.json) in `bandlab-mcp`.

### 5. Stem splitting & paid limits

- **Free (daily limit):** BandLab Splitter (`POST https://source-separation.bandlab.io/v4/separation`) can separate `vocals`, `drums`, `bass`, and `other` stems.
- **Paid only (HTTP `402` on free accounts):** `guitar`/`piano` stems and Harmonizer require BandLab Membership.

### 6. Simple local edits (skip BandLab)

For basic volume, trim, fade, or loudness normalization, you can add `-af` filters directly in `mux_audio_onto_video()` inside `pipeline.py` (runs in ~1 second with zero network calls), e.g.:

```python
"-af", "loudnorm=I=-14:TP=-1.5:LRA=11"
```

## Windows Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

`ffmpeg` is bundled via `imageio-ffmpeg` — no manual FFmpeg installation or `PATH` changes required. **Node.js** (or Deno) should be available in `PATH` so `yt-dlp` can solve YouTube JS challenges (EJS) and avoid HTTP `403` download errors.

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
