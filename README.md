# Zoom Black Magic

A self-hosted radio automation system for Zoom Black Magic. The repository
contains the public station website, private owner console, media-ingestion API,
audio-analysis workers, persistent playlist, and the
Liquidsoap playout layer that feeds the existing Radioca.st stream.

## Product boundaries

- The public player keeps the existing Radioca.st MP3 stream address.
- The private console gives the owner two library actions: Add to loop and Play
  now. The active loop supports drag ordering and removal.
- The browser Live Studio keeps the microphone control, current song, next song,
  library, and loop in one protected screen. A single toggle or configurable
  hotkey ducks the music under live announcements.
- Valid MP3s become playable after automatic loudness analysis even when artist
  and title recognition is uncertain.
- Originals remain private in S3-compatible MinIO storage.
- PostgreSQL is the source of truth for track metadata and playback state.
- Liquidsoap is the only component that receives production source credentials.
- Production authentication is enforced at the reverse-proxy boundary with one
  owner account and mandatory MFA.
- The preferred microphone and hotkey are remembered for the owner, with a safe
  system-default fallback if that microphone is disconnected.

## Local web preview

Requirements: Node.js 22.13 or newer.

```bash
npm ci
npm run dev
```

The web interface uses demonstration tracks only in development when the API is
unavailable. Production never falls back to fictional station data.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete system and
data flow.

## Complete Docker environment

Copy `.env.example` to `.env`, replace development-only values, then follow
[`infra/README.md`](infra/README.md). Production streaming is intentionally an
opt-in Docker profile so an ordinary local startup cannot connect to the live
Radioca.st mount.

The launch sequence and rollback boundary are in
[`docs/HANDOFF.md`](docs/HANDOFF.md).

## Validation

```bash
npm test
```

Backend tests and migration commands are documented in
[`services/api/README.md`](services/api/README.md).

## Secrets

Never commit `.env`, Radioca.st credentials, MinIO root credentials, recognition
API keys, MFA data, OIDC signing keys, or production owner records. The
repository includes examples and secret-file placeholders only.
