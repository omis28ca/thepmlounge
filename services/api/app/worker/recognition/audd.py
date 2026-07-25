from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

import httpx

from app.worker.recognition.base import RecognitionResult, TrackRecognizer


class AudDRecognizer(TrackRecognizer):
    def __init__(self, *, api_token: str, ffmpeg_binary: str) -> None:
        self.api_token = api_token
        self.ffmpeg_binary = ffmpeg_binary

    async def _sample(self, source: Path, destination: Path) -> bool:
        try:
            process = await asyncio.create_subprocess_exec(
                self.ffmpeg_binary,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-ss",
                "30",
                "-t",
                "15",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "96k",
                "-y",
                str(destination),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except FileNotFoundError:
            return False
        try:
            await asyncio.wait_for(process.wait(), timeout=120)
        except TimeoutError:
            process.kill()
            await process.wait()
            return False
        return process.returncode == 0 and destination.exists()

    async def recognize(self, path: Path) -> RecognitionResult | None:
        with tempfile.TemporaryDirectory(prefix="zbm-recognition-") as directory:
            sample = Path(directory) / "sample.mp3"
            if not await self._sample(path, sample):
                return None
            content = await asyncio.to_thread(sample.read_bytes)
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                "https://api.audd.io/",
                data={"api_token": self.api_token, "return": "apple_music,spotify"},
                files={"file": ("sample.mp3", content, "audio/mpeg")},
            )
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
        result = payload.get("result")
        if payload.get("status") != "success" or not result:
            return None
        # AudD does not expose a calibrated probability. A successful exact-audio
        # result is deliberately set just above the default acceptance threshold.
        return RecognitionResult(
            provider="audd",
            external_id=result.get("song_link") or result.get("spotify", {}).get("id"),
            confidence=0.8,
            artist=result.get("artist"),
            title=result.get("title"),
            album=result.get("album"),
            release_year=_release_year(result.get("release_date")),
            metadata={
                "label": result.get("label"),
                "song_link": result.get("song_link"),
                "timecode": result.get("timecode"),
            },
        )


def _release_year(value: Any) -> int | None:
    if not value:
        return None
    try:
        year = int(str(value)[:4])
    except ValueError:
        return None
    return year if 1850 <= year <= 2200 else None
