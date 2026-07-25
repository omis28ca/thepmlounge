#!/bin/sh
set -eu
umask 077

: "${ADMIN_PASSWORD_HASH_B64:?ADMIN_PASSWORD_HASH_B64 is required}"
: "${OIDC_CLIENT_SECRET_DIGEST_B64:?OIDC_CLIENT_SECRET_DIGEST_B64 is required}"
: "${AUTHELIA_OIDC_PRIVATE_KEY_B64:?AUTHELIA_OIDC_PRIVATE_KEY_B64 is required}"
: "${ADMIN_USERNAME:?ADMIN_USERNAME is required}"
: "${ADMIN_DISPLAY_NAME:?ADMIN_DISPLAY_NAME is required}"
: "${ADMIN_EMAIL:?ADMIN_EMAIL is required}"

case "$ADMIN_USERNAME" in
  *[!A-Za-z0-9._-]*)
    echo "fatal: ADMIN_USERNAME may contain only letters, digits, dot, underscore, and hyphen" >&2
    exit 64
    ;;
esac

case "$ADMIN_DISPLAY_NAME" in
  *[!A-Za-z0-9._\ -]*)
    echo "fatal: ADMIN_DISPLAY_NAME may contain only letters, digits, spaces, dot, underscore, and hyphen" >&2
    exit 64
    ;;
esac

case "$ADMIN_EMAIL" in
  *[!A-Za-z0-9@._+-]*)
    echo "fatal: ADMIN_EMAIL contains unsupported characters" >&2
    exit 64
    ;;
esac

mkdir -p /runtime

decode_secret() {
  encoded="$1"
  destination="$2"
  temporary="${destination}.tmp"
  printf '%s' "$encoded" | base64 -d >"$temporary"
  test -s "$temporary"
  mv "$temporary" "$destination"
}

decode_secret "$ADMIN_PASSWORD_HASH_B64" /runtime/admin-password-hash
decode_secret "$OIDC_CLIENT_SECRET_DIGEST_B64" /runtime/oidc-client-secret-digest
decode_secret "$AUTHELIA_OIDC_PRIVATE_KEY_B64" /runtime/oidc-private-key.pem

admin_password_hash="$(tr -d '\r\n' </runtime/admin-password-hash)"
case "$admin_password_hash" in
  '$argon2id$'*) ;;
  *)
    echo "fatal: decoded administrator password must be an Argon2id PHC hash" >&2
    exit 65
    ;;
esac

case "$admin_password_hash" in
  *"'"*)
    echo "fatal: decoded administrator password hash contains an invalid character" >&2
    exit 65
    ;;
esac

{
  printf 'users:\n'
  printf '  %s:\n' "$ADMIN_USERNAME"
  printf "    displayname: '%s'\n" "$ADMIN_DISPLAY_NAME"
  printf "    password: '%s'\n" "$admin_password_hash"
  printf "    email: '%s'\n" "$ADMIN_EMAIL"
  printf '    groups:\n'
  printf '      - zbm-admin\n'
  printf '    disabled: false\n'
} >/runtime/users_database.yml

chmod 0400 /runtime/admin-password-hash
chmod 0400 /runtime/oidc-client-secret-digest
chmod 0400 /runtime/oidc-private-key.pem
chmod 0400 /runtime/users_database.yml
chown -R 1000:1000 /runtime
