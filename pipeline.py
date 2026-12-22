from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import imageio_ffmpeg
import yt_dlp

ALLOWED_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "music.youtube.com",
}


def get_ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def validate_youtube_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in ALLOWED_YOUTUBE_HOSTS:
        raise ValueError(f"Not a valid YouTube URL: {url!r}")
    return cleaned


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    return cleaned[:80] or "video"


def _run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [get_ffmpeg_exe(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-15:])
        raise RuntimeError(f"ffmpeg failed (code {result.returncode}):\n{tail}")
    return result


def download_and_extract_wav(url: str, work_dir: Path) -> tuple[Path, Path, str]:
    valid_url = validate_youtube_url(url)
    work_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = get_ffmpeg_exe()

    ydl_opts = {
        "ffmpeg_location": ffmpeg,
        # Prefer H.264/AAC MP4 so output plays natively on Windows and iOS Photos without re-encoding video.
        "format": "bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(work_dir / "video.%(ext)s"),
        "noplaylist": True,
        # Enable Node/Deno + EJS solver so yt-dlp solves YouTube n/sig challenges and avoids HTTP 403.
        "js_runtimes": {"node": {}, "deno": {}},
        "remote_components": ["ejs:github"],
        "quiet": False,
        "no_warnings": False,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(valid_url, download=True)
        title = str(info.get("title") or "video")
        candidate = work_dir / "video.mp4"
        video_path = candidate if candidate.exists() else Path(ydl.prepare_filename(info)).with_suffix(".mp4")

    if not video_path.exists():
        raise FileNotFoundError(f"Downloaded video not found at {video_path}")

    wav_path = work_dir / "original.wav"
    _run_ffmpeg(
        [
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ]
    )
    return video_path, wav_path, title


def mux_audio_onto_video(video_path: Path, audio_path: Path, output_path: Path) -> Path:
    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")
    if not audio_path.exists():
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-y",
            "-i",
            str(video_path),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return output_path
