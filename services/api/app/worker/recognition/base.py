from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class RecognitionResult:
    provider: str
    external_id: str | None
    confidence: float
    artist: str | None
    title: str | None
    album: str | None = None
    release_year: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class TrackRecognizer(ABC):
    @abstractmethod
    async def recognize(self, path: Path) -> RecognitionResult | None:
        raise NotImplementedError


class NullRecognizer(TrackRecognizer):
    async def recognize(self, path: Path) -> RecognitionResult | None:
        return None


class CompositeRecognizer(TrackRecognizer):
    def __init__(self, recognizers: list[TrackRecognizer], accept_confidence: float) -> None:
        self.recognizers = recognizers
        self.accept_confidence = accept_confidence

    async def recognize(self, path: Path) -> RecognitionResult | None:
        best: RecognitionResult | None = None
        for recognizer in self.recognizers:
            result = await recognizer.recognize(path)
            if result and (best is None or result.confidence > best.confidence):
                best = result
            if best and best.confidence >= self.accept_confidence:
                break
        return best
