# Deployment runbook

This is the step-by-step procedure for shipping a change to an
**already-running** production host. For first-time setup, use
[`infra/README.md`](../infra/README.md) instead; this document assumes the
base stack, `production-stream` profile, and DNS are already live.

All commands run from the repository root on the Docker host, with `.env`
already populated.

## 0. Before you touch anything

```bash
git status --short          # working tree must be clean
git pull origin main
docker compose config --quiet   # fails fast on bad interpolation/syntax
```

Know which services your change touches. They fall into three risk tiers:

| Tier | Services | Listener impact of a redeploy |
| --- | --- | --- |
| Low | `web`, `api`, `ingestion-worker` | None to the public stream. Admin console has a few seconds of downtime. |
| Medium | `caddy`, `mediamtx`, `coturn` | Studio WebRTC (mic/monitor) briefly drops; public site/stream unaffected unless it's `caddy`. |
| High | `icecast-production`, `liquidsoap-production`, `playout-controller-production` | The live Icecast mount reconnects — a real, audible gap for listeners. |

Only recreate the containers your change actually touches. `docker compose up
-d --build` with no service arguments will recreate *everything* that
changed, including services you didn't mean to touch — always pass explicit
service names for a targeted deploy.

## 1. Test before you build

Don't rely on `docker compose build` succeeding as your test signal — it only
proves the image compiles, not that the code works.

**Frontend (`web`) and anything under `app/`:**

```bash
docker compose build web
docker run --rm --entrypoint sh zoom-black-magic-web:latest -c 'npm test'
```

This runs the full `npm test` (`vinext build` + the Node test runner) inside
a fresh image built from current source — the *running* `web` container is
not a reliable place to test from, since it's whatever was last deployed, not
current `HEAD`.

**Backend (`api`) and anything under `services/api/`:**

```bash
docker compose build api
docker run --rm --user root -e PYTHONPATH=/srv/api \
  -v "$(pwd)/services/api:/srv/api" -w /srv/api --entrypoint sh \
  zoom-black-magic-api:latest \
  -c 'pip install --no-cache-dir -r requirements-dev.txt -q && pytest -q'
```

The production image doesn't ship `pytest` or dev dependencies, so this
installs them into a throwaway container bind-mounted to the host source —
nothing here touches the running `api` container. `PYTHONPATH=/srv/api` is
required or `tests/conftest.py`'s `from app.db import Base` fails with
`ModuleNotFoundError`.

**Liquidsoap script (`playout/liquidsoap/radio.liq.template`):**

There's no automated test suite for the `.liq` script — type-check it before
every deploy, since a bad script only fails at container start, after the
live source has already disconnected:

```bash
docker compose --profile production-stream build liquidsoap-production
docker run --rm --entrypoint sh \
  -e STREAM_OUTPUT_HOST=icecast-production -e STREAM_OUTPUT_PORT=8000 \
  -e STREAM_OUTPUT_PROTOCOL=http -e STREAM_OUTPUT_USER=source \
  -e STREAM_OUTPUT_PASSWORD=test -e STREAM_OUTPUT_MOUNT=/stream \
  -e STATION_NAME=Test -e STATION_GENRE=Test -e STATION_DESCRIPTION=Test \
  -e STATION_URL=https://example.test -e CROSSFADE_SECONDS=4 \
  -e STUDIO_MIC_URL=rtsp://reader:pw@mediamtx:8554/studio-mic \
  -e STUDIO_PROGRAM_UDP_URL='udp://mediamtx:10000?pkt_size=1316' \
  zoom-black-magic-liquidsoap-production:latest \
  -c 'sed "s/__STREAM_BITRATE_KBPS__/192/g" /opt/zoom-radio/radio.liq.template > /tmp/radio.liq && liquidsoap --check /tmp/radio.liq; echo "EXIT=$?"'
```

`EXIT=0` with no output means it type-checks cleanly. The env values above
are throwaway placeholders satisfying the script's `environment.get(...)`
calls — they don't need to be real credentials for a `--check`-only run.

## 2. Deploy

Low- and medium-tier services:

```bash
docker compose up -d <service> [<service> ...]
```

High-tier (`production-stream` profile) services need the profile flag:

```bash
docker compose --profile production-stream up -d <service> [<service> ...]
```

Recreate the smallest set that satisfies your change. If you only touched
`liquidsoap-production`, redeploy only `liquidsoap-production` — don't also
recreate `icecast-production` or `playout-controller-production` unless they
changed too, since each additional high-tier recreate is another audible
interruption for listeners.

## 3. Verify

Every deploy, regardless of tier:

```bash
docker inspect <service>-1 --format \
  'RestartCount={{.RestartCount}} Status={{.State.Status}} Health={{.State.Health.Status}}'
```

`RestartCount` should be `0` right after a deploy. If it's climbing, the
container is crash-looping — check `docker logs --tail 100 <service>-1`
immediately; don't assume a `healthy` status a few seconds in means it'll
stay that way (see the Liquidsoap crash note below — one real incident here
took over 50 seconds to actually crash after looking stable).

Site and stream, after any deploy that could plausibly affect them:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' --max-time 10 https://zoomblackmagic.com
curl -sS -o /dev/null -w '%{http_code}\n' --max-time 10 https://admin.zoomblackmagic.com
curl -sS --max-time 5 -o /dev/null -w '%{http_code}\n' https://stream.zoomblackmagic.com/stream
```

`stream.zoomblackmagic.com/stream` will report `curl: (28) Operation timed
out` after `--max-time` even when everything's healthy — it's an infinite
radio stream, not a request with a natural end. A `200` status code printed
before that timeout is success; don't treat the timeout itself as a failure.

After a `liquidsoap-production` deploy specifically, confirm the studio mic
and monitor actually work end to end (a clean build and a healthy container
do **not** prove the audio path works — see the incident notes below):

```bash
docker logs --since 5m zoom-black-magic-mediamtx-1 2>&1 | grep -iE "webrtc|publish" | grep -v "no stream is available"
```

Look for `is publishing to path 'studio-mic'` (not just `peer connection
established`) during an actual mic test, and for the WHEP side, `is reading
from path 'studio-program'`.

## 4. The static-IP invariant

Every container on the `app` (`172.29.10.0/24`) and `playout`
(`172.29.30.0/24`) networks **must** have an explicit `ipv4_address` in
`docker-compose.yml`. This isn't a style preference — it's load-bearing.

On a host reboot, Docker's daemon restores every container in parallel with
no ordering guarantee. If even one container on a shared subnet is left on
dynamic IP allocation, it can race a statically-pinned container (like
`caddy` at `172.29.10.2` or `mediamtx` at `172.29.30.2`) for that exact
address and win, permanently stranding the pinned container in a crashed
state — one that `restart: unless-stopped` does **not** recover from, because
the failure happens inside Docker's own restore routine, before the
container ever reaches a state the restart-policy machinery monitors. This
took down the whole site for 16 hours before it was diagnosed (see git log
around commit `6415423`).

**When adding a new service to the `app` or `playout` network**, assign it
the next unused address explicitly:

```bash
grep -n "ipv4_address" docker-compose.yml | sort -t. -k4 -n
```

Current allocation (`app` = `172.29.10.0/24`, `playout` = `172.29.30.0/24`):

| IP | Service |
| --- | --- |
| `172.29.10.2` | caddy |
| `172.29.10.3` | api |
| `172.29.10.10` | web |
| `172.29.10.11` | minio |
| `172.29.10.14` | mediamtx |
| `172.29.10.15` | playout-controller-dev |
| `172.29.10.16` | playout-controller-production |
| `172.29.10.17` | icecast-production |
| `172.29.10.18` | ingestion-worker |
| `172.29.10.19` | coturn |
| `172.29.30.2` | mediamtx |
| `172.29.30.3` | icecast-production |
| `172.29.30.4` | playout-controller-production |
| `172.29.30.5` | liquidsoap-production |
| `172.29.30.10` | icecast-dev |
| `172.29.30.11` | liquidsoap-dev |
| `172.29.30.12` | playout-controller-dev |

Never leave a new service on bare `- app` / `- playout` list-form network
entries (dynamic allocation) if anything else on that subnet is statically
pinned. `docker compose config --quiet` will not catch this for you — it's
only checked at actual restore time, i.e. the next reboot.

## 5. Known limitations (as of `c3f4bef`)

`studio_mic`'s processing chain in `radio.liq.template` deliberately omits
two operators that are otherwise standard for a voice path:

- **`gate()`** (noise gating) — every production crash traced back to an
  identical recursive `Gate.gate#generate_frame` → `frame_position` loop
  ending in `Stack_overflow`, fatal to the entire Liquidsoap process, not
  just the mic. Confirmed across five separate crashes.
- **`filter.rc()`** (an 80Hz highpass) — silently reduced real, speech-level
  input to near-total silence by the time it reached the mix, confirmed by
  tapping the signal immediately before and after it.

Both appear specifically triggered by `studio_mic` being a fallible source
that flaps ready/not-ready constantly (idle RTSP 404s between live
sessions). Re-adding either requires first confirming it's safe against that
specific flapping pattern — not just that it type-checks or works in a
steady-state test. See the inline comments in `radio.liq.template` for the
exact evidence trail.

## 6. Rollback

```bash
git log --oneline -5 -- <path that changed>
git revert <bad-commit>          # or: git checkout <good-commit> -- <path>
```

Then rebuild and redeploy exactly as in steps 1–2 for whichever services the
reverted paths affect. There is no "undo" at the container level beyond
this — redeploying an older image is the rollback.

## 7. Quick troubleshooting reference

| Symptom | Check |
| --- | --- |
| Site/admin down after a host reboot | `docker ps -a`, look for `Exited` containers with `RestartCount=0`; check `docker inspect <name> --format '{{.State.Error}}'` for `Address already in use` — see §4 |
| WebRTC mic/monitor times out (`deadline exceeded while waiting connection`) | `docker logs zoom-black-magic-mediamtx-1 \| grep -i webrtc`; if every session ends this way, check the browser has STUN/TURN configured (`app/lib/whip-publisher.ts`, `app/lib/whep-receiver.ts`) and that `coturn` is running (`docker inspect zoom-black-magic-coturn-1`). Also check `docker logs zoom-black-magic-coturn-1` for `A peer IP <address> denied` — if that address is Caddy's `app`-network IP, `MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS` is set to a hostname Caddy has claimed as a network alias (any `*_DOMAIN` this stack serves), so mediamtx resolves it internally instead of to the real public IP; switch it to the raw public IP and recreate `mediamtx` (see `infra/README.md`) |
| Ducking works but no voice on stream | Don't assume — tap the signal. Add a temporary `output.file(fallible=true, flush=true, %wav, "/run/zbm-playout/<name>.wav", <source>)` at a point in the chain, redeploy, capture a real test, `docker cp` it out, and inspect actual sample levels (peak/RMS) rather than guessing from log lines. Remove the tap once done — it writes to the `playout_runtime` volume, which persists across restarts. |
| Liquidsoap crash-loops after a change | `docker logs <container> \| grep -B2 -A80 "Fatal error"` — the *first* `Called from` line closest to the fatal error names the actual operator; don't stop at the first plausible suspect without seeing this |
| Unsure if a `liquidsoap-production` container is actually stable | Don't trust a clean 10–20 second check. Use `Monitor` (or `docker logs -f`) to watch continuously; the confirmed crash class in this codebase has taken up to ~57 seconds to appear after a container reports `healthy` |
