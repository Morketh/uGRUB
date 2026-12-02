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


