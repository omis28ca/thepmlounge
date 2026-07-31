from __future__ import annotations

from app.services.storage import ObjectStorage


class FakePaginator:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = pages

    def paginate(self, **kwargs):
        assert kwargs == {"Bucket": "media", "Prefix": "tracks/song.mp3"}
        return self.pages


class FakeS3Client:
    def __init__(self, pages: list[dict]) -> None:
        self.pages = pages
        self.delete_batches: list[list[dict[str, str]]] = []
        self.single_deletes: list[tuple[str, str]] = []

    def get_paginator(self, name: str) -> FakePaginator:
        assert name == "list_object_versions"
        return FakePaginator(self.pages)

    def delete_objects(self, *, Bucket: str, Delete: dict):
        assert Bucket == "media"
        self.delete_batches.append(Delete["Objects"])
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.single_deletes.append((Bucket, Key))


def make_storage(client: FakeS3Client) -> ObjectStorage:
    storage = ObjectStorage.__new__(ObjectStorage)
    storage.client = client
    return storage


def test_purge_object_removes_all_exact_versions_and_delete_markers() -> None:
    client = FakeS3Client(
        [
            {
                "Versions": [
                    {"Key": "tracks/song.mp3", "VersionId": "v2"},
                    {"Key": "tracks/song.mp3.bak", "VersionId": "other"},
                ],
                "DeleteMarkers": [
                    {"Key": "tracks/song.mp3", "VersionId": "marker"},
                ],
            },
            {
                "Versions": [
                    {"Key": "tracks/song.mp3", "VersionId": "v1"},
                ]
            },
        ]
    )

    deleted = make_storage(client).purge_object(bucket="media", key="tracks/song.mp3")

    assert deleted == 3
    assert client.delete_batches == [
        [
            {"Key": "tracks/song.mp3", "VersionId": "v2"},
            {"Key": "tracks/song.mp3", "VersionId": "marker"},
            {"Key": "tracks/song.mp3", "VersionId": "v1"},
        ]
    ]
    assert client.single_deletes == []


def test_purge_object_falls_back_for_unversioned_storage() -> None:
    client = FakeS3Client([{}])

    deleted = make_storage(client).purge_object(bucket="media", key="tracks/song.mp3")

    assert deleted == 1
    assert client.delete_batches == []
    assert client.single_deletes == [("media", "tracks/song.mp3")]
