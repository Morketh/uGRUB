# PXE host onboarding (Zabbix monitoring)

Every Proxmox node in the cluster carries a Zabbix agent plus two small collectors for
hardware sensors and drive health. This document covers the package that installs and
registers all of it on a freshly built node, and the one command that runs it.

The package lives in [`deploy/nfs/provisioning/onboarding/`](../deploy/nfs/provisioning/onboarding/)
and its own README describes each file. This page is about *using* it: publishing it over
HTTP, running it, and what to check afterwards.

## Why the nodes are passive

The cluster nodes have no route to the Zabbix server, and adding one is not wanted: the PXE
host is the Tailscale subnet router for `192.168.2.0/24`, so the server reaches the nodes and
the nodes never reach back. The agent is therefore configured for **passive checks only**:

| Setting | Value | Why |
|---|---|---|
| `Server=` | `192.168.2.210` | Tailscale masquerades subnet traffic, so the poll arrives from the router's LAN address, not the server's tailnet address |
| `ServerActive=` | empty | the node cannot open a connection to the server |
| `ListenIP=` | the node's LAN address | the agent answers where the server polls |
| `TLSConnect` | `unencrypted` | the agent never initiates a connection, so this is unused |
| `TLSAccept` | `psk` | PSK is required on the connection the server opens |

On the Zabbix side that is `tls_connect: 2` (the server uses PSK towards the agent) and
`tls_accept: 1`. Swapping the two makes the server poll in clear text while the agent demands
PSK, which the frontend only reports as `connection reset by peer`.

If `tailscale debug prefs` ever shows `NoSNAT: true`, `Server=` becomes `100.88.240.99` and
nothing else about the layout changes.

## The package

| File | Installs to | Purpose |
|---|---|---|
| `proxmox-node-onboarding.sh` | run in place | the entry point: agent, collectors, registration |
| `zbx-hwmon.py` | `/usr/local/bin/` | temperatures, fans, voltages, power from `sensors -j` and `ipmitool sdr` |
| `zbx-smart.py` | `/usr/local/bin/` | drive health, temperature, pending/reallocated sectors, media errors |
| `zbx-smartctl` | `/usr/local/bin/` | root wrapper for `smartctl` (the agent runs as `zabbix`) |
| `zbx-agent-hwmon.conf` | `/etc/zabbix/zabbix_agent2.d/hwmon.conf` | `UserParameter` keys for both collectors |
| `zabbix-hwmon.sudoers` | `/etc/sudoers.d/zabbix-hwmon` | `smartctl` + `ipmitool` for the `zabbix` account, commands only |
| `zbx-hwmon.cron` | `/etc/cron.d/zbx-hwmon` | refreshes the sensor cache every minute |
| `zbx-smart.cron` | `/etc/cron.d/zbx-smart` | refreshes the drive cache every 10 minutes and once after boot |

Both collectors are **cache writers for passive items**. A passive item is polled with the
server's 3-second timeout, and `smartctl` through a RAID controller needs seconds per disk, so
the agent only ever reads a cache file; the cron job does the expensive collection as root.

Two details keep that safe, and both are load-bearing:

- **The cache lives in `/var/lib`, never `/run`.** `/run` is tmpfs: a reboot empties it, the
  cache goes cold, and every per-disk item that is polled then starts its own `smartctl` run.
  On a node with 11 disks behind one MegaRAID controller that produced ~3 300 concurrent
  `smartctl` processes, a starved controller queue, and `SMART data not received` for every
  drive until the machine was rebooted.
- **Collection happens only in `--refresh`**, under a `flock`, and `get`/`discovery` never
  collect. A cold cache means missing values, not a sweep; `discovery` falls back to the cheap
  `smartctl --scan` so the discovered items survive while the cache warms.

## Publishing it over HTTP

The files are served by the PXE HTTP service at `/onboarding/`, out of the content store, so a
node needs no copy of this repository:

```
ugrpc provision deploy --target pxe --destination /srv/pxe/state   # writes onboarding/* into the store
sudo install -m 0644 /srv/pxe/state/generated/pxe/nginx.conf /etc/nginx/conf.d/ugrub-pxe.conf
```

The generated server block contains:

```
location /onboarding/ {
    alias <http.root>/onboarding/;
}
```

`<http.root>` is `[http] root` in `config/pxe.toml` (default `/srv/ugrub`, the mount point of
the store inside the container). On the live PXE host the store is `/srv/pxe/state`, mounted
read-only at `/srv/ugrub`, and the container reads the server block from
`/srv/pxe/docker/nginx/ugrub-pxe.conf`. That file is a **single-file bind mount**: replacing it
with `cp`/`perl -i` (which rename a new inode into place) leaves the running container on the
old file, so either write it in place or restart the container after installing it.

Check the result:

```
curl -fsS -o /dev/null -w '%{http_code}\n' http://192.168.2.210/onboarding/proxmox-node-onboarding.sh
```

## Running it on a node

```
curl -fsS http://192.168.2.210/onboarding/proxmox-node-onboarding.sh \
  | sudo bash -s -- --api-token "$ZBX_TOKEN"
```

What one run does, in order:

1. installs `zabbix-agent2` from the distribution (7.0.x; no third-party repository on a
   hypervisor) and reads back its major version;
2. generates a PSK on first run (`/etc/zabbix/agent2.psk`, `root:zabbix 0640`) or keeps the
   existing one unless `--force`;
3. writes a canonical `/etc/zabbix/zabbix_agent2.conf` with the passive settings above;
4. installs `smartmontools lm-sensors ipmitool nvme-cli`, the two collectors, the agent
   drop-in, the sudoers entry, and both cron files, then primes the drive cache;
5. proves both collectors answer **as the `zabbix` account** — the only run that exercises the
   sudoers entry and cache ownership;
6. restarts the agent and tests `agent.ping` locally;
7. registers the host through the API: PSK, `tls_connect=2`/`tls_accept=1`, an agent interface
   at the node's LAN address, and the templates (`Linux by Zabbix agent` no newer than the
   agent's major, the node-type template, and `Proxmox drive health (passive)`), merged with
   whatever is already linked;
8. reads the host back and prints the address the server must be able to poll.

It is idempotent: re-running leaves every file byte-identical and only updates the host object
if the intended state differs.

### Options

| Flag | Effect |
|---|---|
| `--no-register` | install and configure only; prints the manual checklist for the API step |
| `--node-type poweredge\|desktop\|auto\|none` | which type template to link; `auto` reads `/dev/ipmi0` (BMC present = PowerEdge) |
| `--payload-base URL` | where the collector payloads are served (default `http://192.168.2.210/onboarding`); a checkout next to the script wins over HTTP |
| `--no-extras` | agent only: no sensors, no drive health |
| `--api-token TOKEN` / `ZBX_API_TOKEN` | API token with host write; required unless `--no-register` |
| `--hostname NAME`, `--listenip IP`, `--host-group NAME` | overrides for the identity and group |
| `--self-test` | creates, reads back and deletes a throwaway host; touches nothing on the machine |
| `--register-only --psk-file PATH --node-type TYPE` | register a node from a host that can reach the API (the nodes cannot); the type must be explicit because the hardware probe would read the wrong machine |

Secrets never travel in the package: the API token is passed at run time and only the resulting
PSK is written to disk.

## What the node then reports

| Key family | Source | Template |
|---|---|---|
| `hwmon.discovery` / `hwmon.value[...]` | `sensors -j` + `ipmitool sdr`, cached in `/run/zbx-hwmon.json` | node-type template (`Proxmox node type PowerEdge` / `Desktop`) |
| `smart.discovery` / `smart.value[...]` | `smartctl -j` through sudo, cached in `/var/lib/zbx-smart/cache.json` | `Proxmox drive health (passive)` |
| `net.if.*`, `vfs.dev.*`, `vfs.fs.*` | the 7.0 agent's own keys | `Proxmox host extras (passive)`, pulled in by the type template |

Drive triggers are prototypes on the drive template (`health <> 1`, `nodata(health,15m)`,
pending sectors, media errors, temperature, reallocated sectors, grown defects), tagged
`scope=smart`, and delivered by the `Drive health alerts (Discord)` action.

## Verifying a run

On the node:

```
sudo -u zabbix /usr/local/bin/zbx-hwmon.py discovery | head -c 200      # sensors, as the agent runs it
sudo -u zabbix /usr/local/bin/zbx-smart.py discovery | head -c 200      # drives
sudo -u zabbix /usr/sbin/zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t 'agent.ping'
sudo -u zabbix /usr/sbin/zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t 'smart.value["/dev/bus/0:megaraid,10:temp"]'
```

From the server, the only proof the passive path works is a poll:

```
zabbix_get -s 192.168.2.217 -k agent.ping        # -> 1
```

From the API, check the host row and the items, not just that a hostid exists:

```
# host: tls_connect=2, tls_accept=1, interface ip:10050, expected templates
# items: smart.value[...] and hwmon.value[...] with state=0 and a recent lastclock
```

`smart.value` items are collected every 5 minutes, so give a fresh install one cycle before
concluding anything.

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| every drive reports `SMART data not received` at once | cache cold and the collector sweeping on each poll | check `/var/lib/zbx-smart/cache.json` age; `pgrep -c smartctl` should be ~1 during a refresh, never hundreds |
| `Timeout occurred while gathering data` on `smart.value` | collection is happening inline (old script, or cache path not `/var/lib`) | confirm `zbx-smart.py` contains `CACHE = ... /var/lib/...` and that only `--refresh` calls `collect()` |
| `Value of type string is not suitable for value type numeric` | the collector returned an empty value because the metric was missing | the item's error text now names the metric and whether the cache was cold or missed |
| `Unknown metric net.if.get` / empty network and disk pages | an 8.0 template linked to a 7.0 agent | link the passive templates, or the `Proxmox host extras` family, not `Linux by Zabbix agent active` |
| temperature and fan panels empty on a desktop node | no BMC and no fan tachometers on that hardware | expected: only the PowerEdge type template carries the fan row |
| sensors list is short on a server | `sensors-detect`/modules not run, or BMC sensors disabled in firmware | `sensors-detect --auto`, `modprobe coretemp ipmi_devintf ipmi_si`; a disabled BMC sensor cannot be created by any template |
| `smartctl` exits non-zero but prints JSON | smartctl reports through a bit-mask status; disks behind a controller routinely exit 4 or 8 | the wrapper and the collector accept JSON and ignore the status |
| registration says a template is missing | the template name differs from the expected `Proxmox … (passive)` family | rename or re-create the template; the runner matches both the technical and visible name |

## Adding a node to an existing estate

1. Install the OS; the node needs no inbound access from the tailnet.
2. Confirm the node's LAN address is unique and on `192.168.2.0/24`.
3. Run the one-liner above. `--node-type auto` is correct on the node itself.
4. Verify `agent.ping` from the server and one `smart.value` item in the API.
5. Nothing else: groups, interface, templates and the PSK are all set by the run.
