# Zoom Black Magic architecture

This repository replaces the SAM Broadcaster automation layer and streams to a
self-hosted Icecast service on the same host rather than a third-party
provider, at:

`https://STREAM_DOMAIN/stream`

The public site, player, and stream all run from this repository. Production
source credentials are available only to the production-profile Liquidsoap and
Icecast containers.

```mermaid
flowchart LR
    Listener[Public listener] --> Caddy[Caddy edge]
    Owner[Single owner] --> Caddy
    Caddy --> Web[Public site and studio UI]
    Caddy --> API[FastAPI control plane]
    Web -->|WebRTC microphone| MediaMTX[MediaMTX gateway]
    Web -.->|TURN relay if STUN can't traverse NAT| Coturn[Self-hosted TURN]
    Coturn -.-> MediaMTX
    Caddy --> MinIO[(Private MinIO)]
    API --> Postgres[(PostgreSQL)]
    API --> MinIO
    Worker[Ingestion workers] --> Postgres
    Worker --> MinIO
    Worker --> Analysis[FFmpeg + Chromaprint + recognition]
    Controller[Playout controller] --> API
    Controller --> MinIO
    Controller --> Liquidsoap[Liquidsoap]
    MediaMTX -->|Private RTSP| Liquidsoap
    Liquidsoap -->|Private Opus MPEG-TS cue| MediaMTX
    MediaMTX -->|Authenticated WHEP monitor| Web
    Liquidsoap --> Radiocast[Radioca.st /stream]
    Listener --> Radiocast
```

## Public experience

- `/` is a reconstruction of the existing Zoom Black Magic station page.
- The player connects directly to the existing Radioca.st MP3 stream.
- Public now-playing data comes from `/api/public/now-playing`.
- `/admin` redirects to the protected admin hostname in production.

## Owner experience

The private studio supports:

- multi-file MP3 selection and drag-and-drop batches;
- bounded concurrent uploads using short-lived S3 presigned URLs;
- background codec validation, checksum and duplicate detection;
- FFmpeg EBU-style loudness analysis and true-peak-safe track gain;
- optional AcoustID or AudD recognition that never blocks valid audio;
- filename-derived titles when recognition is unavailable or uncertain;
- an always-looping, versioned playlist with drag-and-drop ordering;
- two library actions: Add to loop and Play now;
- Play now moves or adds the song to the top of the loop and immediately
  interrupts with the station-wide fade;
- one station-wide, operator-configured crossfade duration for predictable
  transitions, including immediate Play Now preemption;
- removal from rotation without deleting the original;
- an audit trail for administrative mutations.

The Live Studio bar remains visible above those controls. The owner chooses a
preferred browser microphone once, and the server remembers its device ID and
label. When that device is available it is selected automatically; otherwise
the browser clearly falls back to its system default. The owner can toggle the
microphone with the large on-screen control or a configurable keyboard shortcut.
The shortcut works while the protected studio tab has focus, avoiding unsafe
system-wide hooks or extra desktop software.

The browser publishes only the microphone to MediaMTX over WebRTC, through a
self-hosted TURN relay (`coturn`) when STUN alone can't traverse the DJ's
network. Liquidsoap receives the microphone on the private Docker network and
performs the actual station mix: music ramps down quickly, the voice is
normalized, and music restores more gently when the microphone ends. Noise
gating is intentionally not applied — every build tried has crashed the
Liquidsoap process outright on this source (see `docs/DEPLOYMENT.md` for the
evidence trail) rather than just gating badly. This happens before the MP3
stream is sent to Radioca.st, so every listener hears the same mix.

For timing, Liquidsoap also branches the post-duck music bed before adding the
microphone, encodes that mix-minus cue as 48 kHz Opus in MPEG-TS, and sends it by
one-way UDP to MediaMTX on the private playout network. The protected Studio reads
that cue over WHEP/WebRTC. It therefore follows the active song and ducking without
feeding the DJ's delayed voice back into their headphones. Cue-output errors retry
independently behind a 100 ms prebuffer capped at 500 ms and cannot interrupt the
primary MP3 broadcast. The public player remains delayed by its normal encoder,
relay, and player buffering and is not an operator timing reference.

## Ingestion lifecycle

1. The API creates an immutable track ID and an upload job.
2. The browser uploads directly to private object storage. Large files use S3
   multipart upload and return each part ETag.
3. The API verifies the stored byte length, then queues the job. Completion is
   idempotent: the browser can repeat the same finalization request after a
   lost response, and a completed multipart object is reconciled with `HEAD`.
4. A worker downloads the object into an isolated temporary directory.
5. FFprobe validates the media shape and FFmpeg measures loudness. The worker
   computes SHA-256 and invokes configured recognition providers.
6. A unique fingerprint registry atomically selects one canonical track even
   when several ingestion workers finish identical files concurrently.
   Duplicate information is retained internally but does not block playback.
7. Every valid analyzed track becomes `ready`. Recognition improves metadata
   when confident; otherwise the filename becomes the title. The owner then
   chooses Add to loop or Play now.

Original files are retained. The playout layer applies the stored gain before
the stream is encoded, avoiding repeated MP3-to-MP3 transcoding in storage.

## Playout lifecycle

The controller claims one item at a time from PostgreSQL-backed state:

1. an interrupting Play Now request;
2. the next enabled entry in the persistent loop.

It caches the private object locally, sends a trusted local path plus metadata
to Liquidsoap over a Unix socket, and reports start/finish events and
heartbeats. A rolling local cache playlist supplies continuity if the API or
object store is briefly unavailable.

The development profile can publish only to its loopback-only Icecast service.
The production profile requires both an explicit profile and
`PRODUCTION_STREAM_CONFIRM=BROADCAST_TO_ICECAST`; a shared file lock prevents
the development and production outputs from running together.

The controller also polls the server-authoritative studio lease. A lost browser,
closed tab, ended media track, failed heartbeat, unavailable WebRTC source, or
expired session always restores music to full level. Mic ON/OFF and preference
changes are written to the audit trail.

## Security boundaries

- Caddy owns HTTP/HTTPS. MediaMTX exposes only its WebRTC ICE transport port;
  signaling remains behind the authenticated Caddy route.
- Public, admin, and upload traffic use separate hostnames.
- The API owns the one admin identity directly: a single username and an
  Argon2id password hash in configuration. `POST /api/admin/login` verifies
  it and issues a JWT held in an HttpOnly, Secure, `SameSite=Strict` session
  cookie; the API verifies that cookie itself on every `/api/admin/*`
  request. There is no second factor and no login-attempt lockout - this is a
  deliberately simple, not hardened, scheme; a leaked or brute-forced
  password reaches the full admin console.
- Caddy is a plain reverse proxy for admin traffic - it doesn't participate
  in authentication at all, since nothing downstream trusts proxy-injected
  headers anymore.
- Administrative mutations require same-origin browser context and a custom
  CSRF header. Internal playout routes require a separate token.
- MinIO is private. Browser upload credentials are scoped, presigned and
  expiring; the MinIO console is not exposed.
- Liquidsoap's unauthenticated command server is Unix-socket-only and shared
  only with the controller.
- WebRTC microphone publishing requires a short-lived, session-bound HMAC token.
  MediaMTX validates that token through the private API before accepting a
  publisher; its RTSP reader uses separate static credentials known only inside
  the stack. Monitor playback uses a distinct five-minute HMAC token scoped only
  to `read`, `studio-program`, and `webrtc`; Caddy never exposes the MediaMTX
  signaling endpoint without the protected admin session in front of it.
- The TURN relay issues short-lived, HMAC-derived credentials (coturn's
  `static-auth-secret` convention) from the same session endpoints as the
  WHIP/WHEP tokens above, rather than a fixed shared password reaching the
  browser. The relay itself is restricted from forwarding to loopback,
  link-local/metadata, or any of this stack's private Docker subnets, so an
  authenticated TURN session cannot be used to reach internal-only services.

## Persistence and backup unit

PostgreSQL and the versioned MinIO bucket form the one logical backup unit.
The admin credential itself lives only in configuration (`ADMIN_USERNAME`,
`ADMIN_PASSWORD_HASH_B64`, `JWT_SECRET`), not in a database, so there is
nothing auth-related to back up beyond the usual secrets backup. The local
playout cache is disposable.
