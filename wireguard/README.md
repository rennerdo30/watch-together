# WireGuard Exit Sidecars

This directory builds the userspace WireGuard exit container (`wireproxy`) used
by Watch Together to route YouTube requests through regional VPN exits without
requiring `CAP_NET_ADMIN`, `/dev/net/tun`, or root privileges.

## Adding server exits (DE & JP)

Place your standard WireGuard `.conf` files here (gitignored, mode `0600`):

- `wireguard/de.conf` — Germany exit (`wg-exit-de`)
- `wireguard/jp.conf` — Japan exit (`wg-exit-jp`)

On the production host (`/opt/watch-together/wireguard/`):

```bash
ssh <host> "mkdir -p /opt/watch-together/wireguard && chmod 700 /opt/watch-together/wireguard"
scp wireguard/de.conf wireguard/jp.conf <host>:/opt/watch-together/wireguard/
ssh <host> "chmod 600 /opt/watch-together/wireguard/*.conf"
```

Then enable `YOUTUBE_VPN_ENABLED=true` in `.env` and deploy with
`./deploy/deploy.sh`. Real `*.conf` files (other than `example.conf`) are
gitignored and excluded from `deploy/sync.sh` so secrets never enter git or get
overwritten during syncs.
