from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv

from bandlab import BandLabClient
from pipeline import download_and_extract_wav, mux_audio_onto_video, sanitize_filename


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download a YouTube video, pitch-shift audio via BandLab (default -2 semitones), and mux back.",
    )
    parser.add_argument("url", nargs="?", help="YouTube video URL")
    parser.add_argument("--semitones", type=int, default=-2, help="Pitch shift in semitones (-12..12, default: -2)")
    parser.add_argument("--manual", action="store_true", help="Export WAV for manual editing in BandLab, then mux")
    parser.add_argument("--video", type=Path, help="Existing video file path (use with --audio to mux directly)")
    parser.add_argument("--audio", type=Path, help="Existing edited audio file path (use with --video to mux directly)")
    parser.add_argument("--out", type=Path, help="Output MP4 file path")
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = _parse_args()

    if not -12 <= args.semitones <= 12:
        print("Error: --semitones must be between -12 and 12.", file=sys.stderr)
        return 2

    if args.video or args.audio:
        if not (args.video and args.audio):
            print("Error: --video and --audio must be provided together.", file=sys.stderr)
            return 2
        out_path = args.out or Path("output") / f"{sanitize_filename(args.video.stem)}_new.mp4"
        mux_audio_onto_video(args.video, args.audio, out_path)
        print(f"Done: {out_path.resolve()}")
        return 0

    if not args.url:
        print("Error: provide a YouTube URL (or use --video and --audio).", file=sys.stderr)
        return 2

    refresh_token = os.getenv("BANDLAB_REFRESH_TOKEN", "").strip()
    template_id = os.getenv("BANDLAB_TEMPLATE_REVISION_ID", "").strip()
    if not args.manual and (not refresh_token or not template_id):
        print(
            "Missing BANDLAB_REFRESH_TOKEN or BANDLAB_TEMPLATE_REVISION_ID in .env.\n"
            "Configure .env (see .env.example) for full automation, or run with --manual.",
            file=sys.stderr,
        )
        return 2

    job_dir = Path("work") / uuid.uuid4().hex[:8]
    print(f"[1/3] Downloading video & extracting WAV into {job_dir}...")
    video_path, wav_path, title = download_and_extract_wav(args.url, job_dir)
    out_path = args.out or Path("output") / f"{sanitize_filename(title)}_{args.semitones}st.mp4"

    if args.manual:
        print(f"\nOriginal audio saved to: {wav_path.resolve()}")
        print(f"Edit it in BandLab (e.g. Pitch {args.semitones} semitones), export the audio, then paste its path below.")
        edited_raw = input("Path to edited audio file: ").strip().strip('"')
        if not edited_raw:
            print("Canceled before muxing.")
            return 1
        edited_audio = Path(edited_raw)
    else:
        min_interval_ms = int(os.getenv("BANDLAB_MIN_INTERVAL_MS", "1200"))
        edited_audio = job_dir / "bandlab_out.audio"
        print(f"[2/3] Uploading WAV to BandLab & rendering pitchShift={args.semitones}...")
        with BandLabClient(refresh_token=refresh_token, min_interval_ms=min_interval_ms) as client:
            client.process_pitch_shift(
                wav_path=wav_path,
                template_revision_id=template_id,
                out_audio_path=edited_audio,
                semitones=args.semitones,
            )

    print(f"[3/3] Muxing new audio onto original video -> {out_path}...")
    mux_audio_onto_video(video_path, edited_audio, out_path)
    print(f"Done: {out_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
