from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import CompletedPart, UploadCompleteRequest, UploadInitiateRequest


def test_upload_rejects_paths_and_non_mp3_extensions() -> None:
    for filename in ("../song.mp3", "folder/song.mp3", r"folder\song.mp3", "song.wav"):
        with pytest.raises(ValidationError):
            UploadInitiateRequest(
                filename=filename,
                size_bytes=1_000_000,
                content_type="audio/mpeg",
            )


def test_multipart_parts_must_be_unique_contiguous_and_are_sorted() -> None:
    request = UploadCompleteRequest(
        parts=[
            CompletedPart(part_number=2, etag='"bbb"'),
            CompletedPart(part_number=1, etag='"aaa"'),
        ]
    )
    assert [part.part_number for part in request.parts] == [1, 2]
    assert request.parts[0].etag == "aaa"
    with pytest.raises(ValidationError):
        UploadCompleteRequest(
            parts=[
                CompletedPart(part_number=1, etag="aaa"),
                CompletedPart(part_number=3, etag="ccc"),
            ]
        )
