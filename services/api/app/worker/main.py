from __future__ import annotations

import asyncio
import logging
import os
import socket
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.db import make_engine, make_session_factory, utcnow
from app.models import IngestionJob, IngestionStatus, TrackStatus
from app.services.duplicates import register_content_fingerprint
from app.services.playlist import append_ready_track
from app.services.storage import ObjectStorage
from app.worker.analysis import AudioAnalysis, MediaAnalysisError, analyze_audio
from app.worker.recognition import RecognitionResult, TrackRecognizer, build_recognizer
from app.worker.recognition.base import NullRecognizer

LOGGER = logging.getLogger(__name__)


class IngestionWorker:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        storage: ObjectStorage,
        recognizer: TrackRecognizer,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.storage = storage
        self.recognizer = recognizer
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"

    async def recover_stale_jobs(self) -> int:
        cutoff = utcnow() - timedelta(seconds=self.settings.ingestion_lock_timeout_seconds)
        async with self.session_factory() as session, session.begin():
            result = await session.execute(
                update(IngestionJob)
                .where(
                    IngestionJob.status == IngestionStatus.PROCESSING,
                    IngestionJob.locked_at < cutoff,
                )
                .values(
                    status=IngestionStatus.QUEUED,
                    locked_at=None,
                    worker_id=None,
                    error_code="stale_worker_recovered",
                    error_message="Previous worker stopped before completing this job",
                )
            )
            return int(result.rowcount or 0)

    async def claim(self) -> IngestionJob | None:
        async with self.session_factory() as session, session.begin():
            job = await session.scalar(
                select(IngestionJob)
                .where(IngestionJob.status == IngestionStatus.QUEUED)
                .options(selectinload(IngestionJob.track))
                .order_by(IngestionJob.created_at, IngestionJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not job:
                return None
            job.status = IngestionStatus.PROCESSING
            job.progress_percent = 5
            job.attempts += 1
            job.locked_at = utcnow()
            job.worker_id = self.worker_id
            job.track.status = TrackStatus.PROCESSING
            await session.flush()
            # expire_on_commit=False keeps this detached job usable for immutable
            # object-location fields while expensive analysis runs off-transaction.
            return job

    async def process(self, job: IngestionJob) -> None:
        LOGGER.info("processing ingestion job %s", job.id)
        try:
            with tempfile.TemporaryDirectory(prefix="zbm-ingest-") as directory:
                local_path = Path(directory) / "original.mp3"
                await asyncio.to_thread(
                    self.storage.download_file,
                    bucket=job.track.object_bucket,
                    key=job.track.object_key,
                    destination=local_path,
                )
                if local_path.stat().st_size != job.track.size_bytes:
                    raise MediaAnalysisError(
                        "object_size_changed",
                        "stored object size differs from the upload declaration",
                    )
                analysis = await analyze_audio(
                    local_path,
                    ffprobe_binary=self.settings.ffprobe_binary,
                    ffmpeg_binary=self.settings.ffmpeg_binary,
                    target_lufs=self.settings.loudness_target_lufs,
                    target_true_peak_dbfs=self.settings.true_peak_target_dbfs,
                )
                if (
                    job.expected_checksum_sha256
                    and analysis.checksum_sha256.casefold()
                    != job.expected_checksum_sha256.casefold()
                ):
                    raise MediaAnalysisError(
                        "checksum_mismatch",
                        "stored object checksum differs from the declared checksum",
                    )
                recognition, recognition_error = await self._recognize_safely(local_path)
                await self.complete(job.id, analysis, recognition, recognition_error)
        except MediaAnalysisError as exc:
            await self.fail(job.id, exc.code, str(exc))
        except Exception:
            LOGGER.exception("unexpected ingestion failure for job %s", job.id)
            await self.fail(
                job.id,
                "processing_error",
                "Unexpected processing failure; inspect worker logs with the request time",
            )

    async def _recognize_safely(self, path: Path) -> tuple[RecognitionResult | None, str | None]:
        try:
            return await self.recognizer.recognize(path), None
        except Exception as exc:
            LOGGER.warning("recognition unavailable: %s", type(exc).__name__)
            return None, type(exc).__name__

    async def complete(
        self,
        job_id: uuid.UUID,
        analysis: AudioAnalysis,
        recognition: RecognitionResult | None,
        recognition_error: str | None,
    ) -> None:
        async with self.session_factory() as session, session.begin():
            job = await session.scalar(
                select(IngestionJob)
                .where(IngestionJob.id == job_id)
                .options(selectinload(IngestionJob.track))
                .with_for_update()
            )
            if not job or job.status != IngestionStatus.PROCESSING:
                LOGGER.warning("job %s is no longer owned by this worker", job_id)
                return
            track = job.track
            duplicate_id = await register_content_fingerprint(
                session,
                checksum_sha256=analysis.checksum_sha256,
                track_id=track.id,
            )

            track.checksum_sha256 = analysis.checksum_sha256
            track.duration_seconds = analysis.duration_seconds
            track.codec_name = analysis.codec_name
            track.bitrate_kbps = analysis.bitrate_kbps
            track.sample_rate_hz = analysis.sample_rate_hz
            track.channels = analysis.channels
            track.integrated_lufs = analysis.integrated_lufs
            track.true_peak_dbfs = analysis.true_peak_dbfs
            track.loudness_range_lu = analysis.loudness_range_lu
            track.replay_gain_db = analysis.replay_gain_db
            track.source_tags = analysis.source_tags
            track.analysis_metadata = {
                "audio": {
                    "algorithm": "ffmpeg_loudnorm_first_pass",
                    "target_lufs": self.settings.loudness_target_lufs,
                    "target_true_peak_dbfs": self.settings.true_peak_target_dbfs,
                    "raw_loudness": analysis.raw_loudness,
                },
                "recognition": {
                    "attempted": not isinstance(self.recognizer, NullRecognizer),
                    "error": recognition_error,
                    "raw": recognition.metadata if recognition else {},
                },
                "journey_features": {},
                **({"duplicate_of": str(duplicate_id)} if duplicate_id else {}),
            }
            track.analyzed_at = utcnow()

            confident_identity = bool(
                recognition
                and recognition.confidence >= self.settings.recognition_accept_confidence
                and recognition.artist
                and recognition.title
            )
            if recognition:
                track.recognition_provider = recognition.provider
                track.recognition_external_id = recognition.external_id
                track.recognition_confidence = recognition.confidence
                if confident_identity:
                    track.artist = recognition.artist
                    track.title = recognition.title
                    track.album = recognition.album
                    track.release_year = recognition.release_year

            needs_review = bool(duplicate_id) or not confident_identity
            track.status = TrackStatus.NEEDS_REVIEW if needs_review else TrackStatus.READY
            job.status = IngestionStatus.NEEDS_REVIEW if needs_review else IngestionStatus.COMPLETE
            job.progress_percent = 100
            job.completed_at = utcnow()
            job.locked_at = None
            job.worker_id = None
            if duplicate_id:
                duplicate_message = f"Audio content matches track {duplicate_id}"
                track.failure_code = "possible_duplicate"
                track.failure_message = duplicate_message
                job.error_code = "possible_duplicate"
                job.error_message = duplicate_message
            elif not confident_identity:
                review_message = "Audio is valid but artist/title identification needs review"
                track.failure_code = "identity_needs_review"
                track.failure_message = review_message
                job.error_code = "identity_needs_review"
                job.error_message = review_message
            else:
                track.failure_code = None
                track.failure_message = None
                job.error_code = None
                job.error_message = None
                if self.settings.auto_add_ready_tracks:
                    await append_ready_track(
                        session,
                        track=track,
                        actor="system:ingestion",
                    )
            await session.flush()
            LOGGER.info("completed ingestion job %s with status %s", job.id, job.status.value)

    async def fail(self, job_id: uuid.UUID, code: str, message: str) -> None:
        async with self.session_factory() as session, session.begin():
            job = await session.scalar(
                select(IngestionJob)
                .where(IngestionJob.id == job_id)
                .options(selectinload(IngestionJob.track))
                .with_for_update()
            )
            if not job:
                return
            safe_message = message[:2000]
            job.status = IngestionStatus.FAILED
            job.progress_percent = 100
            job.error_code = code[:100]
            job.error_message = safe_message
            job.completed_at = utcnow()
            job.locked_at = None
            job.worker_id = None
            job.track.status = TrackStatus.FAILED
            job.track.enabled = False
            job.track.failure_code = code[:100]
            job.track.failure_message = safe_message
            await session.flush()
            LOGGER.error("ingestion job %s failed: %s", job.id, code)

    async def _recover_stale_jobs_if_due(self, next_recovery_at: float) -> float:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if now < next_recovery_at:
            return next_recovery_at
        recovered = await self.recover_stale_jobs()
        if recovered:
            LOGGER.warning("recovered %s stale ingestion jobs", recovered)
        interval = max(
            5.0,
            min(60.0, self.settings.ingestion_lock_timeout_seconds / 2),
        )
        return now + interval

    async def run_forever(self) -> None:
        next_recovery_at = 0.0
        while True:
            next_recovery_at = await self._recover_stale_jobs_if_due(next_recovery_at)
            job = await self.claim()
            if not job:
                await asyncio.sleep(self.settings.ingestion_poll_seconds)
                continue
            await self.process(job)


async def async_main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    engine = make_engine(settings)
    worker = IngestionWorker(
        settings=settings,
        session_factory=make_session_factory(engine),
        storage=ObjectStorage(settings),
        recognizer=build_recognizer(settings),
    )
    try:
        await worker.run_forever()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(async_main())
