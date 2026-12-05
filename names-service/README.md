# OpenFist Names

The name service behind "https with no warning, nothing to install" for every OpenFist install
(REQUIREMENTS.md 11l). Runs as a Cloudflare Worker on the `of.example.com` zone.

Each install registers once, gets `<id>.of.example.com`, points it at its own private LAN
address, and obtains a Let's Encrypt certificate for it through the ACME DNS challenge -- the
service only writes the `_acme-challenge` TXT record on the install's behalf. The private key
never leaves the install; the name resolves only inside that install's network.

What the service stores per install: a random id, a hash of its key, a private IPv4 address.

Deploy (service owner, once):

    cd names-service
    npx wrangler kv namespace create NAMES        # paste the id into wrangler.toml
    npx wrangler secret put CF_API_TOKEN          # Zone:Read + DNS:Edit for example.com
    npx wrangler deploy

## Run your own (11cv: nothing in OpenFist is tied to one person's domain)

The base domain is a Worker variable, not code: `BASE_DOMAIN`, `ZONE_NAME` and `ZONE_ID` in `wrangler.toml`
(copy `wrangler.toml.example`, fill in your zone, `npx wrangler deploy`). An install then opts in with
`OPENFIST_NAMES_SERVICE=https://names.<your base domain>` instead of `default`, and gets `<id>.<your base domain>`.
The project's public service stays the default for people who do not want to run one, the way a VPN vendor's
`*.ts.net` is -- opt-in, off until asked for.
