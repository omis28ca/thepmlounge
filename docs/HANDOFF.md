# Deployment handoff

The application is prepared for a Linux host with Docker Compose. No live
system, DNS record, or existing SAM Broadcaster installation has been changed
from this workspace. Playout streams to a self-hosted Icecast service on the
same host rather than a third-party provider.

## Information the deployer must supply

- DNS control for the public, admin, upload and stream hostnames
- an owner username, display name and email
- one newly generated owner password hash (`ADMIN_PASSWORD_HASH_B64`) and a
  random `JWT_SECRET` for the admin session cookie - login is username and
  password only, with no second factor and no attempt lockout
- random database, MinIO, playout and Icecast source/admin secrets
- unrelated Live Studio publisher-token and internal MediaMTX reader secrets
- a random TURN shared secret, and this host's public IP for the self-hosted
  TURN relay that lets the Studio microphone and monitor work through NAT
  types STUN alone can't traverse (see `TURN_SHARED_SECRET` and
  `TURN_EXTERNAL_IP` in `.env.example`)
- optional AcoustID and AudD credentials
- backup destinations for PostgreSQL, MinIO, and the `.env` secrets file

Use `.env.example` and `infra/README.md` as the authoritative setup checklist.
Never copy secrets into the repository. For changes to an already-running
deployment, use [`docs/DEPLOYMENT.md`](DEPLOYMENT.md) instead of improvising
a redeploy — it covers per-service risk, required pre-deploy tests, and a
network-configuration invariant that a host reboot depends on.

## Safe migration order

1. Keep SAM Broadcaster connected to the live mount.
2. Start the base stack and complete database migrations.
3. Sign in through the admin hostname's username/password form and verify
   Sign out actually ends the session (a subsequent request gets a 401).
   Confirm the admin response's `Permissions-Policy` contains both
   `microphone=(self)` and `speaker-selection=(self)` before testing the
   Studio.
4. Upload a small representative batch, including two identical files and one
   intentionally invalid file. Confirm every valid song appears in the library
   without a review step and the invalid file cannot enter the loop.
5. Confirm Add to loop appends a song, Play now moves it to the first position
   and interrupts with a short fade, drag ordering persists, and Remove takes a
   song out of rotation.
6. Scale ingestion workers for the main library import and monitor disk,
   object storage, CPU and failed jobs.
7. Start the `development-stream` profile and listen to the local Icecast
   mount. Test looping, restart recovery, Play now, normalization, the rolling
   cache, and one browser-microphone announcement. Confirm the preferred mic,
   hotkey, level meter, private headphone cue, ducking, restoration, and
   unplug/closed-tab fail-safe. Confirm the cue excludes the DJ microphone and
   that a cue/MediaMTX failure does not interrupt the public output.
8. Back up PostgreSQL, MinIO and the `.env` secrets file, then perform a
   restore rehearsal.
9. Schedule a short cutover window. Stop SAM's source connection first.
10. Start only the guarded `production-stream` profile and verify the new
    `https://STREAM_DOMAIN/stream` URL from an external network. Confirm
    `https://STREAM_DOMAIN/status-json.xsl` lists an active source; the public
    API intentionally remains offline otherwise.

## Rollback

If production verification fails, stop the production stream profile before
reconnecting SAM. Do not let two automation systems compete for the same
source mount. PostgreSQL and MinIO do not need to be discarded during a
rollback; they can remain available for diagnosis and a later cutover.

## Private repository

The reviewed source is maintained in the owner's private GitHub repository.
Deployment credentials and generated secrets must remain outside version
control.
