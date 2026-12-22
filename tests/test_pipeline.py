from __future__ import annotations

import copy
import subprocess
from pathlib import Path

import httpx
import pytest

from bandlab import SERVER_OWNED_KEYS, BandLabClient, build_pitched_revision
from pipeline import get_ffmpeg_exe, mux_audio_onto_video, validate_youtube_url


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://m.youtube.com/shorts/abc123def45",
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
    ],
)
def test_validate_youtube_url_accepts_valid(url: str) -> None:
    assert validate_youtube_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "",
        "file:///C:/Windows/System32/cmd.exe",
        "https://evil.example.com/watch?v=abc",
        "ftp://youtube.com/watch?v=abc",
        "https://notyoutube.com/watch?v=abc",
    ],
)
def test_validate_youtube_url_rejects_invalid(url: str) -> None:
    with pytest.raises(ValueError):
        validate_youtube_url(url)


def test_build_pitched_revision_clones_and_strips_server_keys() -> None:
    template = {
        "id": "rev-parent-1",
        "postId": "post-1",
        "createdOn": "2026-01-01T00:00:00Z",
        "modifiedOn": "2026-01-01T00:00:00Z",
        "counters": {"plays": 1},
        "stamp": "old-stamp",
        "mixdown": {"id": "mix-old", "status": "Ready", "file": "https://example.com/old.m4a"},
        "latestRevisionId": "rev-parent-1",
        "post": {"state": "Private"},
        "canEdit": True,
        "canPublish": True,
        "canMaster": True,
        "isPublic": True,
        "tracks": [{"id": "track-1", "name": "Vocals", "regions": [{"id": "old-reg"}]}],
    }
    snapshot = copy.deepcopy(template)

    result = build_pitched_revision(template, sample_id="sample-123", duration=12.5, semitones=-2)

    assert template == snapshot
    for key in SERVER_OWNED_KEYS:
        assert key not in result
    assert result["parentId"] == "rev-parent-1"
    assert result["isPublic"] is False
    assert result["samples"] == [{"id": "sample-123", "status": "Ready"}]
    regions = result["tracks"][0]["regions"]
    assert len(regions) == 1
    assert regions[0]["sampleId"] == "sample-123"
    assert regions[0]["endPosition"] == 12.5
    assert regions[0]["pitchShift"] == -2
    assert regions[0]["trackId"] == "track-1"


def test_mux_audio_onto_video_end_to_end(tmp_path: Path) -> None:
    ffmpeg = get_ffmpeg_exe()
    video_in = tmp_path / "in.mp4"
    audio_in = tmp_path / "new.wav"
    video_out = tmp_path / "Thể điệu Trung Thu.mp4"

    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=160x120:d=2:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(video_in),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=2",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(audio_in),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    result = mux_audio_onto_video(video_in, audio_in, video_out)
    assert result == video_out
    assert video_out.exists() and video_out.stat().st_size > 0

    probe = subprocess.run(
        [ffmpeg, "-i", str(video_out)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert "Video: h264" in probe.stderr
    assert "Audio: aac" in probe.stderr


def test_bandlab_client_retries_transient_tls_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bandlab.time.sleep", lambda _: None)
    session_file = tmp_path / "session.json"
    session_file.write_text('{"access_token":"tok","refresh_token":"ref","expires_at":9999999999}', encoding="utf-8")

    with BandLabClient(refresh_token="ref", min_interval_ms=0, session_file=session_file) as client:
        calls = 0

        def flaky_request(method: str, url: str, **_: object) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING] EOF")
            return httpx.Response(200, json={"id": "user-1"})

        monkeypatch.setattr(client._http, "request", flaky_request)
        resp = client._request("GET", "https://www.bandlab.com/api/v1.3/me")
        assert resp.json() == {"id": "user-1"}
        assert calls == 3
