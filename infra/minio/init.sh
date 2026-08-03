#!/bin/sh
set -eu

: "${MINIO_ROOT_USER:?MINIO_ROOT_USER is required}"
: "${MINIO_ROOT_PASSWORD:?MINIO_ROOT_PASSWORD is required}"
: "${MINIO_APP_ACCESS_KEY:?MINIO_APP_ACCESS_KEY is required}"
: "${MINIO_APP_SECRET_KEY:?MINIO_APP_SECRET_KEY is required}"
: "${MINIO_CACHE_ACCESS_KEY:?MINIO_CACHE_ACCESS_KEY is required}"
: "${MINIO_CACHE_SECRET_KEY:?MINIO_CACHE_SECRET_KEY is required}"
: "${S3_BUCKET:?S3_BUCKET is required}"
: "${ADMIN_ORIGIN:?ADMIN_ORIGIN is required}"

until mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"; do
  sleep 2
done

mc mb --ignore-existing "local/$S3_BUCKET"
mc version enable "local/$S3_BUCKET"

# This image ships bash as /bin/sh with no sed/awk, so use bash's built-in
# pattern substitution instead of relying on external text-processing tools.
app_rw_json=$(cat /bootstrap/policies/app-rw.json)
printf '%s' "${app_rw_json//__BUCKET__/$S3_BUCKET}" >/tmp/app-rw.json
cache_ro_json=$(cat /bootstrap/policies/cache-ro.json)
printf '%s' "${cache_ro_json//__BUCKET__/$S3_BUCKET}" >/tmp/cache-ro.json
cors_xml=$(cat /bootstrap/cors.xml)
printf '%s' "${cors_xml//__ADMIN_ORIGIN__/$ADMIN_ORIGIN}" >/tmp/cors.xml

mc admin policy create local zbm-app-rw /tmp/app-rw.json
mc admin policy create local zbm-cache-ro /tmp/cache-ro.json

mc admin user add local "$MINIO_APP_ACCESS_KEY" "$MINIO_APP_SECRET_KEY" ||
  mc admin user enable local "$MINIO_APP_ACCESS_KEY"
mc admin user add local "$MINIO_CACHE_ACCESS_KEY" "$MINIO_CACHE_SECRET_KEY" ||
  mc admin user enable local "$MINIO_CACHE_ACCESS_KEY"

mc admin policy attach local zbm-app-rw --user "$MINIO_APP_ACCESS_KEY"
mc admin policy attach local zbm-cache-ro --user "$MINIO_CACHE_ACCESS_KEY"
mc anonymous set none "local/$S3_BUCKET"
# Best-effort: this build's bucket-level CORS API isn't implemented, and CORS
# is already enforced server-wide via the minio service's MINIO_API_CORS_ALLOW_ORIGIN.
mc cors set "local/$S3_BUCKET" /tmp/cors.xml || true

rm -f /tmp/app-rw.json /tmp/cache-ro.json /tmp/cors.xml
