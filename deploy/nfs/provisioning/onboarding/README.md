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
