# Deployment handoff

The application is prepared for a Linux host with Docker Compose. No live
system, DNS record, Radioca.st source session or existing SAM Broadcaster
installation has been changed from this workspace.

## Information the deployer must supply

- DNS control for the public, admin, auth and upload hostnames
- a working SMTP account for MFA enrollment notifications
- the exact Radioca.st source port, protocol, username and source password;
  verify TLS support and prefer HTTPS
- an owner username, display name and email
- one newly generated owner password hash
- random database, MinIO, session, OIDC and playout secrets
- optional AcoustID and AudD credentials
- backup destinations for PostgreSQL, MinIO and authentication material

Use `.env.example` and `infra/README.md` as the authoritative setup checklist.
Never copy secrets into the repository.

## Safe migration order

1. Keep SAM Broadcaster connected to the live mount.
2. Start the base stack and complete database migrations.
3. Sign in through the admin hostname, enroll two independent second-factor
   methods, and verify logout and recovery.
4. Upload a small representative batch. Verify successful, duplicate, failed
   and needs-review outcomes. Include two identical files in a concurrent batch
   and confirm that only one enters rotation automatically.
5. Correct review metadata and confirm ready tracks enter the loop.
6. Scale ingestion workers for the main library import and monitor disk,
   object storage, CPU and failed jobs.
7. Start the `development-stream` profile and listen to the local Icecast
   mount. Test looping, restart recovery, Play Next, Play Now, normalization and
   the rolling cache.
8. Back up PostgreSQL, MinIO and authentication state, then perform a restore
   rehearsal.
9. Schedule a short cutover window. Stop SAM's source connection first.
10. Start only the guarded `production-stream` profile and verify the unchanged
    public URL from an external network.

## Rollback

If production verification fails, stop the production stream profile before
reconnecting SAM. Do not let two automation systems compete for the same
source mount. PostgreSQL and MinIO do not need to be discarded during a
rollback; they can remain available for diagnosis and a later cutover.

## Private repository

Repository initialization and the private remote are intentionally deferred.
When the owner is ready, initialize this directory, review ignored files,
confirm that no `.env` or generated secret is staged, create the private remote,
and push the first reviewed commit.
