# Onboarding

Two scripts, one per kind of host. They share a design (PSK inbound, idempotent,
API-registered, verified at the end) and differ in one thing: which side opens the
connection.

| Script | Used for | Checks | Agent source | Templates |
|---|---|---|---|---|
| `onboarding.sh` | application hosts, workstations, tailnet members | active | Zabbix repository (8.x) | `… active <major>` |
| `proxmox-node-onboarding.sh` | Proxmox VE cluster nodes | **passive** | Debian package (7.x) | passive `<major>` |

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

Deploy three files plus a dependency set on each node:

```
smartmontools lm-sensors ipmitool nvme-cli            # apt
/usr/local/bin/zbx-hwmon.py                           # zbx-hwmon.py
/usr/local/bin/zbx-smartctl                           # wrapper: sudo -n /usr/sbin/smartctl
/etc/sudoers.d/zabbix-hwmon                           # 0440, zabbix-hwmon.sudoers
/etc/zabbix/zabbix_agent2.d/hwmon.conf                # zbx-agent-hwmon.conf
```

`zbx-hwmon.py discovery` merges two sources, because neither covers a server alone:
`sensors -j` gives CPU package and core temperatures plus the ACPI power meter, and
`ipmitool sdr` gives what only the BMC knows — ambient/inlet temperature and fan RPM. Run
`sensors-detect --auto` and `modprobe coretemp ipmi_devintf ipmi_si` first, or both
sources are empty. Discrete BMC sensors (`0x01`, `State Deasserted`, `disabled`) are
skipped: they are power-good and presence bits, not measurements, and this generation of
board exposes no numeric voltage rails.

Drive health and temperature come from the stock `SMART by Zabbix agent 2` template, whose
discovery is passive. It shells out to `smartctl`, which needs root; `Plugins.Smart.Path`
points at the wrapper so the agent stays unprivileged.

Verify with `zbx-hwmon.py --test` (human-readable dump) and
`sudo -u zabbix /usr/local/bin/zbx-hwmon.py discovery` — the second is what the agent
actually runs, and it is the only one that proves the sudoers entry works.

