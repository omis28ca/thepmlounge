from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol
from urllib.parse import urlsplit

import boto3
import httpx
from botocore.config import Config as BotoConfig

try:  # fcntl exists in the Linux container but not on Windows test hosts.
    import fcntl
except ImportError:  # pragma: no cover - exercised by the Windows test run
    fcntl = None  # type: ignore[assignment]


LOGGER = logging.getLogger("zbm.playout")
UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


def parse_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("expected an ISO-8601 timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(UTC)


def format_datetime(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"{name} is required")
    return value


def positive_float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, str(default))
    value = float(raw)
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    value = int(raw)
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class Config:
    api_base_url: str
    api_token: str
    instance_id: str
    liquidsoap_socket: Path
    s3_endpoint_url: str
    s3_region: str
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str
    cache_root: Path
    cache_max_bytes: int
    cache_min_tracks: int
    default_track_seconds: float
    prefetch_lead_seconds: float
    poll_seconds: float
    heartbeat_seconds: float
    crossfade_seconds: float
    studio_duck_gain: float = 0.25
    external_stream_health_url: str | None = None
    external_stream_health_timeout_seconds: float = 5.0

    @classmethod
    def from_env(cls) -> Config:
        mode = required_env("STREAM_MODE")
        if mode not in {"development", "production"}:
            raise ValueError("STREAM_MODE must be development or production")
        if mode == "production" and os.environ.get("PRODUCTION_STREAM_CONFIRM") != (
            "BROADCAST_TO_ICECAST"
        ):
            raise ValueError("production controller requires explicit stream confirmation")
        studio_duck_gain = positive_float_env("STUDIO_DUCK_GAIN", 0.25)
        if studio_duck_gain > 0.8:
            raise ValueError("STUDIO_DUCK_GAIN must be no greater than 0.8")
        external_stream_health_url = (
            os.environ.get("EXTERNAL_STREAM_HEALTH_URL", "").strip() or None
        )
        if mode == "production" and external_stream_health_url is None:
            raise ValueError(
                "EXTERNAL_STREAM_HEALTH_URL is required for production stream verification"
            )
        if external_stream_health_url is not None:
            health_url = urlsplit(external_stream_health_url)
            if health_url.scheme not in {"http", "https"} or not health_url.hostname:
                raise ValueError("EXTERNAL_STREAM_HEALTH_URL must be an HTTP(S) URL")
            if health_url.username is not None or health_url.password is not None:
                raise ValueError("EXTERNAL_STREAM_HEALTH_URL must not contain credentials")
            if health_url.fragment:
                raise ValueError("EXTERNAL_STREAM_HEALTH_URL must not contain a fragment")
            if mode == "production" and health_url.scheme != "https":
                raise ValueError(
                    "EXTERNAL_STREAM_HEALTH_URL must use HTTPS in production"
                )
        return cls(
            api_base_url=required_env("API_BASE_URL").rstrip("/"),
            api_token=required_env("PLAYOUT_API_TOKEN"),
            instance_id=required_env("PLAYOUT_INSTANCE_ID"),
            liquidsoap_socket=Path(required_env("LIQUIDSOAP_SOCKET")),
            s3_endpoint_url=required_env("S3_ENDPOINT_URL"),
            s3_region=required_env("S3_REGION"),
            s3_access_key=required_env("S3_ACCESS_KEY_ID"),
            s3_secret_key=required_env("S3_SECRET_ACCESS_KEY"),
            s3_bucket=required_env("S3_BUCKET"),
            cache_root=Path(required_env("CACHE_ROOT")),
            cache_max_bytes=positive_int_env("CACHE_MAX_BYTES", 20 * 1024**3),
            cache_min_tracks=positive_int_env("CACHE_MIN_TRACKS", 20),
            default_track_seconds=positive_float_env("DEFAULT_TRACK_SECONDS", 240),
            prefetch_lead_seconds=positive_float_env("PREFETCH_LEAD_SECONDS", 12),
            poll_seconds=positive_float_env("CONTROLLER_POLL_SECONDS", 1),
            heartbeat_seconds=positive_float_env("HEARTBEAT_SECONDS", 10),
            crossfade_seconds=positive_float_env("CROSSFADE_SECONDS", 4),
            studio_duck_gain=studio_duck_gain,
            external_stream_health_url=external_stream_health_url,
            external_stream_health_timeout_seconds=positive_float_env(
                "EXTERNAL_STREAM_HEALTH_TIMEOUT_SECONDS", 5
            ),
        )


@dataclass(frozen=True)
class Claim:
    claim_type: str
    track_id: str
    object_bucket: str
    object_key: str
    claim_token: str
    lease_expires_at: str
    queue_entry_id: str | None = None
    playlist_entry_id: str | None = None
    artist: str | None = None
    title: str | None = None
    duration_seconds: float = 240
    replay_gain_db: float = 0

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any],
        *,
        expected_bucket: str,
        default_duration: float,
    ) -> Claim | None:
        claim_type = payload.get("claim_type")
        if claim_type == "none":
            return None
        if claim_type not in {"queue", "playlist"}:
            raise ValueError("unknown claim type")
        bucket = payload.get("object_bucket")
        if bucket != expected_bucket:
            raise ValueError("claim references an unexpected object bucket")
        key = payload.get("object_key")
        if not isinstance(key, str) or not key or any(ord(char) < 32 for char in key):
            raise ValueError("claim has an invalid object key")
        track_id = str(uuid.UUID(str(payload.get("track_id"))))
        claim_token = str(uuid.UUID(str(payload.get("claim_token"))))
        lease = format_datetime(parse_datetime(payload.get("lease_expires_at")))
        queue_id = (
            str(uuid.UUID(str(payload["queue_entry_id"])))
            if payload.get("queue_entry_id")
            else None
        )
        playlist_id = (
            str(uuid.UUID(str(payload["playlist_entry_id"])))
            if payload.get("playlist_entry_id")
            else None
        )
        if (claim_type == "queue") != bool(queue_id) or (
            claim_type == "playlist"
        ) != bool(playlist_id):
            raise ValueError("claim source does not match its type")
        duration = float(payload.get("duration_seconds") or default_duration)
        if duration <= 0:
            duration = default_duration
        gain = float(payload.get("replay_gain_db") or 0)
        return cls(
            claim_type=claim_type,
            track_id=track_id,
            object_bucket=bucket,
            object_key=key,
            claim_token=claim_token,
            lease_expires_at=lease,
            queue_entry_id=queue_id,
            playlist_entry_id=playlist_id,
            artist=_optional_text(payload.get("artist")),
            title=_optional_text(payload.get("title")),
            duration_seconds=duration,
            replay_gain_db=max(-40.0, min(gain, 40.0)),
        )


@dataclass(frozen=True)
class StudioPlayoutState:
    live: bool
    session_active: bool

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> StudioPlayoutState:
        live = payload.get("live")
        active = payload.get("session_active")
        if not isinstance(live, bool) or not isinstance(active, bool):
            raise ValueError("invalid studio state payload")
        return cls(live=live and active, session_active=active)


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned[:500] or None


@dataclass
class Prepared:
    claim: Claim
    local_path: str


@dataclass
class ActivePlayback:
    claim: Claim
    local_path: str
    playback_id: str
    started_at: str
    expected_end_at: str
    liquidsoap_marker: str | None
    queue_name: str = "next_queue"
    queue_attempted: bool = False
    queue_confirmed: bool = False
    start_reported: bool = False


@dataclass
class FinishRecord:
    playback_id: str
    outcome: str
    finished_at: str
    detail: str | None = None


@dataclass
class ControllerState:
    version: int = 1
    request_ids: dict[str, str] = field(default_factory=dict)
    prepared: Prepared | None = None
    activating: ActivePlayback | None = None
    current: ActivePlayback | None = None
    finishes: list[FinishRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ControllerState:
        if raw.get("version") != 1:
            raise ValueError("unsupported controller state version")
        prepared_raw = raw.get("prepared")
        activating_raw = raw.get("activating")
        current_raw = raw.get("current")
        return cls(
            request_ids={
                str(key): str(value)
                for key, value in dict(raw.get("request_ids") or {}).items()
            },
            prepared=_prepared_from_dict(prepared_raw) if prepared_raw else None,
            activating=_active_from_dict(activating_raw) if activating_raw else None,
            current=_active_from_dict(current_raw) if current_raw else None,
            finishes=[
                FinishRecord(**item) for item in list(raw.get("finishes") or [])
            ],
        )


def _prepared_from_dict(raw: Mapping[str, Any]) -> Prepared:
    return Prepared(claim=Claim(**dict(raw["claim"])), local_path=str(raw["local_path"]))


def _active_from_dict(raw: Mapping[str, Any]) -> ActivePlayback:
    values = dict(raw)
    values["claim"] = Claim(**dict(values["claim"]))
    values.setdefault("queue_name", "next_queue")
    return ActivePlayback(**values)


@contextmanager
def locked_file(handle: Any) -> Iterator[None]:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    try:
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def held_controller_lock(path: Path) -> Iterator[None]:
    """Hold the single-controller lock for the lifetime of the process."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class StateStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock_path = path.with_suffix(path.suffix + ".lock")

    def load(self) -> ControllerState:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock_handle, locked_file(lock_handle):
            if not self.path.exists():
                return ControllerState()
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                return ControllerState.from_dict(raw)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                LOGGER.exception("controller state is unreadable; starting conservatively")
                return ControllerState()

    def save(self, state: ControllerState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = json.dumps(state.to_dict(), indent=2, sort_keys=True)
        with self.lock_path.open("a+b") as lock_handle, locked_file(lock_handle):
            with temporary.open("w", encoding="utf-8") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)


class Api(Protocol):
    def claim(self, kind: str, request_id: str) -> Claim | None: ...

    def renew(self, claim: Claim) -> str: ...

    def release(self, claim: Claim, reason: str) -> None: ...

    def start(self, playback: ActivePlayback) -> None: ...

    def finish(self, record: FinishRecord) -> None: ...

    def heartbeat(self, online: bool, message: str | None = None) -> None: ...

    def studio_state(self) -> StudioPlayoutState: ...


class ApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        instance_id: str,
        bucket: str,
        default_duration: float,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.instance_id = instance_id
        self.bucket = bucket
        self.default_duration = default_duration
        self.client = client or httpx.Client(timeout=httpx.Timeout(15, connect=5))
        self.client.headers["X-Playout-Token"] = token

    def _post(self, path: str, payload: Mapping[str, Any]) -> httpx.Response:
        response = self.client.post(f"{self.base_url}/api/internal/playout{path}", json=payload)
        response.raise_for_status()
        return response

    def claim(self, kind: str, request_id: str) -> Claim | None:
        if kind not in {"interrupt", "priority", "next"}:
            raise ValueError("invalid claim endpoint")
        response = self._post(
            f"/claims/{kind}",
            {"request_id": request_id, "instance_id": self.instance_id},
        )
        return Claim.from_payload(
            response.json(),
            expected_bucket=self.bucket,
            default_duration=self.default_duration,
        )

    def renew(self, claim: Claim) -> str:
        response = self._post(
            "/claims/renew",
            {"claim_token": claim.claim_token, "instance_id": self.instance_id},
        )
        return format_datetime(parse_datetime(response.json()["lease_expires_at"]))

    def release(self, claim: Claim, reason: str) -> None:
        self._post(
            "/claims/release",
            {
                "claim_token": claim.claim_token,
                "instance_id": self.instance_id,
                "reason": reason[:500],
            },
        )

    def start(self, playback: ActivePlayback) -> None:
        claim = playback.claim
        self._post(
            "/events/start",
            {
                "playback_id": playback.playback_id,
                "track_id": claim.track_id,
                "claim_token": claim.claim_token,
                "queue_entry_id": claim.queue_entry_id,
                "playlist_entry_id": claim.playlist_entry_id,
                "started_at": playback.started_at,
                "expected_end_at": playback.expected_end_at,
                "instance_id": self.instance_id,
            },
        )

    def finish(self, record: FinishRecord) -> None:
        self._post(
            "/events/finish",
            {
                "playback_id": record.playback_id,
                "outcome": record.outcome,
                "finished_at": record.finished_at,
                "detail": record.detail,
            },
        )

    def heartbeat(self, online: bool, message: str | None = None) -> None:
        self._post(
            "/heartbeat",
            {
                "instance_id": self.instance_id,
                "stream_online": online,
                "status_message": message,
            },
        )

    def studio_state(self) -> StudioPlayoutState:
        response = self.client.get(
            f"{self.base_url}/api/internal/playout/studio-state"
        )
        response.raise_for_status()
        return StudioPlayoutState.from_payload(response.json())


class Liquidsoap(Protocol):
    def push(self, queue: str, uri: str) -> None: ...

    def skip(self, queue: str) -> None: ...

    def marker(self) -> str | None: ...

    def output_online(self) -> bool: ...

    def set_studio_live(self, live: bool, duck_gain: float) -> None: ...


class StreamHealth(Protocol):
    def online(self) -> bool: ...


class IcecastStreamHealth:
    """Fail-closed check of the public Icecast source status.

    Liquidsoap reports that an output is started while it is retrying a failed
    upstream connection. Icecast's own public status document is therefore the
    authoritative production signal exposed to listeners: idle mounts are
    omitted from it entirely, so any listed source means audio is live.
    """

    def __init__(
        self,
        url: str,
        timeout: float,
        client: httpx.Client | None = None,
    ):
        self.url = url
        self.client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            headers={
                "Accept": "application/json",
                "User-Agent": "ZoomBlackMagic-Playout/1.0",
            },
        )

    def online(self) -> bool:
        try:
            response = self.client.get(self.url)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, OSError):
            LOGGER.warning("external stream health check failed", exc_info=True)
            return False

        source = payload.get("icestats", {}).get("source") if isinstance(payload, dict) else None
        if isinstance(source, dict):
            return bool(source)
        if isinstance(source, list):
            return len(source) > 0

        LOGGER.warning("external stream health response omitted an active source")
        return False


class LiquidsoapClient:
    def __init__(self, path: Path, timeout: float = 5):
        self.path = path
        self.timeout = timeout
        self._studio_music_gain = 1.0
        self._studio_mic_gain = 0.0

    def command(self, command: str) -> str:
        if "\n" in command or "\r" in command:
            raise ValueError("Liquidsoap command must be one line")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(self.timeout)
            connection.connect(str(self.path))
            connection.sendall(command.encode("utf-8") + b"\n")
            chunks: list[bytes] = []
            while True:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                received = b"".join(chunks).replace(b"\r\n", b"\n")
                if received == b"END\n" or received.endswith(b"\nEND\n"):
                    break
        response = b"".join(chunks).decode("utf-8", errors="replace")
        if "ERROR" in response.upper():
            raise RuntimeError(f"Liquidsoap rejected command: {response[:300]}")
        return response

    def push(self, queue: str, uri: str) -> None:
        if queue not in {"now_queue", "next_queue"}:
            raise ValueError("unknown Liquidsoap queue")
        self.command(f"{queue}.push {uri}")

    def skip(self, queue: str) -> None:
        if queue not in {"now_queue", "next_queue"}:
            raise ValueError("unknown Liquidsoap queue")
        self.command(f"{queue}.skip")

    def marker(self) -> str | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return f"{stat.st_dev}:{stat.st_ino}:{stat.st_ctime_ns}"

    def output_online(self) -> bool:
        try:
            response = self.command("radio_output.status")
        except (OSError, RuntimeError):
            return False
        status_lines = [
            line.strip().casefold()
            for line in response.replace("\r\n", "\n").splitlines()
            if line.strip() and line.strip().casefold() != "end"
        ]
        # Liquidsoap's server response is a discrete state, not prose to search.
        # Exact matching prevents values such as "connecting" or
        # "connection failed" from being accepted because they contain "on".
        return len(status_lines) == 1 and status_lines[0] in {
            "connected",
            "on",
            "running",
            "started",
        }

    def set_studio_live(self, live: bool, duck_gain: float) -> None:
        target_music = duck_gain if live else 1.0
        target_mic = 1.0 if live else 0.0
        steps = 6 if live else 12
        total_seconds = 0.3 if live else 0.9
        start_music = self._studio_music_gain
        start_mic = self._studio_mic_gain
        for step in range(1, steps + 1):
            ratio = step / steps
            music = start_music + ((target_music - start_music) * ratio)
            microphone = start_mic + ((target_mic - start_mic) * ratio)
            self.command(f"studio.music_gain {music:.4f}")
            self.command(f"studio.mic_gain {microphone:.4f}")
            if step != steps:
                time.sleep(total_seconds / steps)
        self._studio_music_gain = target_music
        self._studio_mic_gain = target_mic


class Cache:
    def __init__(
        self,
        *,
        root: Path,
        bucket: str,
        max_bytes: int,
        min_tracks: int,
        s3: Any,
    ):
        self.root = root
        self.bucket = bucket
        self.max_bytes = max_bytes
        self.min_tracks = min_tracks
        self.cache_dir = root / "cache"
        self.index_path = self.cache_dir / "index.json"
        self.playlist_path = root / "playlists" / "cache-fallback.m3u"
        self.s3 = s3
        self._mutex = threading.Lock()

    @classmethod
    def from_config(cls, config: Config) -> Cache:
        s3 = boto3.client(
            "s3",
            endpoint_url=config.s3_endpoint_url,
            region_name=config.s3_region,
            aws_access_key_id=config.s3_access_key,
            aws_secret_access_key=config.s3_secret_key,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
            ),
        )
        return cls(
            root=config.cache_root,
            bucket=config.s3_bucket,
            max_bytes=config.cache_max_bytes,
            min_tracks=config.cache_min_tracks,
            s3=s3,
        )

    def prepare(
        self,
        claim: Claim,
        renew: Callable[[], None] | None = None,
    ) -> Path:
        if claim.object_bucket != self.bucket:
            raise ValueError("refusing to cache an unexpected bucket")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.playlist_path.parent.mkdir(parents=True, exist_ok=True)
        destination = self.cache_dir / f"{claim.track_id}.mp3"
        if destination.is_file() and destination.stat().st_size > 0:
            self._record(destination, claim)
            return destination
        temporary = destination.with_suffix(".mp3.part")
        if temporary.exists():
            temporary.unlink()
        if renew is not None:
            renew()
        callback = _RenewalCallback(renew, every_seconds=20)
        try:
            self.s3.download_file(
                claim.object_bucket,
                claim.object_key,
                str(temporary),
                Callback=callback,
            )
            if not temporary.is_file() or temporary.stat().st_size <= 0:
                raise RuntimeError("object-store download was empty")
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()
        if renew is not None:
            renew()
        self._record(destination, claim)
        return destination

    def _load_index(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            if raw.get("version") == 1 and isinstance(raw.get("tracks"), dict):
                return raw
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
        return {"version": 1, "tracks": {}}

    def _record(self, path: Path, claim: Claim) -> None:
        with self._mutex:
            index = self._load_index()
            tracks: dict[str, Any] = index["tracks"]
            tracks[path.stem] = {
                "path": str(path),
                "uri": self.uri_for(claim, path),
                "bytes": path.stat().st_size,
                "accessed_at": time.time(),
            }
            existing: list[tuple[str, dict[str, Any]]] = []
            for track_id, item in list(tracks.items()):
                item_path = Path(str(item.get("path", "")))
                if item_path.is_file() and item_path.stat().st_size > 0:
                    item["bytes"] = item_path.stat().st_size
                    existing.append((track_id, item))
                else:
                    tracks.pop(track_id, None)
            total = sum(int(item["bytes"]) for _, item in existing)
            for track_id, item in sorted(
                existing, key=lambda pair: float(pair[1].get("accessed_at", 0))
            ):
                if total <= self.max_bytes or len(tracks) <= self.min_tracks:
                    break
                candidate = Path(str(item["path"]))
                if candidate == path:
                    continue
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    pass
                total -= int(item["bytes"])
                tracks.pop(track_id, None)
            self._write_index(index)
            self._write_playlist(tracks)

    def _write_index(self, index: Mapping[str, Any]) -> None:
        temporary = self.index_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(index, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.index_path)

    def _write_playlist(self, tracks: Mapping[str, Mapping[str, Any]]) -> None:
        ordered = sorted(
            tracks.values(),
            key=lambda item: float(item.get("accessed_at", 0)),
            reverse=True,
        )
        lines = ["#EXTM3U"]
        lines.extend(
            str(item.get("uri") or Path(str(item["path"])))
            for item in ordered
        )
        temporary = self.playlist_path.with_suffix(".m3u.tmp")
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temporary, self.playlist_path)

    @staticmethod
    def uri_for(claim: Claim, path: Path) -> str:
        artist = _liquidsoap_metadata(claim.artist or "Unknown Artist")
        title = _liquidsoap_metadata(claim.title or path.stem)
        gain = f"{claim.replay_gain_db:.3f} dB"
        return (
            f'annotate:artist="{artist}",title="{title}",'
            f'liq_normalize_track_gain="{gain}":{path.resolve().as_uri()}'
        )


class _RenewalCallback:
    def __init__(self, renew: Callable[[], None] | None, every_seconds: float):
        self.renew = renew
        self.every_seconds = every_seconds
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def __call__(self, _bytes_transferred: int) -> None:
        if self.renew is None or time.monotonic() - self.last < self.every_seconds:
            return
        with self.lock:
            if time.monotonic() - self.last < self.every_seconds:
                return
            self.renew()
            self.last = time.monotonic()


def _liquidsoap_metadata(value: str) -> str:
    value = " ".join(value.replace("\x00", " ").split())
    return value.replace("\\", "\\\\").replace('"', '\\"')[:500]


class PlayoutController:
    def __init__(
        self,
        *,
        api: Api,
        cache: Cache,
        liquidsoap: Liquidsoap,
        store: StateStore,
        config: Config,
        clock: Callable[[], datetime] = utcnow,
        external_stream_health: StreamHealth | None = None,
    ):
        self.api = api
        self.cache = cache
        self.liquidsoap = liquidsoap
        self.store = store
        self.config = config
        self.clock = clock
        self.external_stream_health = external_stream_health
        self.state = store.load()
        self.last_heartbeat = 0.0
        self.studio_live = False

    def _save(self) -> None:
        self.store.save(self.state)

    def _claim(self, kind: str) -> Claim | None:
        request_id = self.state.request_ids.get(kind)
        if request_id is None:
            request_id = str(uuid.uuid4())
            self.state.request_ids[kind] = request_id
            self._save()
        claim = self.api.claim(kind, request_id)
        # A transport exception leaves the ID persisted, so a lost response retries
        # the same backend reservation. Any successful response completes the call.
        self.state.request_ids.pop(kind, None)
        self._save()
        return claim

    def _renew(self, claim: Claim) -> None:
        expires_at = self.api.renew(claim)
        object.__setattr__(claim, "lease_expires_at", expires_at)
        self._save()

    def _release(self, claim: Claim, reason: str) -> None:
        try:
            self.api.release(claim, reason)
        except (httpx.HTTPError, OSError):
            LOGGER.exception("claim release will be recovered by lease expiry")

    def _prepare(self, claim: Claim) -> Prepared:
        path = self.cache.prepare(claim, renew=lambda: self._renew(claim))
        return Prepared(claim=claim, local_path=str(path))

    def _prepare_playlist(self) -> None:
        if self.state.prepared is not None:
            return
        claim = self._claim("next")
        if claim is None:
            return
        try:
            prepared = self._prepare(claim)
        except Exception:
            self._release(claim, "cache preparation failed")
            raise
        self.state.prepared = prepared
        self._save()

    def _queue_activation(self, prepared: Prepared, *, interrupt: bool) -> bool:
        claim = prepared.claim
        self._renew(claim)
        now = self.clock()
        queue_name = "now_queue" if interrupt else "next_queue"
        previous = self.state.current
        active = ActivePlayback(
            claim=claim,
            local_path=prepared.local_path,
            playback_id=str(uuid.uuid4()),
            started_at=format_datetime(now),
            expected_end_at=format_datetime(now + timedelta(seconds=claim.duration_seconds)),
            liquidsoap_marker=self.liquidsoap.marker(),
            queue_name=queue_name,
        )
        self.state.activating = active
        if self.state.prepared == prepared:
            self.state.prepared = None
        self._save()
        active.queue_attempted = True
        self._save()
        try:
            uri = self.cache.uri_for(claim, Path(prepared.local_path))
            self.liquidsoap.push(queue_name, uri)
            active.queue_confirmed = True
            self._save()
        except Exception:
            self.state.activating = None
            self._save()
            self._release(claim, "Liquidsoap queue command failed")
            raise
        if interrupt and previous is not None:
            try:
                # Skip the queue that owns the old request. Skipping the
                # top-level source here could discard the just-pushed Play Now.
                self.liquidsoap.skip(previous.queue_name)
            except (OSError, RuntimeError):
                # now_queue is already the highest-priority source and the
                # track-insensitive fallback normally switches immediately.
                LOGGER.exception("could not explicitly skip the previous request")
        self.state.current = active
        self.state.activating = None
        if previous is not None:
            self.state.finishes.append(
                FinishRecord(
                    playback_id=previous.playback_id,
                    outcome="interrupted" if interrupt else "completed",
                    finished_at=format_datetime(now),
                    detail="Play Now" if interrupt else None,
                )
            )
        self._save()
        self._report_start()
        self._flush_finishes()
        return True

    def _report_start(self) -> None:
        current = self.state.current
        if current is None or current.start_reported:
            return
        self.api.start(current)
        current.start_reported = True
        self._save()

    def _flush_finishes(self) -> None:
        while self.state.finishes:
            record = self.state.finishes[0]
            self.api.finish(record)
            self.state.finishes.pop(0)
            self._save()

    def _discard_prepared(self, reason: str) -> None:
        if self.state.prepared is None:
            return
        prepared = self.state.prepared
        self.state.prepared = None
        self._save()
        self._release(prepared.claim, reason)

    def _handle_interrupt(self) -> bool:
        claim = self._claim("interrupt")
        if claim is None:
            return False
        try:
            prepared = self._prepare(claim)
            self._discard_prepared("superseded by Play Now")
            return self._queue_activation(prepared, interrupt=True)
        except Exception:
            self._release(claim, "Play Now preparation failed")
            raise

    def _natural_boundary(self) -> bool:
        # Check PLAY_NEXT at the transition itself. If one arrived after loop
        # prefetch, release that loop reservation so its cursor rolls back.
        priority = self._claim("priority")
        if priority is not None:
            self._discard_prepared("superseded by Play Next")
            try:
                return self._queue_activation(self._prepare(priority), interrupt=False)
            except Exception:
                self._release(priority, "Play Next preparation failed")
                raise
        if self.state.prepared is None:
            self._prepare_playlist()
        if self.state.prepared is None:
            return False
        return self._queue_activation(self.state.prepared, interrupt=False)

    def reconcile(self) -> None:
        self._flush_finishes()
        marker = self.liquidsoap.marker()
        if self.state.activating is not None:
            candidate = self.state.activating
            if candidate.queue_confirmed or (
                candidate.queue_attempted and candidate.liquidsoap_marker == marker
            ):
                # Avoid double-enqueue after an ambiguous lost local response.
                previous = self.state.current
                self.state.current = candidate
                self.state.activating = None
                if previous and previous.playback_id != candidate.playback_id:
                    self.state.finishes.append(
                        FinishRecord(
                            playback_id=previous.playback_id,
                            outcome=(
                                "interrupted"
                                if candidate.queue_name == "now_queue"
                                else "completed"
                            ),
                            finished_at=format_datetime(self.clock()),
                            detail=(
                                "controller recovered an in-flight Play Now"
                                if candidate.queue_name == "now_queue"
                                else None
                            ),
                        )
                    )
                self._save()
            else:
                self._release(candidate.claim, "controller restarted before queueing")
                self.state.activating = None
                self._save()
        current = self.state.current
        if current is not None and not current.start_reported:
            try:
                self._report_start()
            except httpx.HTTPStatusError as exc:
                if not 400 <= exc.response.status_code < 500:
                    raise
                self._release(current.claim, "backend rejected playback start")
                self.state.current = None
                self._save()
            current = self.state.current
        if current is not None and current.liquidsoap_marker != marker:
            if current.start_reported:
                self.state.finishes.append(
                    FinishRecord(
                        playback_id=current.playback_id,
                        outcome="failed",
                        finished_at=format_datetime(self.clock()),
                        detail="Liquidsoap session changed during controller restart",
                    )
                )
            else:
                self._release(current.claim, "Liquidsoap restarted before playback start")
            self.state.current = None
            self._save()
        self._flush_finishes()
        if self.state.prepared is not None:
            if Path(self.state.prepared.local_path).is_file():
                try:
                    self._renew(self.state.prepared.claim)
                except (httpx.HTTPError, OSError):
                    self._discard_prepared("prepared claim was not renewable after restart")
            else:
                self._discard_prepared("prepared cache file disappeared")

    def run_once(self) -> None:
        self._flush_finishes()
        self._report_start()
        try:
            if self._handle_interrupt():
                return
        except (httpx.HTTPError, OSError, RuntimeError):
            LOGGER.exception("Play Now check failed")
            return
        now = self.clock()
        current = self.state.current
        if current is None:
            self._natural_boundary()
            return
        expected_end = parse_datetime(current.expected_end_at)
        seconds_left = (expected_end - now).total_seconds()
        if seconds_left <= self.config.prefetch_lead_seconds and self.state.prepared is None:
            try:
                self._prepare_playlist()
            except (httpx.HTTPError, OSError, RuntimeError):
                LOGGER.exception("playlist prefetch failed; cache fallback remains available")
        if seconds_left <= self.config.crossfade_seconds:
            self._natural_boundary()

    def heartbeat(self) -> None:
        now = time.monotonic()
        if now - self.last_heartbeat < self.config.heartbeat_seconds:
            return
        online = self.liquidsoap.output_online()
        message = None if online else "Liquidsoap output unavailable"
        if online and self.external_stream_health is not None:
            online = self.external_stream_health.online()
            if not online:
                message = "Public Icecast source unavailable"
        self.api.heartbeat(online, message)
        self.last_heartbeat = now

    def sync_studio(self) -> None:
        try:
            studio = self.api.studio_state()
        except Exception:
            if self.studio_live:
                self.liquidsoap.set_studio_live(False, self.config.studio_duck_gain)
                self.studio_live = False
            raise
        if studio.live == self.studio_live:
            return
        self.liquidsoap.set_studio_live(studio.live, self.config.studio_duck_gain)
        self.studio_live = studio.live

    def run_studio_forever(self) -> None:
        """Keep microphone safety control independent from track downloads."""
        while True:
            try:
                self.sync_studio()
            except Exception:
                LOGGER.exception("Studio control check failed; music-only mode enforced")
            time.sleep(min(self.config.poll_seconds, 1.0))

    def touch_health(self) -> None:
        path = self.config.liquidsoap_socket.parent / "controller.health"
        path.touch()

    def run_forever(self) -> None:
        while self.liquidsoap.marker() is None:
            LOGGER.warning("waiting for Liquidsoap socket")
            self.touch_health()
            time.sleep(self.config.poll_seconds)
        threading.Thread(
            target=self.run_studio_forever,
            name="studio-control",
            daemon=True,
        ).start()
        reconciled = False
        while True:
            try:
                if not reconciled:
                    self.reconcile()
                    reconciled = True
                else:
                    self.run_once()
                self.heartbeat()
            except Exception:
                LOGGER.exception("controller iteration failed; cached fallback remains active")
            finally:
                try:
                    self.touch_health()
                except OSError:
                    LOGGER.exception("could not update controller health marker")
            time.sleep(self.config.poll_seconds)


def build_controller(config: Config) -> PlayoutController:
    api = ApiClient(
        base_url=config.api_base_url,
        token=config.api_token,
        instance_id=config.instance_id,
        bucket=config.s3_bucket,
        default_duration=config.default_track_seconds,
    )
    cache = Cache.from_config(config)
    liquidsoap = LiquidsoapClient(config.liquidsoap_socket)
    external_stream_health = None
    if config.external_stream_health_url is not None:
        external_stream_health = IcecastStreamHealth(
            config.external_stream_health_url,
            config.external_stream_health_timeout_seconds,
        )
    store = StateStore(config.cache_root / "controller-state.json")
    return PlayoutController(
        api=api,
        cache=cache,
        liquidsoap=liquidsoap,
        store=store,
        config=config,
        external_stream_health=external_stream_health,
    )


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = Config.from_env()
        lock_path = config.liquidsoap_socket.parent / "controller.lock"
        with held_controller_lock(lock_path):
            build_controller(config).run_forever()
    except (OSError, ValueError):
        LOGGER.exception("fatal controller configuration error")
        return 64
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
