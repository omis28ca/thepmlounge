#!/bin/sh
# Connects this stack's web/api/minio/mediamtx/icecast-production containers
# to the radio_edge_shared network with ONLY their pmlounge-* alias, so the
# zoomblackmagic.com station's Caddy can reach them.
#
# This is deliberately NOT done via docker-compose.yml's own `networks:` -
# Compose always adds a service's plain name ("web", "api", "minio", ...) as
# an extra DNS alias on every network it joins, and there's no way to turn
# that off. Since the other station's services use those exact same plain
# names, attaching via Compose made Docker's embedded DNS resolve "api"/
# "web"/etc. ambiguously across both stacks - which took down the other
# station's admin login. Connecting with plain `docker network connect
# --alias` instead only registers the alias actually passed on the command
# line, with no automatic plain-name registration.
#
# Run this after every `docker compose up` (including --force-recreate on
# any of the five services below); it's safe to re-run.
set -eu

NETWORK=radio_edge_shared

attach() {
  container="$1"
  alias="$2"
  if docker network inspect "$NETWORK" --format '{{range .Containers}}{{.Name}} {{end}}' \
      | tr ' ' '\n' | grep -qx "$container"; then
    echo "$container already connected to $NETWORK, skipping"
    return
  fi
  docker network connect --alias "$alias" "$NETWORK" "$container"
  echo "connected $container to $NETWORK as $alias"
}

attach thepmlounge-web-1 pmlounge-web
attach thepmlounge-api-1 pmlounge-api
attach thepmlounge-minio-1 pmlounge-minio
attach thepmlounge-mediamtx-1 pmlounge-mediamtx
attach thepmlounge-icecast-production-1 pmlounge-icecast
