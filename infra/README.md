# Infrastructure runbook

This stack is intended for one Linux host running Docker Engine with the
Compose plugin. Playout streams to a self-hosted Icecast service on this same
host; the public listener URL is `https://STREAM_DOMAIN/stream` (default
`https://stream.zoomblackmagic.com/stream`), which requires its own DNS record
pointing at this host so Caddy can obtain a TLS certificate for it.

No production stream starts with a normal `docker compose up`. Development and
production playout are separate opt-in profiles, and production additionally
requires an exact confirmation value.

## Host and DNS prerequisites

- A current Linux distribution, Docker Engine, the Compose plugin, and enough
  local SSD space for the rolling playout cache.
- Reliable outbound HTTPS, working DNS, synchronized system time, and TCP ports
  80, 443, and 8189 plus UDP port 8189 reachable from the internet. Port 8189 is
  the WebRTC media path for the browser microphone and private Studio monitor.
- TCP and UDP port 3478, plus UDP ports 49160-49200, reachable from the
  internet for the self-hosted TURN relay (`coturn`). STUN alone cannot
  traverse every NAT type the Studio's browser clients sit behind; without a
  reachable TURN relay, WebRTC sessions connect but time out with "deadline
  exceeded while waiting connection" and no audio ever flows.
- DNS records for the public, admin, and uploads hostnames pointing to the
  server.
- The Radioca.st source host, source port, username, password, and mount from
  the provider control panel. The public listener URL does not reveal the
  source port.

Caddy publishes HTTP/HTTPS. MediaMTX publishes only TCP/UDP 8189 for WebRTC ICE;
its signaling endpoint stays behind the API's own session check. PostgreSQL,
MinIO, the API, and playout services stay on private Docker networks. The
development Icecast port binds to `127.0.0.1` only. If the host is behind NAT,
set `MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS` to its **raw public IP** and forward
both 8189 protocols to the Docker host. Use the IP, not a hostname: Caddy
registers a Docker network alias for every domain this stack serves
(`PUBLIC_DOMAIN`, `ADMIN_DOMAIN`, and the rest), so any container on the same
network - including mediamtx - resolves those hostnames to Caddy's internal
address instead of the real public IP, which silently breaks every WebRTC
candidate mediamtx builds from it.

## Secrets and configuration

1. Copy `.env.example` to `.env`.
2. Replace every `REPLACE_WITH_...` value and the sample email/SMTP values.
3. Set the file mode to owner-only:

   ```bash
   chmod 600 .env
   ```

4. Generate unrelated, high-entropy values for every database, storage, and
   playout secret. Do not reuse the owner password. Unless a later step
   requires a specific encoding, `openssl rand -hex 32` produces a safe
   64-character value for each secret. In particular, `APP_DB_PASSWORD` is
   embedded in a connection URL and **must** contain only hexadecimal
   characters; URI delimiters, whitespace, quotes, percent signs, and dollar
   signs are not accepted. This avoids both URI parsing and Compose
   interpolation ambiguity. Generate `STUDIO_PUBLISH_TOKEN_SECRET` the same
   way. Set an unrelated random `STUDIO_READER_PASSWORD`; this authenticates
   only Liquidsoap's private RTSP connection to MediaMTX. Generate
   `TURN_SHARED_SECRET` the same way too; it must match on both the `api` and
   `coturn` sides, which it does automatically since both read the same
   `.env` value. Set `TURN_EXTERNAL_IP` to
   `<this host's public IP>/172.29.10.19` (the second half is coturn's fixed
   address on the `app` network from `docker-compose.yml` — don't change one
   without the other).
5. Set `JWT_SECRET` to `openssl rand -hex 32` as well; it signs the admin
   session cookie. Anyone who obtains it can forge a valid admin session
   without knowing the password, so treat it with the same care as the
   password hash itself.
6. Generate the owner password hash:

   ```bash
   pip install argon2-cffi  # or run this inside the api container/image
   python3 -c "
   import base64
   from argon2 import PasswordHasher
   phc = PasswordHasher().hash('YOUR_PASSWORD_HERE')
   print(base64.b64encode(phc.encode()).decode())
   "
   ```

   Put the printed value in `ADMIN_PASSWORD_HASH_B64`. There is no password
   reset flow - to change the password later, regenerate this hash and
   redeploy `api`.

Never commit `.env`, generated hashes, or source credentials. The launch
operator should also restrict access to Docker itself; users able to inspect
containers can read environment-provided secrets. Login is username and
password only, with no second factor and no lockout after repeated failed
attempts - this is a deliberately simple scheme. If that trade-off doesn't
fit your threat model, put this host behind a VPN or IP allowlist at the
network layer instead of relying on the admin login alone.

Before starting anything, validate interpolation and service structure:

```bash
docker compose config --quiet
```

## Base application startup

Build and start the public site, API, worker, database, and storage services:

```bash
docker compose up -d --build
./infra/attach-edge-shared.sh
docker compose ps
docker compose logs --tail=200 api ingestion-worker
```

This deployment runs no Caddy of its own - see the `networks` section at the
bottom of docker-compose.yml for why - so `infra/attach-edge-shared.sh` must
run after every `docker compose up` that (re)creates web, api, minio,
mediamtx, or icecast-production, or the zoomblackmagic.com station's Caddy
won't be able to reach this stack. It's safe to re-run any time.

After every deployment, verify that the protected Studio origin permits its own
microphone and output-device chooser:

```bash
curl -sSI "https://${ADMIN_DOMAIN}/admin" \
  | grep -i '^permissions-policy:'
```

The result must include both `microphone=(self)` and `speaker-selection=(self)`.
A result containing `microphone=()` blocks Chrome before it can display an
Allow/Block prompt. This policy is set by the zoomblackmagic.com station's
Caddy, not anything in this repo - validate and rebuild it there:
`cd /home/pmadmin/zoomblackmagic && docker compose build caddy && docker
compose up -d --force-recreate caddy`.

Then:

1. Open the admin hostname; it shows a username/password sign-in form.
   Sign in with `ADMIN_USERNAME` and the password you hashed into
   `ADMIN_PASSWORD_HASH_B64`.
2. Use Sign out, then verify that a new private-browser session cannot reach
   either the admin console or `/api/admin/*` (it should get a 401) without
   signing in again.
3. Upload a small MP3 batch and verify every valid song appears without review.
   Confirm an intentionally invalid file cannot enter the loop.

For a large initial import, add worker replicas only after observing CPU, disk,
network, MinIO, and database load:

```bash
docker compose up -d --scale ingestion-worker=3
```

The browser uploads at bounded concurrency. Each worker validates MP3 content,
measures loudness and true peak, fingerprints content, attempts configured
recognition, and makes every valid song available in the library. Recognition
and duplicate detection never require an operator decision. Songs enter
rotation only when the owner chooses Add to loop or Play now.

## Safe development-stream rehearsal

The development profile creates a loopback-only Icecast output and cannot
target Radioca.st:

```bash
docker compose --profile development-stream up -d --build
docker compose --profile development-stream ps
```

Listen through an SSH tunnel or from the server itself at
`http://127.0.0.1:${DEV_ICECAST_PORT}/stream`. Test:

- continuous looping through multiple complete cycles;
- drag-and-drop ordering;
- Add to loop, Remove, and Play now with a short fade;
- controller, Liquidsoap, API, and whole-host restarts;
- loss and recovery of the API or object store while cached fallback audio
  remains available;
- consistent perceived loudness and absence of clipping.
- microphone permission over the HTTPS admin hostname;
- automatic selection of the preferred microphone, plus clear fallback to the
  system default when it is absent;
- the configurable hotkey while the studio tab is focused;
- the private Hear live music monitor starts only after a click, follows the
  current song with low latency, and never includes the DJ's own microphone;
- the preferred headphone/output device is remembered when the browser supports
  output selection, with a clear system-default fallback otherwise;
- fast music ducking under speech and a smooth return to the exact prior level;
- a brief network interruption shows RECONNECTING without another microphone
  permission prompt, returns music to full volume during recovery, and restores
  the prior live/ready microphone state after media resumes;
- the monitor does not show LISTENING until inbound RTP audio bytes arrive, and
  automatically reconnects if those bytes stop;
- music returning automatically after unplugging the mic, closing the tab,
  stopping network access, or allowing the session lease to expire.

Use headphones for announcements so the microphone does not capture the cue.
The public player is delayed and must not be used as a live cue; use the Studio's
private Hear live music monitor. That mix-minus feed contains the post-duck music
bed but not the DJ's own microphone, avoiding delayed voice feedback. A mic level
meter is provided, but the operator does not need to preview or approve audio
before broadcast.

If either Studio direction repeatedly reconnects while the public Icecast player
continues normally, treat it as a WebRTC transport problem. Confirm that the
host firewall, cloud firewall, and any upstream router all pass both TCP and UDP
8189 to the Docker host and that `MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS` resolves to
that host. Caddy carries only the HTTPS signaling path; the encrypted WebRTC
media packets use port 8189 directly.

If `MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS` is set to any hostname this stack
serves rather than a raw IP, verify it doesn't actually resolve to Caddy from
inside the Docker network - that misconfiguration lets mediamtx start and
sessions connect, but every one times out with "deadline exceeded while
waiting connection" and coturn (if in use) logs `A peer IP <address> denied`
for Caddy's internal address, since it's correctly refusing to relay to it:

```bash
docker run --rm --network zoom-black-magic_app alpine:3.24.0 \
  sh -c 'getent hosts '"$MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS"
```

If that prints Caddy's `app` network address (`172.29.10.2` by default)
instead of the real public IP, switch `MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS` to
the raw public IP and recreate `mediamtx`.

If sessions connect but the browser reports "ICE failed, add a TURN server"
(Firefox) or every session in `docker compose logs mediamtx` ends with
`deadline exceeded while waiting connection`, STUN alone isn't enough for
that client's network (commonly symmetric or carrier-grade NAT) and the
`coturn` relay isn't reachable. Confirm `coturn` is running and healthy, and
that port 3478 (TCP+UDP) and 49160-49200/UDP are actually forwarded, not just
8189 — a firewall change that only opened 8189 will fix the DJ mic/monitor
for clients behind simple NAT but not for clients that need the TURN relay.

Stop the rehearsal profile before production:

```bash
docker compose --profile development-stream stop \
  playout-controller-dev liquidsoap-dev icecast-dev
```

## Production cutover

The public stream moves from any prior third-party provider to this host's own
Icecast service, so the public listener URL changes to
`https://STREAM_DOMAIN/stream`. Update any station directory listings, embeds,
or bookmarks that pointed at the old URL — it stops working once the old
provider connection is torn down. Immediately before the scheduled cutover:

1. Confirm backups and the restore rehearsal.
2. Set `STREAM_DOMAIN` and create its DNS record pointing at this host. Set
   real values for `ICECAST_SOURCE_PASSWORD`, `ICECAST_RELAY_PASSWORD`, and
   `ICECAST_ADMIN_PASSWORD`.
3. If a prior source (e.g. SAM Broadcaster) is still feeding a third-party
   provider, stop it and verify it has disconnected before retiring that
   provider account.
4. Set this exact, case-sensitive value:

   ```dotenv
   PRODUCTION_STREAM_CONFIRM=BROADCAST_TO_ICECAST
   ```

5. Start only the production profile:

   ```bash
   docker compose --profile production-stream up -d --build
   docker compose --profile production-stream ps
   docker compose logs --tail=200 icecast-production liquidsoap-production \
      playout-controller-production mediamtx
   ```

6. Verify the new public stream URL from a separate network, then verify
   the public web player, metadata, Add to loop, and one controlled Play Now.
7. On the authenticated admin hostname, start Hear live music with headphones.
   Confirm the cue follows playout and ducking, contains no delayed microphone,
   and stopping/restarting MediaMTX does not interrupt the public MP3 output.

The Liquidsoap entrypoint validates the approved icecast-production host,
mount, and production confirmation. A shared file lock also prevents the
development and production Liquidsoap services from owning the output at the
same time. Icecast's own `/admin` web UI is blocked at Caddy for
`STREAM_DOMAIN`; manage it with `docker compose exec` or its admin port
directly on the host if ever needed.

To roll back, stop the production controller and Liquidsoap before reconnecting
the prior source:

```bash
docker compose --profile production-stream stop \
  playout-controller-production liquidsoap-production
```

## Backups and routine operations

Back up and restore-test all of the following:

- the `zbm_radio` PostgreSQL database;
- the MinIO media bucket and its version history;
- the `.env` file through a secure secrets backup process - `JWT_SECRET` and
  `ADMIN_PASSWORD_HASH_B64` are the entire admin credential; losing them
  without a backup means resetting the password by generating a new hash;
- the playout cache only if fast warm recovery is important (the media bucket
  remains authoritative).

Monitor container health, ingestion failures, free disk space, database and
MinIO growth, certificate renewal, controller heartbeat, and external stream
availability. Since there's no login-attempt lockout, also consider watching
`api` logs for repeated `401` responses on `/api/admin/login` as a sign of
brute-forcing. Periodically abort abandoned multipart uploads in MinIO and
rehearse restoring onto a clean host.
