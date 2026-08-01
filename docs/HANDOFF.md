# Deployment handoff

The application is prepared for a Linux host with Docker Compose. No live
system, DNS record, Radioca.st source session or existing SAM Broadcaster
installation has been changed from this workspace.

## Information the deployer must supply

- DNS control for the public, admin, auth and upload hostnames
- a working SMTP account for MFA enrollment notifications
- the exact Radioca.st source port, protocol, username and source password;
  verify TLS support and prefer HTTPS; keep the source host set to
  `falcon.shoutca.st` (the public listener host is not a source endpoint)
- an owner username, display name and email
- one newly generated owner password hash
- random database, MinIO, session, OIDC and playout secrets
- unrelated Live Studio publisher-token and internal MediaMTX reader secrets
- optional AcoustID and AudD credentials
- backup destinations for PostgreSQL, MinIO and authentication material

Use `.env.example` and `infra/README.md` as the authoritative setup checklist.
Never copy secrets into the repository.

## Safe migration order

1. Keep SAM Broadcaster connected to the live mount.
2. Start the base stack and complete database migrations.
3. Sign in through the admin hostname, enroll two independent second-factor
   methods, and verify logout and recovery. Confirm the admin response's
   `Permissions-Policy` contains both `microphone=(self)` and
   `speaker-selection=(self)` before testing the Studio.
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
8. Back up PostgreSQL, MinIO and authentication state, then perform a restore
   rehearsal.
9. Schedule a short cutover window. Stop SAM's source connection first.
10. Start only the guarded `production-stream` profile and verify the unchanged
    public URL from an external network. Confirm the provider stats URL reports
    `STREAMSTATUS=1`; the public API intentionally remains offline otherwise.

## Rollback

If production verification fails, stop the production stream profile before
reconnecting SAM. Do not let two automation systems compete for the same
source mount. PostgreSQL and MinIO do not need to be discarded during a
rollback; they can remain available for diagnosis and a later cutover.

## Private repository

The reviewed source is maintained in the owner's private GitHub repository.
Deployment credentials and generated secrets must remain outside version
control.
