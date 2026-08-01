FROM caddy:2.11.4-alpine

# Baking the policy into the image makes `docker compose up --build` recreate
# Caddy whenever its configuration changes. A bind-mounted Caddyfile can change
# on disk while the running process silently continues serving its old policy.
COPY Caddyfile /etc/caddy/Caddyfile
