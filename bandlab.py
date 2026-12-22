# shortcut: uses undocumented BandLab v1.3/v2.0 web endpoints, replace if an official API is released
from __future__ import annotations

import copy
import json
import time
import uuid
import wave
from pathlib import Path
from typing import Any

import httpx

OAUTH_TOKEN_ENDPOINT = "https://accounts.bandlab.com/oauth/connect/token"
OAUTH_CLIENT_ID = "bandlab_web"
API_V1_BASE = "https://www.bandlab.com/api/v1.3"
API_V2_BASE = "https://www.bandlab.com/api/v2.0"

EXPIRY_SKEW_SECONDS = 60.0
DEFAULT_SESSION_FILE = Path(".bandlab_session.json")
SERVER_OWNED_KEYS = (
    "id",
    "postId",
    "createdOn",
    "modifiedOn",
    "counters",
    "stamp",
    "mixdown",
    "spatialMixdown",
    "latestRevisionId",
    "post",
    "canEdit",
    "canPublish",
    "canMaster",
)
WEB_CLIENT_HEADERS = {
    "x-client-id": "BandLab-Web",
    "x-client-version": "10.3.22",
    "origin": "https://www.bandlab.com",
    "referer": "https://www.bandlab.com/studio",
}


def _wav_duration_seconds(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def build_pitched_revision(
    template_revision: dict[str, Any],
    sample_id: str,
    duration: float,
    semitones: int = -2,
) -> dict[str, Any]:
    """Clone a template revision and swap its first track region to the uploaded sample."""
    if not template_revision.get("id"):
        raise ValueError("Template revision is missing 'id'.")
    if duration <= 0:
        raise ValueError(f"Invalid audio duration: {duration}")

    tracks = template_revision.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("Template revision must contain at least one track.")

    payload = copy.deepcopy(template_revision)
    for key in SERVER_OWNED_KEYS:
        payload.pop(key, None)

    payload["parentId"] = template_revision["id"]
    payload["isPublic"] = False
    payload["samples"] = [{"id": sample_id, "status": "Ready"}]

    first_track = payload["tracks"][0]
    region: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "sampleId": sample_id,
        "startPosition": 0,
        "endPosition": duration,
        "sampleOffset": 0,
        "loopLength": 0,
        "playbackRate": 1,
        "pitchShift": semitones,
        "pitchTimeCorrection": None,
        "gain": 1,
        "fadeIn": 0,
        "fadeOut": 0,
    }
    if first_track.get("id"):
        region["trackId"] = first_track["id"]
    if "sampleId" in first_track:
        first_track["sampleId"] = None
    if "regionsMix" in first_track:
        first_track["regionsMix"] = None
    first_track["regions"] = [region]
    return payload


class BandLabClient:
    def __init__(
        self,
        refresh_token: str,
        min_interval_ms: int = 1200,
        session_file: Path = DEFAULT_SESSION_FILE,
        timeout: float = 60.0,
    ) -> None:
        self._refresh_token = refresh_token.strip()
        self._min_interval_s = max(0, min_interval_ms) / 1000.0
        self._session_file = session_file
        self._last_call_at = 0.0
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._http = httpx.Client(timeout=timeout, transport=httpx.HTTPTransport(retries=3))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BandLabClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _pace(self) -> None:
        wait = self._last_call_at + self._min_interval_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_call_at = time.monotonic()

    def _load_session(self) -> dict[str, Any] | None:
        if not self._session_file.exists():
            return None
        try:
            return json.loads(self._session_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _save_session(self, access_token: str, refresh_token: str, expires_at: float) -> None:
        data = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
        }
        self._session_file.write_text(json.dumps(data), encoding="utf-8")

    def _get_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if not force_refresh and self._access_token and now < self._expires_at - EXPIRY_SKEW_SECONDS:
            return self._access_token

        stored = self._load_session()
        if (
            not force_refresh
            and stored
            and stored.get("access_token")
            and now < float(stored.get("expires_at", 0)) - EXPIRY_SKEW_SECONDS
        ):
            self._access_token = stored["access_token"]
            self._refresh_token = stored.get("refresh_token") or self._refresh_token
            self._expires_at = float(stored["expires_at"])
            return self._access_token

        refresh_token = (stored or {}).get("refresh_token") or self._refresh_token
        if not refresh_token:
            raise RuntimeError("Missing BANDLAB_REFRESH_TOKEN.")

        self._pace()
        resp = self._http.post(
            OAUTH_TOKEN_ENDPOINT,
            data={
                "grant_type": "refresh_token",
                "client_id": OAUTH_CLIENT_ID,
                "refresh_token": refresh_token,
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"BandLab OAuth refresh failed (HTTP {resp.status_code}): {resp.text[:300]}")

        body = resp.json()
        access_token = body.get("access_token")
        if not access_token:
            raise RuntimeError("BandLab OAuth response did not include access_token.")

        # BandLab rotates refresh tokens; persist the replacement immediately so the session stays valid.
        new_refresh = body.get("refresh_token") or refresh_token
        expires_at = time.time() + float(body.get("expires_in", 3600))
        self._access_token = access_token
        self._refresh_token = new_refresh
        self._expires_at = expires_at
        self._save_session(access_token, new_refresh, expires_at)
        return access_token

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        retry_auth: bool = True,
    ) -> httpx.Response:
        token = self._get_token()
        req_headers = {
            "authorization": f"Bearer {token}",
            "accept": "application/json",
            "x-client-id": WEB_CLIENT_HEADERS["x-client-id"],
            "x-client-version": WEB_CLIENT_HEADERS["x-client-version"],
        }
        if headers:
            req_headers.update(headers)

        self._pace()
        resp = self._call_with_retry(lambda: self._http.request(method, url, headers=req_headers, json=json_body))
        if resp.status_code == 401 and retry_auth:
            self._get_token(force_refresh=True)
            return self._request(method, url, headers=headers, json_body=json_body, retry_auth=False)
        if resp.status_code >= 400:
            raise RuntimeError(f"BandLab {method} {url} failed (HTTP {resp.status_code}): {resp.text[:400]}")
        return resp

    def _call_with_retry(self, fn: Any, attempts: int = 3) -> Any:
        for attempt in range(1, attempts + 1):
            try:
                return fn()
            except httpx.TransportError:
                if attempt >= attempts:
                    raise
                time.sleep(float(attempt))

    def upload_wav(self, wav_path: Path) -> tuple[str, float]:
        duration = _wav_duration_seconds(wav_path)
        me = self._request("GET", f"{API_V1_BASE}/me").json()
        user_id = me.get("id")
        if not user_id:
            raise RuntimeError("Could not determine BandLab user id from /me.")

        sample_id = str(uuid.uuid4())
        grant_headers = {
            **WEB_CLIENT_HEADERS,
            "X-Amz-Meta-User-Id": str(user_id),
            "X-Amz-Meta-Device": "",
            "X-Amz-Meta-Source": "",
        }
        grant = self._request(
            "PUT",
            f"{API_V2_BASE}/uploads/samples/{sample_id}?format=wav",
            headers=grant_headers,
        ).json()
        upload_url = grant.get("value")
        if not upload_url:
            raise RuntimeError(f"Upload grant response missing 'value': {list(grant.keys())}")

        wav_bytes = wav_path.read_bytes()
        put_resp = self._call_with_retry(
            lambda: self._http.put(
                upload_url,
                headers={"Content-Type": "audio/wav"},
                content=wav_bytes,
                timeout=180.0,
            )
        )
        if put_resp.status_code >= 400:
            raise RuntimeError(f"Presigned WAV upload failed (HTTP {put_resp.status_code}): {put_resp.text[:300]}")

        # BandLab's /api/v2.0/uploads/{sampleId} returns 404 until a revision references the sample;
        # wait briefly to reduce the upload-to-render race instead of polling it.
        time.sleep(3.0)
        print(f"      Uploaded sample {sample_id} ({duration:.2f}s)")
        return sample_id, duration

    def process_pitch_shift(
        self,
        wav_path: Path,
        template_revision_id: str,
        out_audio_path: Path,
        semitones: int = -2,
        poll_interval_s: float = 4.0,
        max_polls: int = 45,
    ) -> Path:
        template = self._request("GET", f"{API_V1_BASE}/revisions/{template_revision_id}").json()
        sample_id, duration = self.upload_wav(wav_path)
        payload = build_pitched_revision(template, sample_id=sample_id, duration=duration, semitones=semitones)

        created = self._request("POST", f"{API_V1_BASE}/revisions", json_body=payload).json()
        new_id = created.get("id")
        if not new_id:
            raise RuntimeError(f"POST /revisions response missing 'id': {list(created.keys())}")

        mixdown: dict[str, Any] = created.get("mixdown") or {}
        empty_polls = 0
        reposted = False
        for _ in range(max_polls):
            status = mixdown.get("status")
            print(f"      Revision {new_id} mixdown status={status}")
            if status == "Ready":
                break
            if status == "Corrupted":
                raise RuntimeError(f"BandLab mixdown failed (Corrupted) for revision {new_id}.")
            if status in (None, "Empty"):
                empty_polls += 1
                if empty_polls >= 8 and not reposted:
                    # Documented BandLab upload race: a revision can stay Empty until re-POSTed.
                    print(f"      Revision {new_id} stayed Empty; re-posting once...")
                    created = self._request("POST", f"{API_V1_BASE}/revisions", json_body=payload).json()
                    new_id = created.get("id") or new_id
                    mixdown = created.get("mixdown") or {}
                    reposted = True
                    empty_polls = 0
                    continue
            else:
                empty_polls = 0
            time.sleep(poll_interval_s)
            rev = self._request("GET", f"{API_V1_BASE}/revisions/{new_id}").json()
            mixdown = rev.get("mixdown") or {}
        else:
            raise TimeoutError(f"Timed out waiting for BandLab mixdown on revision {new_id}.")

        audio_url = mixdown.get("file") or mixdown.get("audioUrl") or mixdown.get("url")
        if not audio_url:
            raise RuntimeError(f"Mixdown is Ready but no download URL found. Keys: {sorted(mixdown.keys())}")

        out_audio_path.parent.mkdir(parents=True, exist_ok=True)

        def _download_mixdown() -> None:
            with self._http.stream("GET", audio_url, timeout=180.0, follow_redirects=True) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"Failed to download BandLab mixdown (HTTP {resp.status_code})")
                with out_audio_path.open("wb") as fh:
                    for chunk in resp.iter_bytes():
                        fh.write(chunk)

        self._call_with_retry(_download_mixdown)
        return out_audio_path
