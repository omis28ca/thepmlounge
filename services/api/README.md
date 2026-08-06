# Zoom Black Magic station API

This directory is the self-contained control-plane backend for the station. It
authenticates the one owner account itself (username + Argon2id-hashed
password, issuing a JWT session cookie) and does not modify uploaded MP3s.

## Responsibilities

- Private library records and immutable MinIO/S3 object references
- Presigned browser uploads (single PUT or multipart)
- Asynchronous validation, checksum, FFprobe and FFmpeg loudness analysis
- Optional acoustic recognition that never blocks valid audio
- Versioned drag-and-drop playlist ordering
- Interrupting `play_now` commands that also place the song first in the loop
- Public now-playing and stream-health projections
- An internal playout claim/event protocol
- Immutable administrative audit records

PostgreSQL is authoritative for station state. MinIO holds original audio.
Liquidsoap and the playout controller are separate processes; the controller
uses the internal API described below.

## Security boundary

There is exactly one admin account, defined entirely by configuration:
`ADMIN_USERNAME` and `ADMIN_PASSWORD_HASH_B64` (base64 of a full Argon2id PHC
digest). `POST /api/admin/login` verifies the submitted username/password
against those values and, on success, sets an HttpOnly, Secure (in
staging/production), `SameSite=Strict` session cookie containing a JWT
(`JWT_SECRET`, HS256, `JWT_EXPIRE_MINUTES` lifetime, default 8 hours).
`RequestContextMiddleware` reads and verifies that cookie on every request;
`require_admin` additionally checks the token's subject against
`ADMIN_USERNAME` and its groups against `REQUIRED_ADMIN_GROUP` (default
`zbm-admin`). `POST /api/admin/logout` clears the cookie. There is no second
factor and no login-attempt lockout - this is a deliberately simple scheme,
not a hardened one; a leaked or brute-forced password is enough to reach the
full admin console.

Caddy is a plain reverse proxy in front of `/api/admin/*` - it does not
participate in authentication at all, since the API verifies the session
cookie itself rather than trusting proxy-injected headers.

In staging/production, every `POST`, `PUT`, `PATCH`, or `DELETE` under
`/api/admin` must also send:

- `Origin` exactly equal to `ALLOWED_ADMIN_ORIGIN`
- `X-ZBM-CSRF: 1`
- `Sec-Fetch-Site: same-origin` when the browser supplies Fetch Metadata

Because authentication is now cookie-based (cookies attach automatically to
cross-site requests, unlike a bearer token in a header), this exact-Origin
check and custom header are what actually prevent a cross-site page from
riding an admin's session to perform a mutation. The frontend and API must be
served from the same configured admin origin.

`DEV_AUTH_BYPASS` defaults to false and is rejected by configuration
validation in staging or production. The independent `X-Playout-Token` is
required for machine endpoints and must contain at least 32 random characters
in staging/production.

## Routes

- `GET /health/live`
- `GET /health/ready`
- `GET /api/public/status`
- `GET /api/public/now-playing`
- `POST /api/admin/login`, `POST /api/admin/logout`, `GET /api/admin/me`
- `/api/admin/tracks`, `/uploads`, `/ingestion-jobs`, `/playlist`, `/queue`,
  and `/audit`
- `POST /api/internal/playout/heartbeat`
- `POST /api/internal/playout/claims/interrupt`
- `POST /api/internal/playout/claims/priority`
- `POST /api/internal/playout/claims/next`
- `POST /api/internal/playout/claims/renew`
- `POST /api/internal/playout/claims/release`
- `POST /api/internal/playout/events/start`
- `POST /api/internal/playout/events/finish`

The playout controller polls `claims/interrupt` while a song is active.
A returned `play_now` claim preempts the current source; Liquidsoap applies the
station-wide `CROSSFADE_SECONDS` transition. At a natural boundary, the
controller calls `claims/priority` for play-next and then `claims/next` for the
main loop. Splitting priority from the loop prevents a prefetched normal track
from masking a later play-next command.

Every claim request supplies a fresh controller `request_id` UUID and
`instance_id`. A successful response includes a `claim_token` and expiration.
The default lease is 90 seconds and is configurable with
`PLAYOUT_CLAIM_LEASE_SECONDS`. Renew during a slow cache/download operation.
Release a preparation failure; queue claims return to queued and playlist
claims restore the prior cursor. Expired claims are reconciled on subsequent
claims. Repeating a still-active request ID returns the same claim.

Start events supply a controller-generated `playback_id` and the claim token.
Repeating an identical start returns the existing event. Finish addresses the
same `playback_id`; repeating the same outcome is a no-op, while a conflicting
outcome returns 409. This makes ambiguous network retries safe.

## Local commands

Copy `.env.example` to `.env` and replace every placeholder secret. From this
directory:

```bash
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --no-proxy-headers
python -m app.worker.main
pytest
```

The API process does not create tables automatically. Deployments must run
`alembic upgrade head` as a one-shot migration step before starting API and
worker replicas.

Development-only UI fixtures can be added with:

```bash
APP_ENV=development python scripts/seed_dev.py
```

The fixture records are disabled and deliberately have no MinIO objects. The
script refuses to run in staging or production.

## Upload contract

1. Call `POST /api/admin/uploads/initiate` with a basename, byte length,
   content type, and optional SHA-256.
2. For `single`, PUT to `upload_url` with every returned required header.
3. For `multipart`, upload every returned part, retaining each response ETag.
4. Call `POST /api/admin/uploads/{job_id}/complete`. Multipart callers submit
   contiguous part numbers and ETags.
5. The worker validates object length, actual codec, duration, SHA-256,
   loudness and identity. Invalid audio cannot enter the playlist.

Every valid upload becomes `ready` after media and loudness validation. Acoustic
recognition may improve the artist and title, but an uncertain identity uses the
filename as the display title and never requires approval. Duplicate detection
is retained as internal metadata and never blocks playback. Tracks stay in the
library until the owner chooses Add to loop or Play now
(`AUTO_ADD_READY_TRACKS=false` by default).

Object keys use generated track IDs rather than untrusted filenames. Originals
are never overwritten or transcoded. Loudness correction is stored as a
true-peak-safe replay gain for playout; the continuous stream is encoded only
once downstream.

AcoustID requires `ACOUSTID_API_KEY` plus the `fpcalc` executable. AudD is used
when `AUDD_API_TOKEN` is present. Without credentials, or during a recognition
outage, valid audio still becomes playable with its filename-derived title.

## Operational notes

- Back up PostgreSQL and the MinIO bucket together.
- Use MinIO lifecycle rules to abort abandoned multipart uploads.
- Alert on `/health/ready`, stale public heartbeats, failed ingestion jobs and
  repeated gateway authentication failures.
- Keep API, worker and playout images pinned to reviewed versions.
- Rotate the playout token and object-storage credentials independently.
