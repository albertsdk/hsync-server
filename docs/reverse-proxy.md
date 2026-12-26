# HSYNC Server — Reverse Proxy Configuration

For an Internet-facing server, run HSYNC behind a reverse proxy that terminates
HTTPS (the built-in TLS is meant for a trusted private LAN). This page covers
Nginx and Traefik.

> Caddy is the simplest option and is covered in the
> [Docker Compose section of the Deployment Guide](deployment.md#docker-compose-recommended-for-production).

## Table of Contents

- [Nginx](#nginx)
- [Traefik](#traefik)

---

## Nginx

```nginx
# /etc/nginx/sites-available/hsync
server {
    listen 443 ssl http2;
    server_name your-domain.com;

    ssl_certificate     /etc/letsencrypt/live/your-domain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/your-domain.com/privkey.pem;

    server_tokens off;
    proxy_hide_header X-Server-Version;

    client_max_body_size 10g;

    location / {
        proxy_pass http://127.0.0.1:9753;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400s;
        proxy_request_buffering off;
    }
}

server {
    listen 80;
    server_name your-domain.com;
    return 301 https://$server_name$request_uri;
}
```

> **Long timeout**: `proxy_read_timeout 86400s` (24 hours) keeps nginx from
> closing idle WebSocket connections.

> **Uploads as they arrive**: `proxy_request_buffering off` passes an upload to
> the server while it arrives. By default nginx stores the whole request first:
> an interrupted upload then starts over instead of resuming, and other devices
> cannot copy a large file while the server is still receiving it.

> **Client IPs**: add this proxy's IP to `HSYNC_TRUSTED_PROXIES` so per-IP rate
> limits and logs show the client IP.

> **Banner hygiene**: `server_tokens off` hides the nginx version.
> `proxy_hide_header` matters only when `HSYNC_EXPOSE_VERSION_HEADERS=true` is
> set on the server. See
> [Security Best Practices → Information Disclosure](security-best-practices.md#information-disclosure).

## Traefik

```yaml
# docker-compose.yml with Traefik
services:
  traefik:
    image: traefik:v3.0
    container_name: traefik
    restart: unless-stopped
    command:
      - "--providers.docker=true"
      - "--entrypoints.websecure.address=:443"
      - "--entrypoints.websecure.transport.respondingtimeouts.readtimeout=24h"
      - "--certificatesresolvers.letsencrypt.acme.tlschallenge=true"
      - "--certificatesresolvers.letsencrypt.acme.email=admin@your-domain.com"
      - "--certificatesresolvers.letsencrypt.acme.storage=/letsencrypt/acme.json"
    ports:
      - "443:443"
    volumes:
      - "/var/run/docker.sock:/var/run/docker.sock:ro"
      - "traefik-le:/letsencrypt"
    networks:
      - hsync-net

  hsync-server:
    image: ghcr.io/albertsdk/hsync-server:v1.0.0
    container_name: hsync-server
    restart: unless-stopped
    expose:
      - "9753"
    env_file:
      - ./prod.env
    user: "1000:1000"
    volumes:
      - ./hsync-data/buckets:/project/buckets
      - ./hsync-data/state:/project/state
      - ./hsync-data/certs:/project/certs
      - ./hsync-data/logs:/project/logs
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.hsync.rule=Host(`your-domain.com`)"
      - "traefik.http.routers.hsync.entrypoints=websecure"
      - "traefik.http.routers.hsync.tls.certresolver=letsencrypt"
      - "traefik.http.services.hsync.loadbalancer.server.port=9753"
    networks:
      - hsync-net

volumes:
  traefik-le:

networks:
  hsync-net:
    driver: bridge
```

> **Long uploads**: `readtimeout` is the longest time a whole request may take,
> body included. The Traefik default, 60 seconds, cuts off a large upload over a
> slow connection.

> **Plaintext behind the proxy**: `prod.env` must carry
> `HSYNC_ALLOW_PLAINTEXT=true`, otherwise the server refuses to start with a
> cleartext bind on a routable interface. Never publish `9753` on the host.

## See also

- [Deployment Guide](deployment.md) — Docker Compose with Caddy, systemd, troubleshooting.
- [Operations Guide](operations.md) — backup, upgrade, monitoring.
