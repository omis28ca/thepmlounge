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

sed "s/__BUCKET__/$S3_BUCKET/g" /bootstrap/policies/app-rw.json >/tmp/app-rw.json
sed "s/__BUCKET__/$S3_BUCKET/g" /bootstrap/policies/cache-ro.json >/tmp/cache-ro.json
sed "s|__ADMIN_ORIGIN__|$ADMIN_ORIGIN|g" /bootstrap/cors.xml >/tmp/cors.xml

mc admin policy create local zbm-app-rw /tmp/app-rw.json
mc admin policy create local zbm-cache-ro /tmp/cache-ro.json

mc admin user add local "$MINIO_APP_ACCESS_KEY" "$MINIO_APP_SECRET_KEY" ||
  mc admin user enable local "$MINIO_APP_ACCESS_KEY"
mc admin user add local "$MINIO_CACHE_ACCESS_KEY" "$MINIO_CACHE_SECRET_KEY" ||
  mc admin user enable local "$MINIO_CACHE_ACCESS_KEY"

mc admin policy attach local zbm-app-rw --user "$MINIO_APP_ACCESS_KEY"
mc admin policy attach local zbm-cache-ro --user "$MINIO_CACHE_ACCESS_KEY"
mc anonymous set none "local/$S3_BUCKET"
mc cors set "local/$S3_BUCKET" /tmp/cors.xml

rm -f /tmp/app-rw.json /tmp/cache-ro.json /tmp/cors.xml
