#!/bin/sh
set -eu
umask 027

mkdir -p \
  /var/lib/zoom-radio/cache \
  /var/lib/zoom-radio/playlists \
  /run/zbm-playout

if [ ! -f /var/lib/zoom-radio/cache/index.json ]; then
  printf '%s\n' '{"version":1,"tracks":{}}' >/var/lib/zoom-radio/cache/index.json
fi

if [ ! -f /var/lib/zoom-radio/playlists/cache-fallback.m3u ]; then
  printf '%s\n' '#EXTM3U' >/var/lib/zoom-radio/playlists/cache-fallback.m3u
fi

chown -R 10001:10001 /var/lib/zoom-radio /run/zbm-playout
chmod 0750 /var/lib/zoom-radio /var/lib/zoom-radio/cache /var/lib/zoom-radio/playlists
chmod 0770 /run/zbm-playout
chmod 0640 /var/lib/zoom-radio/cache/index.json
chmod 0640 /var/lib/zoom-radio/playlists/cache-fallback.m3u
