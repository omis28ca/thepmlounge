#!/bin/sh
set -eu

required_vars="
STREAM_MODE
STREAM_OUTPUT_HOST
STREAM_OUTPUT_PORT
STREAM_OUTPUT_PROTOCOL
STREAM_OUTPUT_USER
STREAM_OUTPUT_PASSWORD
STREAM_OUTPUT_MOUNT
STREAM_BITRATE_KBPS
STUDIO_MIC_URL
STUDIO_PROGRAM_UDP_URL
"

for variable_name in $required_vars; do
  eval "variable_value=\${$variable_name:-}"
  if [ -z "$variable_value" ]; then
    echo "fatal: $variable_name is required" >&2
    exit 64
  fi
done

case "$STREAM_OUTPUT_PORT" in
  *[!0-9]*|"")
    echo "fatal: STREAM_OUTPUT_PORT must be numeric" >&2
    exit 64
    ;;
esac

if [ "$STREAM_OUTPUT_PORT" -lt 1 ] || [ "$STREAM_OUTPUT_PORT" -gt 65535 ]; then
  echo "fatal: STREAM_OUTPUT_PORT must be between 1 and 65535" >&2
  exit 64
fi

case "$STREAM_BITRATE_KBPS" in
  64|96|128|160|192|224|256|320) ;;
  *)
    echo "fatal: STREAM_BITRATE_KBPS must be one of 64, 96, 128, 160, 192, 224, 256, or 320" >&2
    exit 64
    ;;
esac

case "$STREAM_OUTPUT_PROTOCOL" in
  http|https) ;;
  *)
    echo "fatal: STREAM_OUTPUT_PROTOCOL must be http or https" >&2
    exit 64
    ;;
esac

case "$STREAM_OUTPUT_MOUNT" in
  /*) ;;
  *)
    echo "fatal: STREAM_OUTPUT_MOUNT must begin with /" >&2
    exit 64
    ;;
esac

# Keep the cue feed one-way and confined to MediaMTX on the private playout
# network. It is deliberately not a deployer-configurable external output.
if [ "$STUDIO_PROGRAM_UDP_URL" != "udp://mediamtx:10000?pkt_size=1316" ]; then
  echo "fatal: STUDIO_PROGRAM_UDP_URL must target the private MediaMTX cue input" >&2
  exit 78
fi

case "$STREAM_MODE" in
  development)
    if [ "$STREAM_OUTPUT_HOST" != "icecast-dev" ] || [ "$STREAM_OUTPUT_PROTOCOL" != "http" ]; then
      echo "fatal: development playout may only target the local icecast-dev service" >&2
      exit 78
    fi
    ;;
  production)
    if [ "${PRODUCTION_STREAM_CONFIRM:-}" != "BROADCAST_TO_RADIOCAST" ]; then
      echo "fatal: production output requires PRODUCTION_STREAM_CONFIRM=BROADCAST_TO_RADIOCAST" >&2
      exit 78
    fi
    if [ "$STREAM_OUTPUT_HOST" != "falcon.shoutca.st" ]; then
      echo "fatal: production output host is not the approved Radioca.st source host" >&2
      exit 78
    fi
    if [ "$STREAM_OUTPUT_MOUNT" != "/stream" ]; then
      echo "fatal: production output mount must remain /stream" >&2
      exit 78
    fi
    if [ "$STREAM_OUTPUT_PROTOCOL" = "http" ] &&
      [ "${ALLOW_PLAINTEXT_SOURCE:-}" != "RADIOCAST_REQUIRES_HTTP" ]; then
      echo "fatal: plaintext source output requires ALLOW_PLAINTEXT_SOURCE=RADIOCAST_REQUIRES_HTTP" >&2
      exit 78
    fi
    ;;
  *)
    echo "fatal: STREAM_MODE must be development or production" >&2
    exit 64
    ;;
esac

mkdir -p /run/zbm-playout

# The file-descriptor lock makes it impossible for development and production
# Liquidsoap services to source audio at the same time from this installation.
exec 9>/run/zbm-playout/output.lock
if ! flock -n 9; then
  echo "fatal: another Liquidsoap output owns the playout lock" >&2
  exit 75
fi

rm -f /run/zbm-playout/liquidsoap.sock
sed "s/__STREAM_BITRATE_KBPS__/$STREAM_BITRATE_KBPS/g" \
  /opt/zoom-radio/radio.liq.template >/tmp/radio.liq

exec liquidsoap /tmp/radio.liq
