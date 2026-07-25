# Zoom Black Magic architecture

This repository replaces the SAM Broadcaster automation layer while preserving
the public MP3 mount:

`https://zoombla1-gecko.radioca.st/stream`

The public site and player are part of the repository, but the listening URL is
not changed. Production source credentials are available only to the
production-profile Liquidsoap container.

```mermaid
flowchart LR
    Listener[Public listener] --> Caddy[Caddy edge]
    Owner[Single owner] --> Caddy
    Caddy --> Web[Public site and studio UI]
    Caddy --> Auth[Authelia OIDC + MFA]
    Caddy --> API[FastAPI control plane]
    Caddy --> MinIO[(Private MinIO)]
    API --> Postgres[(PostgreSQL)]
    API --> MinIO
    Worker[Ingestion workers] --> Postgres
    Worker --> MinIO
    Worker --> Analysis[FFmpeg + Chromaprint + recognition]
    Controller[Playout controller] --> API
    Controller --> MinIO
    Controller --> Liquidsoap[Liquidsoap]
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
- AcoustID and optional AudD recognition, with an explicit review state;
- manual artist, title and album correction and approval;
- an always-looping, versioned playlist with drag-and-drop ordering;
- durable Play Next and Play Now requests;
- one station-wide, operator-configured crossfade duration for predictable
  transitions, including immediate Play Now preemption;
- removal from rotation without deleting the original, plus archival;
- an audit trail for administrative mutations.

Journey sequencing is deliberately a future extension point. Its interface is
visible but disabled until mood and energy analysis produces trustworthy
features. A future planner should create an editable playlist draft; it must
never bypass owner review or priority commands.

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
   Confident, nonduplicate tracks become `ready` and are appended to the loop
   when automatic rotation is enabled. Uncertain tracks become `needs_review`.
7. A corrected review item can be explicitly approved and appended. A content
   duplicate additionally requires a deliberate duplicate acknowledgement;
   archive/restore cannot bypass that review.

Original files are retained. The playout layer applies the stored gain before
the stream is encoded, avoiding repeated MP3-to-MP3 transcoding in storage.

## Playout lifecycle

The controller claims one item at a time from PostgreSQL-backed state:

1. an interrupting Play Now request;
2. a queued Play Next request;
3. the next enabled entry in the persistent loop.

It caches the private object locally, sends a trusted local path plus metadata
to Liquidsoap over a Unix socket, and reports start/finish events and
heartbeats. A rolling local cache playlist supplies continuity if the API or
object store is briefly unavailable.

The development profile can publish only to its loopback-only Icecast service.
The production profile requires both an explicit profile and
`PRODUCTION_STREAM_CONFIRM=BROADCAST_TO_RADIOCAST`; a shared file lock prevents
the development and production outputs from running together.

## Security boundaries

- Caddy is the only service with public ports.
- Public, admin, authentication and upload traffic use separate hostnames.
- Authelia owns the one password identity and enforces WebAuthn or TOTP as the
  second factor.
- oauth2-proxy completes OIDC Authorization Code + PKCE and stores sessions in
  Valkey. The browser never receives OIDC tokens.
- Caddy removes client-supplied identity headers. The API accepts replacement
  identity headers only from Caddy's fixed network address, then pins the
  username and `zbm-admin` group.
- Administrative mutations require same-origin browser context and a custom
  CSRF header. Internal playout routes require a separate token.
- MinIO is private. Browser upload credentials are scoped, presigned and
  expiring; the MinIO console is not exposed.
- Liquidsoap's unauthenticated command server is Unix-socket-only and shared
  only with the controller.

## Persistence and backup unit

PostgreSQL and the versioned MinIO bucket form one logical backup unit.
Authelia's PostgreSQL database, MFA material, OIDC signing key and encryption
keys are a second required unit. Restore tests must cover both before cutover.
The local playout cache and Valkey sessions are disposable.
