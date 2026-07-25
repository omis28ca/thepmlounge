from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class MediaAnalysisError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class AudioAnalysis:
    duration_seconds: float
    codec_name: str
    bitrate_kbps: int | None
    sample_rate_hz: int
    channels: int
    integrated_lufs: float
    true_peak_dbfs: float
    loudness_range_lu: float
    replay_gain_db: float
    checksum_sha256: str
    source_tags: dict[str, str]
    raw_loudness: dict[str, Any]


async def _run(command: list[str], *, timeout_seconds: float) -> tuple[bytes, bytes]:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise MediaAnalysisError(
            "tool_missing", f"required executable not found: {command[0]}"
        ) from exc
    try:
        async with asyncio.timeout(timeout_seconds):
            stdout, stderr = await process.communicate()
    except TimeoutError as exc:
        process.kill()
        await process.wait()
        raise MediaAnalysisError("analysis_timeout", f"{command[0]} exceeded time limit") from exc
    if process.returncode != 0:
        diagnostic = stderr.decode("utf-8", errors="replace")[-1000:]
        raise MediaAnalysisError(
            "invalid_audio",
            f"{command[0]} rejected the media: {diagnostic}",
        )
    return stdout, stderr


def _safe_float(value: Any, *, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise MediaAnalysisError("invalid_analysis", f"missing or invalid {field}") from exc
    if not math.isfinite(result):
        raise MediaAnalysisError("invalid_analysis", f"non-finite {field}")
    return result


async def probe_audio(path: Path, ffprobe_binary: str) -> dict[str, Any]:
    stdout, _ = await _run(
        [
            ffprobe_binary,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        timeout_seconds=90,
    )
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise MediaAnalysisError("invalid_probe", "ffprobe returned invalid JSON") from exc
    streams = [
        stream for stream in payload.get("streams", []) if stream.get("codec_type") == "audio"
    ]
    if len(streams) != 1:
        raise MediaAnalysisError(
            "invalid_audio_streams", "file must contain exactly one audio stream"
        )
    stream = streams[0]
    if str(stream.get("codec_name", "")).casefold() != "mp3":
        raise MediaAnalysisError("unsupported_codec", "only MPEG Layer III audio is accepted")
    duration = _safe_float(
        stream.get("duration") or payload.get("format", {}).get("duration"),
        field="duration",
    )
    if duration <= 0 or duration > 24 * 60 * 60:
        raise MediaAnalysisError("invalid_duration", "track duration is outside the accepted range")
    sample_rate = int(stream.get("sample_rate", 0))
    channels = int(stream.get("channels", 0))
    if sample_rate < 8_000 or sample_rate > 384_000 or channels < 1 or channels > 8:
        raise MediaAnalysisError("invalid_audio_shape", "unsupported sample rate or channel count")
    return payload


async def measure_loudness(
    path: Path,
    *,
    ffmpeg_binary: str,
    target_lufs: float,
    target_true_peak_dbfs: float,
) -> dict[str, Any]:
    _, stderr = await _run(
        [
            ffmpeg_binary,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-sn",
            "-dn",
            "-af",
            (f"loudnorm=I={target_lufs}:TP={target_true_peak_dbfs}:LRA=11:print_format=json"),
            "-f",
            "null",
            "-",
        ],
        timeout_seconds=20 * 60,
    )
    text = stderr.decode("utf-8", errors="replace")
    candidates = re.findall(r"\{\s*\"input_i\".*?\}", text, flags=re.DOTALL)
    if not candidates:
        raise MediaAnalysisError("loudness_missing", "ffmpeg did not return loudness data")
    try:
        return json.loads(candidates[-1])
    except json.JSONDecodeError as exc:
        raise MediaAnalysisError(
            "loudness_invalid", "ffmpeg returned invalid loudness data"
        ) from exc


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def analyze_audio(
    path: Path,
    *,
    ffprobe_binary: str,
    ffmpeg_binary: str,
    target_lufs: float,
    target_true_peak_dbfs: float,
) -> AudioAnalysis:
    probe, loudness, checksum = await asyncio.gather(
        probe_audio(path, ffprobe_binary),
        measure_loudness(
            path,
            ffmpeg_binary=ffmpeg_binary,
            target_lufs=target_lufs,
            target_true_peak_dbfs=target_true_peak_dbfs,
        ),
        asyncio.to_thread(_hash_file, path),
    )
    stream = next(item for item in probe["streams"] if item.get("codec_type") == "audio")
    format_info = probe.get("format", {})
    duration = _safe_float(stream.get("duration") or format_info.get("duration"), field="duration")
    measured_lufs = _safe_float(loudness.get("input_i"), field="integrated loudness")
    measured_peak = _safe_float(loudness.get("input_tp"), field="true peak")
    loudness_range = _safe_float(loudness.get("input_lra"), field="loudness range")
    desired_gain = target_lufs - measured_lufs
    peak_safe_gain = target_true_peak_dbfs - measured_peak
    replay_gain = max(-18.0, min(18.0, desired_gain, peak_safe_gain))
    bit_rate = stream.get("bit_rate") or format_info.get("bit_rate")
    tags = {
        str(key).casefold()[:100]: str(value)[:1000]
        for key, value in (format_info.get("tags") or {}).items()
        if value is not None
    }
    return AudioAnalysis(
        duration_seconds=duration,
        codec_name=str(stream["codec_name"]),
        bitrate_kbps=round(int(bit_rate) / 1000) if bit_rate else None,
        sample_rate_hz=int(stream["sample_rate"]),
        channels=int(stream["channels"]),
        integrated_lufs=measured_lufs,
        true_peak_dbfs=measured_peak,
        loudness_range_lu=loudness_range,
        replay_gain_db=round(replay_gain, 3),
        checksum_sha256=checksum,
        source_tags=tags,
        raw_loudness={key: value for key, value in loudness.items()},
    )
