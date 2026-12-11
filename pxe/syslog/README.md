# Installer syslog collector

Debian Installer streams its own log when the boot entry carries
`log_host=<collector> log_port=514 BOOT_DEBUG=2`. `ugrpc` adds those arguments to
every Debian installer entry when `[logging] host` is set in `config/pxe.toml`.

`collector.py` is the receiving end: one UDP socket, one directory per source
address, a new file per session, a `latest.log` symlink per source and size
rotation. Nothing but stdlib is required.

It runs as the `syslog` service of the PXE stack (`pxe/compose.yaml`):

```
docker compose up -d --no-deps syslog
```

The service uses host networking so the collector sees the client's own source address (the
per-client directories are keyed on it), and binds `UGRUB_SYSLOG_ADDR` (default
`192.168.2.210`) rather than every interface. `UGRUB_LOGS` sets where the session files land
(default `/srv/nfs/logs/installer`, mounted at `/var/log/installer`).

Without compose, the same container by hand:

```
docker run -d --name pxe-syslog --restart unless-stopped \
  --network host \
  -v /srv/pxe/syslog:/app:ro \
  -v /srv/pxe/logs/installer:/var/log/installer \
  python:3-alpine python3 /app/collector.py \
    --dir /var/log/installer --bind 192.168.2.210 --port 514
```

The port is published on the provisioning interface only, so the collector is not
reachable from other networks. Follow a live install with:

```
tail -f /srv/pxe/logs/installer/<client-ip>/latest.log
docker logs -f pxe-syslog
```

Logs survive the installer: they are written by the collector, not by the client.
