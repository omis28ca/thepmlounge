from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from app.worker.recognition.base import RecognitionResult, TrackRecognizer


class AcoustIDRecognizer(TrackRecognizer):
    def __init__(self, *, api_key: str, fpcalc_binary: str) -> None:
        self.api_key = api_key
        self.fpcalc_binary = fpcalc_binary

    async def _fingerprint(self, path: Path) -> tuple[int, str] | None:
        try:
            process = await asyncio.create_subprocess_exec(
                self.fpcalc_binary,
                "-json",
                str(path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return None
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=180)
        except TimeoutError:
            process.kill()
            await process.wait()
            return None
        if process.returncode != 0:
            return None
        try:
            payload = json.loads(stdout)
            return int(payload["duration"]), str(payload["fingerprint"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

    async def recognize(self, path: Path) -> RecognitionResult | None:
        fingerprint = await self._fingerprint(path)
        if not fingerprint:
            return None
        duration, value = fingerprint
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                "https://api.acoustid.org/v2/lookup",
                params={
                    "client": self.api_key,
                    "duration": duration,
                    "fingerprint": value,
                    "meta": "recordings+releasegroups",
                    "format": "json",
                },
            )
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
        results = payload.get("results") or []
        if not results:
            return None
        match = max(results, key=lambda item: float(item.get("score") or 0))
        recordings = match.get("recordings") or []
        if not recordings:
            return None
        recording = recordings[0]
        artists = ", ".join(
            artist.get("name", "")
            for artist in recording.get("artists") or []
            if artist.get("name")
        )
        release_groups = recording.get("releasegroups") or []
        album = release_groups[0].get("title") if release_groups else None
        return RecognitionResult(
            provider="acoustid",
            external_id=recording.get("id") or match.get("id"),
            confidence=max(0.0, min(1.0, float(match.get("score") or 0))),
            artist=artists or None,
            title=recording.get("title"),
            album=album,
            metadata={"acoustid_id": match.get("id")},
        )
