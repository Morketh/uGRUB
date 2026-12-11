# Onboarding

Three scripts, one per kind of host. The two Zabbix ones share a design (PSK inbound,
idempotent, API-registered, verified at the end) and differ in one thing: which side opens
the connection. `docker-node-onboarding.sh` is the third kind — a Docker host that Dockhand
manages through the Hawser agent, no Zabbix agent involved.

| Script | Used for | Checks | Agent source | Templates |
|---|---|---|---|---|
| `onboarding.sh` | application hosts, workstations, tailnet members | active | Zabbix repository (8.x) | `… active <major>` |
| `proxmox-node-onboarding.sh` | Proxmox VE cluster nodes | **passive** | Debian package (7.x) | passive `<major>` |
| `docker-node-onboarding.sh` | Docker hosts managed by Dockhand (Hawser edge) | none | Docker + Tailscale upstream installers | none |

## Running it on a new node (the standard path)

The package is published by the PXE HTTP service at `/onboarding/`, so a freshly installed
node needs no copy of this repository:

```
curl -fsS http://192.168.2.210/onboarding/proxmox-node-onboarding.sh \
  | sudo bash -s -- --api-token "$ZBX_TOKEN"
```

That one command installs and configures the agent (PSK, `Server=192.168.2.210`,
`TLSAccept=psk`), installs the sensor and drive-health collectors with their drop-in,
sudoers entry and cron files, primes the drive cache, then registers the host and links its
templates. Everything is idempotent: re-running changes nothing that is already correct, and
an existing PSK is kept.

Options worth knowing:

| Flag | Effect |
|---|---|
| `--no-register` | install and configure only; prints the manual checklist |
| `--node-type poweredge\|desktop\|auto\|none` | type template; `auto` reads `/dev/ipmi0` |
| `--payload-base URL` | where the collector payloads live (default `http://192.168.2.210/onboarding`) |
| `--no-extras` | agent only, no sensors and no drive health |
| `--self-test` | throwaway host create/read/delete against the API; touches nothing locally |

`--register-only --psk-file … --node-type …` registers a node from a host that can reach the
API; the node type must be given because the hardware probe would read the wrong machine.

The files are served out of the PXE content store (`onboarding/` in the deployment plan) and
`ugrpc provision deploy --target pxe` re-publishes them; see `docs/api.md` for the plan.

## Docker hosts: Tailscale and Hawser (edge)

A Docker host that Dockhand manages gets this script instead of a Zabbix agent: it installs
the engine, joins the tailnet under the name it is given, and runs the Hawser agent in edge
mode — the agent dials out over a WebSocket, so the host needs no inbound port and works
behind NAT. Dockhand must be reachable over the tailnet, which is why Tailscale goes first.

```
curl -fsS http://192.168.2.210/onboarding/docker-node-onboarding.sh \
  | sudo DOCKHAND_SERVER_URL=wss://<dockhand>/api/hawser/connect \
         HAWSER_TOKEN=... bash -s -- --host NEW_NAME
```

| Flag | Effect |
|---|---|
| `--full` | Docker + Tailscale + Hawser (the default) |
| `--no-docker` | skip the engine; Hawser goes with it, since it manages containers |
| `--no-tailnet` | skip installing Tailscale and joining the tailnet |
| `--host NAME` | OS hostname, tailnet name and Hawser agent name (default `hostname -s`) |

`--host` renames the node everywhere it is named: `hostnamectl` (and the `127.0.1.1` line in
`/etc/hosts`), the tailnet hostname and the Hawser agent name. A skipped rename is a no-op.
The token lives in `/etc/hawser/config` (mode 0600) and reaches the container
through `--env-file`, so it is never on a command line; the token itself comes from
Dockhand → Settings → Environments. `TS_AUTHKEY` makes the tailnet join unattended —
without it `tailscale up` prints a login URL to approve. Re-running changes nothing when
nothing drifted; a different image, `DOCKHAND_SERVER_URL` or `--host` recreates the
container. `--self-test` checks argument parsing, hostname validation and the rendered
config without root and without touching the system.

## Why the Proxmox nodes are passive

The nodes have no route to the Zabbix server and we do not want to add one. The PXE host
is the Tailscale subnet router for `192.168.2.0/24`, so **Zabbix reaches the nodes** and
the nodes cannot reach Zabbix. Passive checks are the only workable direction.

Tailscale masquerades subnet traffic (`NoSNAT: false`), proven by a capture on the LAN
interface: a connection from the Zabbix server arrives at a node as `192.168.2.210`.
The agent's `Server=` must therefore be `192.168.2.210`, **not** the Zabbix address.
If `NoSNAT` is ever turned on, change it to `100.88.240.99`.

On hypervisors the agent comes from the Debian package (7.0.x) rather than the Zabbix
repository: a third-party repository on a PVE node is an upgrade risk, and a 7.0 agent is
fully supported by an 8.0 server.

## Rules that apply to both

1. No secret is stored in this repository. The API token is passed with `--api-token` or
   `ZBX_API_TOKEN`; `onboarding.sh` used to carry one inline and that has been removed.
2. No secret is served from the PXE HTTP root. These files live here and are published by
   the operator, not by the boot server.
3. Every step is idempotent: an existing PSK is kept unless `--force`, and an existing
   host's linked templates are merged rather than replaced.
4. Registration is only done when the API says so: the host is read back and its
   interface, `tls_accept` and template list are checked.
5. Nothing is created in production for a test. `--self-test` creates a host prefixed
   `onboard-selftest-` and deletes it from an exit trap.

## Drive, network and hardware-sensor data

The stock `Linux by Zabbix agent` (8.0-3) template collects CPU, memory and filesystem but
leaves network traffic and block-device charts empty on these nodes. Its interface and disk
subtrees are dependent items built on `net.if.get` and `vfs.dev.get`, which agent 7.0.22 —
the newest version packaged for trixie — does not implement. The agent answers
`Unknown metric net.if.get`, so the discovery produces nothing and no error surfaces on the
host. There is no agent 8.0 package for trixie on repo.zabbix.com, so the agent cannot be
upgraded to match.

`Proxmox host extras (passive)` supplies the missing pieces with keys the 7.0 agent does
have (the same keys the working 7.0 template uses for interfaces):

| Discovery | Items | Key |
|---|---|---|
| `net.if.discovery` | traffic in/out (bits/s), errors, dropped, collisions | `net.if.in[{#IFNAME}]`, `net.if.out[{#IFNAME}]`, `net.if.in[{#IFNAME},errors]` … |
| `vfs.dev.discovery` | read/write IOPS and throughput | `vfs.dev.read[{#DEVNAME},operations]`, `vfs.dev.read[{#DEVNAME},sectors]` … |
| `hwmon.discovery` | every temperature, fan and voltage found | `hwmon.value[{#ID}]` |

`proxmox-node-onboarding.sh` installs this set on every node; the paths below are what it
writes, and each one is a file in this directory:

```
smartmontools lm-sensors ipmitool nvme-cli   # apt
/usr/local/bin/zbx-hwmon.py                  zbx-hwmon.py            0755
/usr/local/bin/zbx-smart.py                  zbx-smart.py            0755
/usr/local/bin/zbx-smartctl                  zbx-smartctl            0755  root wrapper: sudo -n /usr/sbin/smartctl
/etc/sudoers.d/zabbix-hwmon                  zabbix-hwmon.sudoers    0440  validated with visudo -c
/etc/zabbix/zabbix_agent2.d/hwmon.conf       zbx-agent-hwmon.conf    0640  root:zabbix
/etc/cron.d/zbx-hwmon                        zbx-hwmon.cron          0644  sensors, every minute
/etc/cron.d/zbx-smart                        zbx-smart.cron          0644  drives, every 10 min + @reboot
/var/lib/zbx-smart/cache.json                (written by the first --refresh)
```

`zbx-hwmon.py discovery` merges two sources, because neither covers a server alone:
`sensors -j` gives CPU package and core temperatures plus the ACPI power meter, and
`ipmitool sdr` gives what only the BMC knows — ambient/inlet temperature and fan RPM. Run
`sensors-detect --auto` and `modprobe coretemp ipmi_devintf ipmi_si` first, or both
sources are empty. Discrete BMC sensors (`0x01`, `State Deasserted`, `disabled`) are
skipped: they are power-good and presence bits, not measurements, and this generation of
board exposes no numeric voltage rails.

Drive health and temperature do **not** come from the stock `SMART by Zabbix agent 2`
template. On this build (7.0.22) the bundled SMART plugin ignores `Plugins.Smart.Path`,
resolves bare `smartctl` from the agent's own PATH and runs it as the unprivileged `zabbix`
user, so every `smart.disk.*` item failed with `failed to execute smartctl` while discovery
still listed the disks. `zbx-smart.py` reads `smartctl -j` itself through sudo and reduces it
to the metrics that are worth alerting on: health, temperature, power-on hours, reallocated
and pending sectors, uncorrected media errors, grown defect list.

Two rules make that safe on a passive host:

- **The agent never collects.** `get`/`discovery` only read the cache; the cron
  `--refresh` (owner of `/var/lib/zbx-smart/cache.json`) does the sweep, under a `flock` so
  two runs cannot overlap. Collecting on a cache miss is what starved one node's RAID
  controller with ~3 300 concurrent `smartctl` processes and reported "SMART data not
  received" for every drive at once. On a cold cache `discovery` falls back to the cheap
  `smartctl --scan`, so the discovered items are not lost.
- **The cache lives in `/var/lib`, not `/run`.** A reboot empties tmpfs, and an empty cache
  at boot is exactly the case that used to start that stampede; the cron file also runs
  `--refresh` once, 120 s after boot.

Verify with `zbx-hwmon.py --test`, `zbx-smart.py --test` (human-readable dumps) and
`sudo -u zabbix /usr/local/bin/zbx-hwmon.py discovery` — the last is what the agent actually
runs, and it is the only one that proves the sudoers entry works.

## Node types: the same OS, not the same hardware

Every node runs Proxmox, but they are not the same class of machine, and one dashboard that
assumes a server silently shows empty panels on a desktop. The templates are therefore split
by hardware class:

```
Proxmox host extras (passive)          items only (network, disks, filesystems, sensors,
                                       drive discovery). No dashboard.
Proxmox node type PowerEdge (passive)  links the baseline, adds 'PowerEdge host':
                                       core | MegaRaid temps | ambient | FAN SPEEDS
Proxmox node type Desktop (passive)    links the baseline, adds 'Desktop host':
                                       core | MegaRaid temps | ambient | board temps
Proxmox drive health (passive)         'SMART': health | power-on hours
```

A host links one type template plus the drive-health template. The type template pulls in the
baseline by template linkage, so items are defined once and never duplicated.

The measured difference that drives the split:

| node | model | BMC | fan tachometers | board sensors |
|---|---|---|---|---|
| tc1 | Dell PowerEdge R510 | yes (`/dev/ipmi0`) | 5 (via BMC) | none |
| tc4 | Dell OptiPlex 3060 | no | none | acpitz, pch_cannonlake |
| tc6 | whitebox ("Default string") | no | none | acpitz, pch_skylake, temp2/3 |
| tc7 | Dell OptiPlex 3060 | no | none | acpitz, pch_cannonlake |

Fan speed is only obtainable on a machine with a BMC: `ipmi_si` finds no system interface on
the desktops, lm-sensors exposes no fan features there, and `dell_smm_hwmon` loads but binds
to nothing on an OptiPlex (its DMI is outside the driver's whitelist). No template can
conjure that data, which is why the fan row exists only on the PowerEdge type.

The stock templates are not usable as-is: the DELL PowerEdge templates on the server are
R660/R720/R740/R750/R820/R840 with none for an R510, and 'Dell iDRAC by SNMP' expects
IPMI-over-LAN credentials this estate does not use.

## Drive alerting

Metrics alone are not monitoring: the drive template carries seven trigger prototypes per
discovered disk, so a failing disk raises an event rather than quietly changing a number.

| Trigger | Severity | Condition |
|---|---|---|
| SMART health is not PASSED | Disaster | `health <> 1` (recovers on `= 1`) |
| SMART data not received | Average | `nodata(health, 15m)` |
| pending sectors detected | High | `> {$SMART.PENDING.MAX}` (0) |
| uncorrected media errors | High | `> {$SMART.MEDIA.MAX}` (0) |
| temperature above N | Average | `> {$SMART.TEMP.MAX}` (55 °C) |
| reallocated sectors | Warning | `> {$SMART.REALLOC.MAX}` (0) |
| grown defect list entries | Warning | `> {$SMART.DEFECTS.MAX}` (0) |

Thresholds are template macros (`{$SMART.*}`), so they are tuned in one place, not by
editing trigger expressions.

All drive triggers carry `scope=smart`, and the enabled action **Drive health alerts
(Discord)** matches that tag and delivers to the Admin user's Discord webhook. This is a
dedicated action on purpose: the two pre-existing actions on the server are disabled, and
re-enabling a global one would have resumed every other alert as a side effect.

Zabbix dashboard pages use a **72-column** grid. A widget created with the default
`width: 24` occupies a third of the page and its graphs render squeezed, which reads as
"the graphs are shrunk" rather than as a sizing mistake. Copy the geometry from a stock
template dashboard instead of inventing it: `w=36 h=5` for two side-by-side graphs, `w=72`
for a single full-width one.

Adding a trigger prototype to a template that already discovered its devices changes
nothing until low-level discovery runs again — the existing items get the new trigger only
on the next discovery pass. Shorten the rule's delay, wait one cycle, then restore it.

Verification that the path works, without waiting for a real disk to fail: create a
throwaway host trigger carrying `scope=smart` whose expression is always true, confirm the
event appears and `alert.get` reports `status=1` (sent), then delete the trigger.


