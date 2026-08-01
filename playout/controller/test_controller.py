from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from controller import (
    ActivePlayback,
    ApiClient,
    Cache,
    Claim,
    Config,
    ControllerState,
    FinishRecord,
    LiquidsoapClient,
    PlayoutController,
    Prepared,
    ShoutcastStreamHealth,
    StateStore,
    StudioPlayoutState,
    format_datetime,
)


UTC = timezone.utc
TRACK_ID = "bd994837-0b2c-4b52-b38a-d1cb7069aa6f"
QUEUE_ID = "fe21b5a9-ab38-426c-ab49-1f6ce51302d8"
PLAYLIST_ID = "203d2c5c-fe0a-46e8-a828-2123d85ba2bc"
TOKEN_ID = "69edeea8-447a-4bf3-81e0-e055633ce62c"


def claim_payload(
    claim_type: str = "playlist",
    *,
    track_id: str = TRACK_ID,
    token: str = TOKEN_ID,
) -> dict[str, Any]:
    return {
        "claim_type": claim_type,
        "track_id": track_id,
        "object_bucket": "zoom-media",
        "object_key": f"originals/{track_id}.mp3",
        "queue_entry_id": QUEUE_ID if claim_type == "queue" else None,
        "playlist_entry_id": PLAYLIST_ID if claim_type == "playlist" else None,
        "artist": "Artist",
        "title": "Title",
        "duration_seconds": 180,
        "replay_gain_db": 1.25,
        "claim_token": token,
        "lease_expires_at": "2026-07-25T00:05:00+00:00",
    }


def parsed_claim(claim_type: str = "playlist", **kwargs: Any) -> Claim:
    result = Claim.from_payload(
        claim_payload(claim_type, **kwargs),
        expected_bucket="zoom-media",
        default_duration=240,
    )
    assert result is not None
    return result


def config(root: Path) -> Config:
    return Config(
        api_base_url="http://api:8000",
        api_token="secret",
        instance_id="test-instance",
        liquidsoap_socket=root / "liquidsoap.sock",
        s3_endpoint_url="http://minio:9000",
        s3_region="us-east-1",
        s3_access_key="access",
        s3_secret_key="secret",
        s3_bucket="zoom-media",
        cache_root=root,
        cache_max_bytes=1024**3,
        cache_min_tracks=2,
        default_track_seconds=240,
        prefetch_lead_seconds=12,
        poll_seconds=1,
        heartbeat_seconds=10,
        crossfade_seconds=4,
    )


class FakeApi:
    def __init__(self) -> None:
        self.claims: dict[str, deque[Claim | None | BaseException]] = defaultdict(deque)
        self.claim_calls: list[tuple[str, str]] = []
        self.renew_calls: list[str] = []
        self.release_calls: list[tuple[str, str]] = []
        self.start_calls: list[str] = []
        self.finish_calls: list[FinishRecord] = []
        self.start_failures = 0
        self.studio = StudioPlayoutState(live=False, session_active=False)
        self.studio_failure = False
        self.heartbeats: list[tuple[bool, str | None]] = []

    def claim(self, kind: str, request_id: str) -> Claim | None:
        self.claim_calls.append((kind, request_id))
        value = self.claims[kind].popleft() if self.claims[kind] else None
        if isinstance(value, BaseException):
            raise value
        return value

    def renew(self, claim: Claim) -> str:
        self.renew_calls.append(claim.claim_token)
        return "2026-07-25T00:10:00+00:00"

    def release(self, claim: Claim, reason: str) -> None:
        self.release_calls.append((claim.claim_token, reason))

    def start(self, playback: ActivePlayback) -> None:
        self.start_calls.append(playback.playback_id)
        if self.start_failures:
            self.start_failures -= 1
            raise httpx.ReadTimeout("lost response")

    def finish(self, record: FinishRecord) -> None:
        self.finish_calls.append(record)

    def heartbeat(self, online: bool, message: str | None = None) -> None:
        self.heartbeats.append((online, message))

    def studio_state(self) -> StudioPlayoutState:
        if self.studio_failure:
            raise httpx.ReadTimeout("studio state unavailable")
        return self.studio


class FakeCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.fail = False
        self.prepared: list[str] = []

    def prepare(self, claim: Claim, renew: Any = None) -> Path:
        if renew:
            renew()
        if self.fail:
            raise RuntimeError("download failed")
        path = self.root / f"{claim.track_id}.mp3"
        path.write_bytes(b"mp3")
        self.prepared.append(claim.track_id)
        if renew:
            renew()
        return path

    @staticmethod
    def uri_for(claim: Claim, path: Path) -> str:
        return Cache.uri_for(claim, path)


class FakeLiquidsoap:
    def __init__(self) -> None:
        self.session = "session-1"
        self.pushes: list[tuple[str, str]] = []
        self.skips: list[str] = []
        self.fail_push = False
        self.studio_calls: list[tuple[bool, float]] = []
        self.online = True

    def marker(self) -> str:
        return self.session

    def push(self, queue: str, uri: str) -> None:
        self.pushes.append((queue, uri))
        if self.fail_push:
            raise RuntimeError("socket failed")

    def skip(self, queue: str) -> None:
        self.skips.append(queue)

    def output_online(self) -> bool:
        return self.online

    def set_studio_live(self, live: bool, duck_gain: float) -> None:
        self.studio_calls.append((live, duck_gain))


class FakeS3:
    def download_file(
        self,
        _bucket: str,
        _key: str,
        filename: str,
        Callback: Any = None,
    ) -> None:
        Path(filename).write_bytes(b"cached mp3")
        if Callback:
            Callback(10)


class FakeStreamHealth:
    def __init__(self, online: bool) -> None:
        self.is_online = online
        self.calls = 0

    def online(self) -> bool:
        self.calls += 1
        return self.is_online


class ControllerContractTests(unittest.TestCase):
    def test_liquidsoap_output_status_uses_exact_states(self) -> None:
        client = LiquidsoapClient(Path("unused.sock"))
        accepted = ("on\nEND\n", "CONNECTED\r\nEND\r\n", "running\nEND\n", "started")
        rejected = (
            "connecting\nEND\n",
            "connection failed\nEND\n",
            "disconnected\nEND\n",
            "not connected\nEND\n",
            "stopped\nEND\n",
            "off\nEND\n",
            "unknown\nEND\n",
            "\nEND\n",
        )

        for status in accepted:
            with self.subTest(status=status), patch.object(
                client, "command", return_value=status
            ):
                self.assertTrue(client.output_online())
        for status in rejected:
            with self.subTest(status=status), patch.object(
                client, "command", return_value=status
            ):
                self.assertFalse(client.output_online())

    def test_shoutcast_health_requires_streamstatus_one(self) -> None:
        responses = deque(
            [
                httpx.Response(
                    200,
                    content=b"<SHOUTCASTSERVER><STREAMSTATUS>1</STREAMSTATUS></SHOUTCASTSERVER>",
                ),
                httpx.Response(
                    200,
                    content=b"<SHOUTCASTSERVER><STREAMSTATUS>0</STREAMSTATUS></SHOUTCASTSERVER>",
                ),
                httpx.Response(200, content=b"<html>not provider stats</html>"),
            ]
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            return responses.popleft()

        probe = ShoutcastStreamHealth(
            "https://radio.example/stats?sid=1",
            timeout=2,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
        self.assertTrue(probe.online())
        self.assertFalse(probe.online())
        with self.assertLogs("zbm.playout", level="WARNING"):
            self.assertFalse(probe.online())

    def test_external_health_overrides_started_liquidsoap_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            provider = FakeStreamHealth(False)
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=FakeLiquidsoap(),
                store=StateStore(root / "state.json"),
                config=config(root),
                external_stream_health=provider,
            )

            controller.heartbeat()

            self.assertEqual(provider.calls, 1)
            self.assertEqual(
                api.heartbeats,
                [(False, "Public SHOUTcast source unavailable")],
            )

    def test_external_health_is_not_called_when_liquidsoap_is_down(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            liquidsoap = FakeLiquidsoap()
            liquidsoap.online = False
            provider = FakeStreamHealth(True)
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
                external_stream_health=provider,
            )

            controller.heartbeat()

            self.assertEqual(provider.calls, 0)
            self.assertEqual(
                api.heartbeats,
                [(False, "Liquidsoap output unavailable")],
            )

    def test_studio_sync_ducks_and_api_failure_restores_music(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            liquidsoap = FakeLiquidsoap()
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            api.studio = StudioPlayoutState(live=True, session_active=True)
            controller.sync_studio()
            self.assertTrue(controller.studio_live)
            self.assertEqual(liquidsoap.studio_calls, [(True, 0.25)])

            api.studio_failure = True
            with self.assertRaises(httpx.ReadTimeout):
                controller.sync_studio()
            self.assertFalse(controller.studio_live)
            self.assertEqual(liquidsoap.studio_calls[-1], (False, 0.25))

    def test_none_claim_returns_none(self) -> None:
        self.assertIsNone(
            Claim.from_payload(
                {"claim_type": "none"},
                expected_bucket="zoom-media",
                default_duration=240,
            )
        )

    def test_claim_rejects_unexpected_bucket(self) -> None:
        payload = claim_payload()
        payload["object_bucket"] = "other"
        with self.assertRaises(ValueError):
            Claim.from_payload(
                payload,
                expected_bucket="zoom-media",
                default_duration=240,
            )

    def test_uri_cannot_inject_server_command(self) -> None:
        payload = claim_payload()
        payload["artist"] = 'A"\nnext_queue.skip'
        claim = Claim.from_payload(
            payload,
            expected_bucket="zoom-media",
            default_duration=240,
        )
        assert claim is not None
        uri = Cache.uri_for(claim, Path("C:/cache/id.mp3"))
        self.assertNotIn("\n", uri)
        self.assertIn(r'A\" next_queue.skip', uri)
        self.assertIn('liq_normalize_track_gain="1.250 dB"', uri)

    def test_http_contract_uses_api_prefix_token_header_and_exact_payloads(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("/claims/interrupt"):
                return httpx.Response(200, json=claim_payload("queue"))
            if request.url.path.endswith("/claims/renew"):
                return httpx.Response(
                    200, json={"lease_expires_at": "2026-07-25T00:10:00+00:00"}
                )
            if request.url.path.endswith("/events/start"):
                return httpx.Response(200, json={"event_id": str(uuid.uuid4())})
            return httpx.Response(204)

        transport = httpx.MockTransport(handler)
        client = ApiClient(
            base_url="http://api:8000",
            token="playout-secret",
            instance_id="primary",
            bucket="zoom-media",
            default_duration=240,
            client=httpx.Client(transport=transport),
        )
        request_id = str(uuid.uuid4())
        claim = client.claim("interrupt", request_id)
        assert claim is not None
        client.renew(claim)
        playback = ActivePlayback(
            claim=claim,
            local_path="/cache/song.mp3",
            playback_id=str(uuid.uuid4()),
            started_at="2026-07-25T00:00:00+00:00",
            expected_end_at="2026-07-25T00:03:00+00:00",
            liquidsoap_marker="session",
        )
        client.start(playback)
        client.finish(
            FinishRecord(
                playback_id=playback.playback_id,
                outcome="completed",
                finished_at="2026-07-25T00:03:00+00:00",
            )
        )
        client.release(claim, "test release")

        self.assertEqual(
            requests[0].url.path,
            "/api/internal/playout/claims/interrupt",
        )
        self.assertEqual(requests[0].headers["X-Playout-Token"], "playout-secret")
        self.assertNotIn("authorization", requests[0].headers)
        claim_body = json.loads(requests[0].content)
        self.assertEqual(
            claim_body, {"request_id": request_id, "instance_id": "primary"}
        )
        start_body = json.loads(requests[2].content)
        self.assertEqual(start_body["playback_id"], playback.playback_id)
        self.assertEqual(start_body["claim_token"], claim.claim_token)
        self.assertEqual(start_body["queue_entry_id"], QUEUE_ID)
        finish_body = json.loads(requests[3].content)
        self.assertEqual(
            finish_body,
            {
                "playback_id": playback.playback_id,
                "outcome": "completed",
                "finished_at": "2026-07-25T00:03:00+00:00",
                "detail": None,
            },
        )

    def test_lost_claim_response_reuses_persisted_request_id(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            api.claims["interrupt"].extend(
                [httpx.ReadTimeout("lost response"), None]
            )
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=FakeLiquidsoap(),
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            with self.assertLogs("zbm.playout", level="ERROR"):
                controller.run_once()
            controller.run_once()
            interrupt_calls = [
                request_id for kind, request_id in api.claim_calls if kind == "interrupt"
            ]
            self.assertEqual(len(interrupt_calls), 2)
            self.assertEqual(interrupt_calls[0], interrupt_calls[1])

    def test_restart_retries_start_with_same_playback_id_without_requeue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            api.start_failures = 1
            liquidsoap = FakeLiquidsoap()
            first = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            prepared = Prepared(parsed_claim("playlist"), str(root / "track.mp3"))
            Path(prepared.local_path).write_bytes(b"mp3")
            with self.assertRaises(httpx.ReadTimeout):
                first._queue_activation(prepared, interrupt=False)
            playback_id = first.state.current.playback_id  # type: ignore[union-attr]
            second = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            second.reconcile()
            self.assertEqual(api.start_calls, [playback_id, playback_id])
            self.assertEqual(len(liquidsoap.pushes), 1)
            self.assertTrue(second.state.current.start_reported)  # type: ignore[union-attr]

    def test_queue_failure_releases_claim(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            liquidsoap = FakeLiquidsoap()
            liquidsoap.fail_push = True
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            with self.assertRaises(RuntimeError):
                controller._queue_activation(
                    Prepared(parsed_claim("playlist"), str(root / "song.mp3")),
                    interrupt=False,
                )
            self.assertTrue(api.release_calls)
            self.assertIsNone(controller.state.activating)

    def test_play_now_skips_previous_request_queue_not_top_level_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            api = FakeApi()
            liquidsoap = FakeLiquidsoap()
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=StateStore(root / "state.json"),
                config=config(root),
            )
            previous = ActivePlayback(
                claim=parsed_claim("playlist"),
                local_path=str(root / "old.mp3"),
                playback_id=str(uuid.uuid4()),
                started_at="2026-07-25T00:00:00+00:00",
                expected_end_at="2026-07-25T00:03:00+00:00",
                liquidsoap_marker=liquidsoap.marker(),
                queue_name="next_queue",
                queue_attempted=True,
                queue_confirmed=True,
                start_reported=True,
            )
            controller.state.current = previous
            play_now = parsed_claim(
                "queue",
                track_id="698c0f8c-461b-401f-8ef0-b1e4da2f7f36",
                token="9f73ada6-d26f-4d6a-bbbb-d0570d94e764",
            )
            path = root / "now.mp3"
            path.write_bytes(b"now")
            controller._queue_activation(
                Prepared(play_now, str(path)),
                interrupt=True,
            )
            self.assertEqual(liquidsoap.pushes[0][0], "now_queue")
            self.assertEqual(liquidsoap.skips, ["next_queue"])
            self.assertEqual(api.finish_calls[0].outcome, "interrupted")

    def test_fallback_playlist_retains_gain_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = Cache(
                root=root,
                bucket="zoom-media",
                max_bytes=1024**2,
                min_tracks=1,
                s3=FakeS3(),
            )
            claim = parsed_claim("playlist")
            cache.prepare(claim)
            playlist = (root / "playlists" / "cache-fallback.m3u").read_text(
                encoding="utf-8"
            )
            self.assertIn("annotate:", playlist)
            self.assertIn('artist="Artist"', playlist)
            self.assertIn('liq_normalize_track_gain="1.250 dB"', playlist)

    def test_minio_client_forces_path_style_sigv4(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = config(Path(temporary))
            with patch("controller.boto3.client", return_value=FakeS3()) as factory:
                Cache.from_config(settings)
            kwargs = factory.call_args.kwargs
            self.assertEqual(kwargs["config"].signature_version, "s3v4")
            self.assertEqual(kwargs["config"].s3["addressing_style"], "path")

    def test_late_play_next_releases_prefetch_without_advancing_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            now = datetime(2026, 7, 25, tzinfo=UTC)
            api = FakeApi()
            priority = parsed_claim(
                "queue",
                track_id="c9e61efa-91f4-44ff-b79e-83c578d28216",
                token="e12f75d2-2cad-4481-a99b-84f04d34e2c1",
            )
            api.claims["interrupt"].append(None)
            api.claims["priority"].append(priority)
            liquidsoap = FakeLiquidsoap()
            store = StateStore(root / "state.json")
            loop_claim = parsed_claim("playlist")
            loop_path = root / "loop.mp3"
            loop_path.write_bytes(b"loop")
            current_claim = parsed_claim(
                "playlist",
                track_id="5e7d3a9c-783d-474b-b800-5867788b20cd",
                token="e0e1f15f-607f-4a6a-8865-c883717fbeea",
            )
            current = ActivePlayback(
                claim=current_claim,
                local_path=str(root / "current.mp3"),
                playback_id=str(uuid.uuid4()),
                started_at=format_datetime(now - timedelta(seconds=176)),
                expected_end_at=format_datetime(now + timedelta(seconds=4)),
                liquidsoap_marker=liquidsoap.marker(),
                queue_attempted=True,
                queue_confirmed=True,
                start_reported=True,
            )
            store.save(
                ControllerState(
                    prepared=Prepared(loop_claim, str(loop_path)),
                    current=current,
                )
            )
            controller = PlayoutController(
                api=api,
                cache=FakeCache(root),  # type: ignore[arg-type]
                liquidsoap=liquidsoap,
                store=store,
                config=config(root),
                clock=lambda: now,
            )
            controller.run_once()

            self.assertEqual(controller.state.current.claim.track_id, priority.track_id)  # type: ignore[union-attr]
            self.assertIsNone(controller.state.prepared)
            self.assertTrue(
                any(token == loop_claim.claim_token for token, _ in api.release_calls)
            )
            self.assertEqual([queue for queue, _ in liquidsoap.pushes], ["next_queue"])
            self.assertEqual(api.finish_calls[0].playback_id, current.playback_id)
            self.assertEqual(api.finish_calls[0].outcome, "completed")


if __name__ == "__main__":
    unittest.main()
