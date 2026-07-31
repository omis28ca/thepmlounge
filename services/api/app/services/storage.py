from __future__ import annotations

from pathlib import Path
from typing import Any

import boto3
from botocore.client import Config

from app.config import Settings


class ObjectStorage:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key.get_secret_value(),
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path" if settings.s3_force_path_style else "auto"},
                connect_timeout=3,
                read_timeout=15,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    def check_bucket(self) -> None:
        self.client.head_bucket(Bucket=self.settings.s3_bucket)

    def presign_single_upload(
        self,
        *,
        key: str,
        content_type: str,
        track_id: str,
        expected_sha256: str | None,
    ) -> str:
        metadata = {"track-id": track_id}
        if expected_sha256:
            metadata["expected-sha256"] = expected_sha256.lower()
        return self.client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.settings.s3_bucket,
                "Key": key,
                "ContentType": content_type,
                "Metadata": metadata,
            },
            ExpiresIn=self.settings.s3_presign_ttl_seconds,
            HttpMethod="PUT",
        )

    def create_multipart_upload(
        self,
        *,
        key: str,
        content_type: str,
        track_id: str,
        expected_sha256: str | None,
    ) -> str:
        metadata = {"track-id": track_id}
        if expected_sha256:
            metadata["expected-sha256"] = expected_sha256.lower()
        response = self.client.create_multipart_upload(
            Bucket=self.settings.s3_bucket,
            Key=key,
            ContentType=content_type,
            Metadata=metadata,
        )
        return str(response["UploadId"])

    def presign_part(self, *, key: str, upload_id: str, part_number: int) -> str:
        return self.client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": self.settings.s3_bucket,
                "Key": key,
                "UploadId": upload_id,
                "PartNumber": part_number,
            },
            ExpiresIn=self.settings.s3_presign_ttl_seconds,
            HttpMethod="PUT",
        )

    def complete_multipart(self, *, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
        self.client.complete_multipart_upload(
            Bucket=self.settings.s3_bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
        )

    def abort_multipart(self, *, key: str, upload_id: str) -> None:
        self.client.abort_multipart_upload(
            Bucket=self.settings.s3_bucket,
            Key=key,
            UploadId=upload_id,
        )

    def head_object(self, *, bucket: str, key: str) -> dict[str, Any]:
        return self.client.head_object(Bucket=bucket, Key=key)

    def download_file(self, *, bucket: str, key: str, destination: Path) -> None:
        self.client.download_file(bucket, key, str(destination))

    def purge_object(self, *, bucket: str, key: str) -> int:
        """Permanently remove an object, including every stored version."""
        stored_versions: list[dict[str, str]] = []
        paginator = self.client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=bucket, Prefix=key):
            for collection in ("Versions", "DeleteMarkers"):
                for item in page.get(collection, []):
                    if item.get("Key") != key:
                        continue
                    version = {"Key": key}
                    if item.get("VersionId") is not None:
                        version["VersionId"] = str(item["VersionId"])
                    stored_versions.append(version)

        if not stored_versions:
            # This covers unversioned S3-compatible stores and is idempotent
            # when the object has already disappeared.
            self.client.delete_object(Bucket=bucket, Key=key)
            return 1

        deleted = 0
        for start in range(0, len(stored_versions), 1000):
            batch = stored_versions[start : start + 1000]
            response = self.client.delete_objects(
                Bucket=bucket,
                Delete={"Objects": batch, "Quiet": True},
            )
            errors = response.get("Errors", [])
            if errors:
                reasons = ", ".join(
                    f"{error.get('Code', 'unknown')}: {error.get('Message', 'delete failed')}"
                    for error in errors[:3]
                )
                raise RuntimeError(f"object version purge failed: {reasons}")
            deleted += len(batch)
        return deleted


def storage_from_request(request) -> ObjectStorage:
    return request.app.state.storage
