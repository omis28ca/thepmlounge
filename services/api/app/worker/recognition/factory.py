from __future__ import annotations

from app.config import Settings
from app.worker.recognition.acoustid import AcoustIDRecognizer
from app.worker.recognition.audd import AudDRecognizer
from app.worker.recognition.base import CompositeRecognizer, NullRecognizer, TrackRecognizer


def build_recognizer(settings: Settings) -> TrackRecognizer:
    recognizers: list[TrackRecognizer] = []
    acoustid_key = settings.acoustid_api_key.get_secret_value()
    if acoustid_key:
        recognizers.append(
            AcoustIDRecognizer(api_key=acoustid_key, fpcalc_binary=settings.fpcalc_binary)
        )
    audd_token = settings.audd_api_token.get_secret_value()
    if audd_token:
        recognizers.append(
            AudDRecognizer(api_token=audd_token, ffmpeg_binary=settings.ffmpeg_binary)
        )
    if not recognizers:
        return NullRecognizer()
    return CompositeRecognizer(recognizers, settings.recognition_accept_confidence)
