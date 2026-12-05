# OpenFist TLS front: Caddy plus the DNS-challenge modules that let it obtain a PUBLICLY trusted
# certificate for a name the user owns without opening a port (REQUIREMENTS.md 11k). Both stages
# are pinned; an unpinned base is an unreviewed upgrade on every rebuild.
FROM caddy:2.10.0-builder-alpine AS builder
RUN xcaddy build v2.10.0 \
    --with github.com/caddy-dns/porkbun \
    --with github.com/caddy-dns/cloudflare \
    --with github.com/caddy-dns/acmedns

FROM caddy:2.10.0-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
