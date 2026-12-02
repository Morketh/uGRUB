# Installer syslog collector

Debian Installer streams its own log when the boot entry carries
`log_host=<collector> log_port=514 BOOT_DEBUG=2`. `ugrpc` adds those arguments to
every Debian installer entry when `[logging] host` is set in `config/pxe.toml`.

`collector.py` is the receiving end: one UDP socket, one directory per source
address, a new file per session, a `latest.log` symlink per source and size
rotation. Nothing but stdlib is required.

```
docker run -d --name pxe-syslog --restart unless-stopped \
  -p 192.168.2.210:514:514/udp \
  -v /srv/pxe/syslog:/app:ro \
  -v /srv/pxe/logs/installer:/var/log/installer \
  python:3-alpine python3 /app/collector.py \
    --dir /var/log/installer --bind 0.0.0.0 --port 514
```

The port is published on the provisioning interface only, so the collector is not
reachable from other networks. Follow a live install with:

```
tail -f /srv/pxe/logs/installer/<client-ip>/latest.log
docker logs -f pxe-syslog
```

Logs survive the installer: they are written by the collector, not by the client.
