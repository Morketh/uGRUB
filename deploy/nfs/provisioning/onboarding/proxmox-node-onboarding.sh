#!/usr/bin/env bash
# proxmox-node-onboarding.sh - Zabbix agent 2 for Proxmox VE nodes, passive checks only.
#
# Why passive: the cluster nodes have no route to the Zabbix server and we do not want to
# add one. The PXE host is the Tailscale subnet router for 192.168.2.0/24, so the server
# reaches the nodes and the nodes never reach the server. Tailscale masquerades subnet
# traffic, so the connection arrives as the router's LAN address (192.168.2.210), which is
# what the agent's Server= must allow.
#
# Usage: sudo bash proxmox-node-onboarding.sh [options]
#   --server IP[:PORT]       Allowed passive source (default 192.168.2.210)
#   --listenip IP            Agent listen address (default: the node's LAN address)
#   --hostname NAME          Zabbix host name (default: hostname -s)
#   --host-group NAME        Zabbix host group (default "Proxmox nodes")
#   --node-type TYPE         poweredge|desktop|auto|none selects the type template
#                            (auto: a BMC in /dev/ipmi0 means poweredge, else desktop)
#   --payload-base URL       Where the sensor/SMART payloads are served
#                            (default http://192.168.2.210/onboarding)
#   --no-extras              Skip sensors and drive health (agent only)
#   --api-url URL            Zabbix frontend API
#   --api-token TOKEN        API token (env ZBX_API_TOKEN; required unless --no-register)
#   --psk-identity ID        Override <hostname>-PSK
#   --force                  Rotate the PSK even when one exists
#   --force-install          Reinstall the agent package even when present
#   --no-register            Install and configure only; print the manual checklist
#   --register-only          Skip installation; register a node whose agent already runs.
#                            Use this from a host that can reach the API: the nodes
#                            cannot, which is why they are passive in the first place.
#   --psk-file PATH          PSK to register (with --register-only)
#   --self-test              Exercise the API against a throwaway host and delete it
#   --help                   This text
#
# Everything is idempotent: re-running changes nothing that is already correct.

set -u

ZBX_API_URL="${ZBX_API_URL:-http://100.88.240.99:8080/api_jsonrpc.php}"
ZBX_API_TOKEN="${ZBX_API_TOKEN:-}"
ZBX_SERVER="${ZBX_SERVER:-192.168.2.210}"
ZBX_PORT="${ZBX_PORT:-10050}"
ZBX_LISTENIP="${ZBX_LISTENIP:-}"
HOST_GROUP="${HOST_GROUP:-Proxmox nodes}"
HOST_OVERRIDE=""
PSK_ID_OVERRIDE=""
AGENT_SOURCE="${AGENT_SOURCE:-distro}"
REGISTER=1
REGISTER_ONLY=0
PSK_FILE_IN=""
FORCE_PSK=0
FORCE_INSTALL=0
SELF_TEST=0
PAYLOAD_BASE="${PAYLOAD_BASE:-http://192.168.2.210/onboarding}"
NODE_TYPE="${NODE_TYPE:-auto}"
EXTRAS=1

# Prefer the payloads next to this file when it was run from a checkout; the HTTP base is
# the normal path, because the documented entrypoint pipes the script into bash and $0 is
# then the shell, with no directory to look in.
PAYLOAD_DIR=""
_self_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd) || _self_dir=""
if [ -n "$_self_dir" ] && [ -f "$_self_dir/zbx-hwmon.py" ]; then PAYLOAD_DIR="$_self_dir"; fi

CONF=/etc/zabbix/zabbix_agent2.conf
PSK_FILE=/etc/zabbix/agent2.psk
ZBX_ETC=/etc/zabbix

TS() { date -u +%Y-%m-%dT%H:%M:%SZ; }
log()  { printf '%s \033[1;34m==>\033[0m %s\n' "$(TS)" "$*"; }
warn() { printf '%s \033[1;33m[WARN]\033[0m %s\n' "$(TS)" "$*" >&2; }
die()  { printf '%s \033[1;31m[FAIL]\033[0m %s\n' "$(TS)" "$*" >&2; exit 1; }

# Embedded on purpose: the file is normally piped into bash, where $0 is the shell
# and any attempt to read the header out of "$0" prints nothing.
usage() {
  cat <<'USAGE'
proxmox-node-onboarding.sh - Zabbix agent 2 for Proxmox VE nodes, passive checks only.

Why passive: the nodes have no route to the Zabbix server; the PXE host routes the
subnet from the tailnet, so the server polls the nodes and the nodes never reach back.
Tailscale masquerades that traffic, so the source a node sees is 192.168.2.210, which
is what Server= must allow.

Usage: sudo bash proxmox-node-onboarding.sh [options]
  --server IP[:PORT]   Allowed passive source (default 192.168.2.210)
  --listenip IP        Agent listen address (default: the node's LAN address)
  --hostname NAME      Zabbix host name (default: hostname -s)
  --host-group NAME    Zabbix host group (default "Proxmox nodes")
  --node-type TYPE     poweredge|desktop|auto|none (auto: BMC in /dev/ipmi0 = poweredge)
  --payload-base URL   Where the collector payloads are served
                       (default http://192.168.2.210/onboarding)
  --no-extras          Agent only: skip sensors and drive health
  --api-url URL        Zabbix frontend API
  --api-token TOKEN    API token (env ZBX_API_TOKEN; required unless --no-register)
  --psk-identity ID    Override <hostname>-PSK
  --force              Rotate the PSK even when one exists
  --force-install      Reinstall the agent package even when present
  --no-register        Install and configure only; print the manual checklist
  --self-test          Exercise the API against a throwaway host and delete it
  --help               This text
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --server)        ZBX_SERVER="${2%:*}"; [ "${2#*:}" != "$2" ] && ZBX_PORT="${2#*:}"; shift 2 ;;
    --listenip)      ZBX_LISTENIP="$2"; shift 2 ;;
    --hostname)      HOST_OVERRIDE="$2"; shift 2 ;;
    --host-group)    HOST_GROUP="$2"; shift 2 ;;
    --node-type)     NODE_TYPE="$2"; shift 2 ;;
    --payload-base)  PAYLOAD_BASE="${2%/}"; shift 2 ;;
    --no-extras)     EXTRAS=0; shift ;;
    --api-url)       ZBX_API_URL="$2"; shift 2 ;;
    --api-token)     ZBX_API_TOKEN="$2"; shift 2 ;;
    --psk-identity)  PSK_ID_OVERRIDE="$2"; shift 2 ;;
    --force)         FORCE_PSK=1; shift ;;
    --force-install) FORCE_INSTALL=1; shift ;;
    --no-register)   REGISTER=0; shift ;;
    --register-only) REGISTER_ONLY=1; shift ;;
    --psk-file)      PSK_FILE_IN="$2"; shift 2 ;;
    --self-test)     SELF_TEST=1; shift ;;
    --help|-h)       usage; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

require_root() { [ "$(id -u)" -eq 0 ] || die "run as root (sudo bash $0)"; }

detect_listen_ip() {
  [ -n "$ZBX_LISTENIP" ] && { printf '%s' "$ZBX_LISTENIP"; return; }
  local ip
  ip=$(ip -4 -o addr show scope global 2>/dev/null | awk '$2 ~ /^vmbr/ {print $4; exit}' | cut -d/ -f1)
  [ -n "$ip" ] || ip=$(ip route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')
  [ -n "$ip" ] || die "cannot determine the LAN address; pass --listenip"
  printf '%s' "$ip"
}

agent_version() { dpkg-query -W -f='${Version}' zabbix-agent2 2>/dev/null || true; }
agent_major()   { agent_version | sed -E 's/^([0-9]+:)?([0-9]+)\..*/\2/'; }

ensure_agent() {
  local have; have=$(agent_version)
  if [ -n "$have" ] && [ "$FORCE_INSTALL" -eq 0 ]; then
    log "zabbix-agent2 already installed: $have"
    return
  fi
  log "installing zabbix-agent2 from the distribution (no third-party repository on a hypervisor)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq -o Acquire::http::Timeout=20 || warn "apt-get update reported problems; continuing"
  apt-get install -y -qq zabbix-agent2 || die "zabbix-agent2 install failed"
  [ -n "$(agent_version)" ] || die "zabbix-agent2 is still absent after install"
  log "installed zabbix-agent2 $(agent_version)"
}

# Payloads: the collector scripts, their agent drop-in, sudoers entry and cron files. They
# live here and are published by the operator at $PAYLOAD_BASE; when this script is run from
# a checkout the copy next to it wins, so an offline node can be provisioned from a stick.
payload_get() {
  local name="$1" dest="$2" mode="$3" owner="${4:-root:root}"
  if [ -n "$PAYLOAD_DIR" ] && [ -f "$PAYLOAD_DIR/$name" ]; then
    install -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$PAYLOAD_DIR/$name" "$dest"
    return 0
  fi
  local tmp; tmp=$(mktemp)
  curl -fsS --max-time 30 "$PAYLOAD_BASE/$name" -o "$tmp" || { rm -f "$tmp"; die "cannot fetch $PAYLOAD_BASE/$name"; }
  install -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$tmp" "$dest"
  rm -f "$tmp"
}

node_type_template() {
  local kind="$1"
  case "$kind" in
    poweredge) printf '%s' "Proxmox node type PowerEdge (passive)" ;;
    desktop)   printf '%s' "Proxmox node type Desktop (passive)" ;;
    *)         printf '' ;;
  esac
}

detect_node_type() {
  case "$NODE_TYPE" in
    auto)
      if [ -e /dev/ipmi0 ] || [ -e /dev/ipmi/0 ]; then printf 'poweredge'; else printf 'desktop'; fi ;;
    *) printf '%s' "$NODE_TYPE" ;;
  esac
}

install_extras() {
  local pkgs="smartmontools lm-sensors ipmitool nvme-cli" missing=""
  local p
  for p in $pkgs; do dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || missing="$missing $p"; done
  if [ -n "$missing" ]; then
    log "installing: $missing"
    export DEBIAN_FRONTEND=noninteractive
    apt-get install -y -qq $missing || die "sensor/SMART packages failed to install"
  else
    log "sensor/SMART packages already installed"
  fi

  payload_get zbx-hwmon.py  /usr/local/bin/zbx-hwmon.py  0755
  payload_get zbx-smart.py  /usr/local/bin/zbx-smart.py  0755
  payload_get zbx-smartctl  /usr/local/bin/zbx-smartctl  0755
  payload_get zabbix-hwmon.sudoers /etc/sudoers.d/zabbix-hwmon 0440
  visudo -c -f /etc/sudoers.d/zabbix-hwmon >/dev/null || die "sudoers file is invalid: /etc/sudoers.d/zabbix-hwmon"
  install -d -m 0755 /etc/zabbix/zabbix_agent2.d
  payload_get zbx-agent-hwmon.conf /etc/zabbix/zabbix_agent2.d/hwmon.conf 0640 root:zabbix
  payload_get zbx-hwmon.cron /etc/cron.d/zbx-hwmon 0644
  payload_get zbx-smart.cron /etc/cron.d/zbx-smart 0644
  # The drive cache must survive a reboot; the collector refuses to run on a cache miss.
  install -d -m 0755 /var/lib/zbx-smart

  # Sensors need their modules loaded now and after a reboot.
  if command -v sensors-detect >/dev/null 2>&1; then
    sensors-detect --auto >/dev/null 2>&1 || warn "sensors-detect reported problems; hwmon readings may be incomplete"
  fi
  modprobe coretemp 2>/dev/null || true
  modprobe ipmi_devintf 2>/dev/null || true
  modprobe ipmi_si 2>/dev/null || true

  local t0 t1
  t0=$(date +%s)
  /usr/local/bin/zbx-smart.py --refresh >/dev/null 2>&1 || warn "drive-health refresh reported problems"
  t1=$(date +%s)
  log "drive-health cache: $((t1 - t0))s, $(stat -c%s /var/lib/zbx-smart/cache.json 2>/dev/null || echo 0) bytes"

  # Prove the agent account can read both collectors, not just root: this is the only run
  # that exercises the sudoers entry and the cache ownership.
  local hw sw n
  hw=$(sudo -u zabbix /usr/local/bin/zbx-hwmon.py discovery 2>&1) || warn "hwmon discovery failed for the zabbix user"
  n=$(printf '%s' "$hw" | python3 -c 'import json,sys; print(len(json.load(sys.stdin).get("data", [])))' 2>/dev/null || echo 0)
  log "sensors: $n reading(s) discovered"
  sw=$(sudo -u zabbix /usr/local/bin/zbx-smart.py discovery 2>&1) || warn "smart discovery failed for the zabbix user"
  n=$(printf '%s' "$sw" | python3 -c 'import json,sys; print(len(json.load(sys.stdin).get("data", [])))' 2>/dev/null || echo 0)
  log "drives: $n device(s) discovered"
}

ensure_psk() {
  local id="$1"
  install -d -m 0750 -g zabbix "$ZBX_ETC" 2>/dev/null || true
  if [ -s "$PSK_FILE" ] && [ "$FORCE_PSK" -eq 0 ]; then
    log "keeping the existing PSK at $PSK_FILE"
  else
    umask 077
    openssl rand -hex 32 > "$PSK_FILE"
    log "generated a new PSK at $PSK_FILE"
  fi
  chown root:zabbix "$PSK_FILE" 2>/dev/null || true
  chmod 0640 "$PSK_FILE"
  # the service account must be able to read it, root-only is not enough
  if command -v runuser >/dev/null 2>&1 && getent passwd zabbix >/dev/null 2>&1; then
    runuser -u zabbix -- test -r "$PSK_FILE" || die "the zabbix service account cannot read $PSK_FILE"
  fi
  log "PSK identity: $id"
}

# set_conf KEY VALUE — exactly one active assignment per key, comments untouched.
#
# A value is literal text, so it is never matched as a regex: `Include=…/*.conf` used to
# defeat a sed/grep match on `*` and append a duplicate on every run. Duplicates are
# removed rather than added to, so re-running the script converges on one line per key.
set_conf() {
  local key="$1" value="$2" file="${3:-$CONF}" tmp
  [ -f "$file" ] || : > "$file"
  [ -f "$file.orig" ] || cp -p "$file" "$file.orig" 2>/dev/null || true
  tmp=$(mktemp)
  awk -v k="$key" 'index($0, k "=") == 1 || $0 ~ "^[[:space:]]*" k "[[:space:]]*=" { next } { print }' "$file" > "$tmp"
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  cat "$tmp" > "$file"
  rm -f "$tmp"
}

configure_agent() {
  local host="$1" ip="$2" id="$3"
  [ -f "$CONF" ] || die "agent configuration not found at $CONF"
  set_conf Include        "$ZBX_ETC/zabbix_agent2.d/*.conf"
  set_conf Server         "$ZBX_SERVER"
  set_conf ServerActive   ""            # passive only: nodes cannot reach the server
  set_conf ListenIP       "$ip"
  set_conf ListenPort     "$ZBX_PORT"
  set_conf Hostname       "$host"
  set_conf TLSConnect     "unencrypted"
  set_conf TLSAccept      "psk"
  set_conf TLSPSKIdentity "$id"
  set_conf TLSPSKFile     "$PSK_FILE"
  set_conf Timeout        "10"
  log "wrote $CONF (Server=$ZBX_SERVER, ListenIP=$ip:$ZBX_PORT, TLSAccept=psk)"
}

restart_agent() {
  systemctl enable zabbix-agent2 >/dev/null 2>&1 || warn "could not enable zabbix-agent2"
  systemctl restart zabbix-agent2 || die "zabbix-agent2 failed to start (journalctl -u zabbix-agent2)"
  sleep 1
  systemctl is-active --quiet zabbix-agent2 || die "zabbix-agent2 is not active"
  log "zabbix-agent2 is active"
}

verify_local() {
  local ip="$1"
  command -v zabbix_agent2 >/dev/null 2>&1 || die "zabbix_agent2 binary missing"
  # -t prints "<key> [s|<value>]" where s means supported; anything else is a failure
  local ping; ping=$(zabbix_agent2 -c "$CONF" -t agent.ping 2>&1 | tr -d '\r')
  printf '%s\n' "$ping" | grep -q '\[s|1\]' || die "local agent key test failed: $ping"
  log "local key test: agent.ping = 1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -q ":${ZBX_PORT} " || die "agent is not listening on port $ZBX_PORT"
    log "listening on ${ip}:${ZBX_PORT}"
  fi
}

# Python bridge to the Zabbix API. Reads the token from the environment, never argv.
api_python() { python3 - "$@"; }

register_host() {
  local host="$1" ip="$2" id="$3" major="$4"
  [ -n "$ZBX_API_TOKEN" ] || die "registration needs an API token: --api-token or ZBX_API_TOKEN (or pass --no-register)"
  local kind type_template
  kind=$(detect_node_type)
  type_template=$(node_type_template "$kind")
  log "node type: $kind (template: ${type_template:-none})"
  export ZBX_API_URL ZBX_API_TOKEN ZBX_HOST="$host" ZBX_IP="$ip" ZBX_PSKID="$id" \
         ZBX_PSKFILE="${PSK_FILE_IN:-$PSK_FILE}" ZBX_GROUP="$HOST_GROUP" ZBX_MAJOR="$major" ZBX_PORT \
         ZBX_NODE_TEMPLATE="$type_template"
  api_python <<'PY' || die "registration failed"
import json, os, sys, urllib.request

url   = os.environ["ZBX_API_URL"]
token = os.environ["ZBX_API_TOKEN"]
host  = os.environ["ZBX_HOST"]
ip    = os.environ["ZBX_IP"]
pskid = os.environ["ZBX_PSKID"]
group = os.environ["ZBX_GROUP"]
major = os.environ["ZBX_MAJOR"] or "7"
port  = os.environ["ZBX_PORT"]
psk   = open(os.environ["ZBX_PSKFILE"]).read().strip()
if len(psk) < 32:
  sys.exit("PSK at %s is too short (%d chars)" % (os.environ["ZBX_PSKFILE"], len(psk)))

def call(method, params, ident=1):
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": ident}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json-rpc"})
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=20) as r:
        payload = json.loads(r.read().decode())
    if "error" in payload:
        sys.exit("API error in %s: %s" % (method, payload["error"].get("data", payload["error"])))
    return payload["result"]

# host group
groups = call("hostgroup.get", {"filter": {"name": [group]}, "output": ["groupid"]})
if groups:
    gid = groups[0]["groupid"]
else:
    gid = call("hostgroup.create", {"name": group})["groupids"][0]
    print("created host group %r" % group)

# passive template family: "Linux by Zabbix agent" with an optional version suffix
templates = call("template.get", {"output": ["templateid", "host", "name"]})
import re
cands = []
for t in templates:
    m = re.match(r"^Linux by Zabbix agent(?: (\d+))?$", t["host"])
    if m:
        cands.append((int(m.group(1) or 0), t["templateid"], t["host"]))
if not cands:
    sys.exit("no passive 'Linux by Zabbix agent' template found on this server")
usable = [c for c in cands if c[0] <= int(major)] or [min(cands)]
pick = max(usable)
print("template: %s" % pick[2])

# Proxmox-specific templates. The type template links the baseline (network, disks,
# filesystems, sensors) by template linkage, so a node links exactly one type template plus
# drive health; linking the baseline as well would duplicate every item.
want = [os.environ.get("ZBX_NODE_TEMPLATE", "").strip(), "Proxmox drive health (passive)"]
# A template's visible name may carry a suffix its technical name does not
# ("Proxmox drive health (passive)" vs "... health passive"), so match both.
by_name = {}
for t in templates:
    by_name.setdefault(t["host"], t["templateid"])
    by_name.setdefault(t.get("name", t["host"]), t["templateid"])
extra = []
for name in [w for w in want if w]:
    if name in by_name:
        extra.append(by_name[name])
        print("template: %s" % name)
    else:
        print("warning: template %r not found on this server, not linking it" % name)

payload = {
    "host": host,
    "name": host,
    "groups": [{"groupid": gid}],
    "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": ip, "dns": "", "port": port}],
    "templates": [{"templateid": t} for t in [pick[1]] + extra],
    # Passive checks are opened BY the server, so the encryption it uses towards the
    # agent is tls_connect. tls_accept only governs connections the agent opens, and
    # these nodes never open any. Getting these two the wrong way round makes the
    # server poll in clear text while the agent demands PSK:
    #   "failed to read request from <source>: cannot accept unencrypted connection"
    "tls_connect": 2,
    "tls_accept": 1,
    "tls_psk_identity": pskid,
    "tls_psk": psk,
    "inventory_mode": 1,
    "status": 0,
    "description": "Proxmox VE node, passive checks (agent %s.x)" % major,
}

existing = call("host.get", {"filter": {"host": [host]}, "output": ["hostid"],
                             "selectInterfaces": ["interfaceid", "ip", "port"]})
if existing:
    hostid = existing[0]["hostid"]
    current = call("host.get", {"hostids": [hostid], "output": ["hostid"],
                                "selectParentTemplates": ["templateid"]})
    linked = {t["templateid"] for t in current[0].get("parentTemplates", [])}
    linked.add(pick[1])
    linked.update(extra)
    payload.pop("host")
    payload["hostid"] = hostid
    payload["templates"] = [{"templateid": t} for t in sorted(linked)]
    # An existing interface must be updated in place: template items are bound to its
    # interfaceid, and replacing the object fails with
    # 'Interface is linked to item "..."'.
    have = existing[0].get("interfaces") or []
    if have:
        payload["interfaces"][0]["interfaceid"] = have[0]["interfaceid"]
    call("host.update", payload)
    print("updated host %s (hostid %s, interface %s)" % (host, hostid, have[0]["interfaceid"] if have else "new"))
else:
    hostid = call("host.create", payload)["hostids"][0]
    print("created host %s (hostid %s)" % (host, hostid))

back = call("host.get", {"hostids": [hostid], "output": ["host", "tls_connect", "tls_accept"],
                         "selectInterfaces": ["ip", "port", "type", "main"],
                         "selectParentTemplates": ["host"]})
h = back[0]
ifaces = h.get("interfaces", [])
if not ifaces:
    sys.exit("host has no interface: passive checks cannot work")
if str(h.get("tls_connect")) != "2":
    sys.exit("host tls_connect is %s, expected 2 (PSK towards the agent)" % h.get("tls_connect"))
print("interfaces: %s:%s (type %s, main %s)" % (ifaces[0]["ip"], ifaces[0]["port"],
                                                ifaces[0]["type"], ifaces[0]["main"]))
print("templates: %s" % ", ".join(t["host"] for t in h.get("parentTemplates", [])))
print("tls_connect=2 (server polls with PSK), tls_accept=%s (agent never initiates)" % h.get("tls_accept"))
print("VERIFY FROM THE ZABBIX SERVER: zabbix_get -s %s -k agent.ping  -> should print 1" % ip)
PY
}

self_test() {
  [ -n "$ZBX_API_TOKEN" ] || die "self-test needs an API token (--api-token / ZBX_API_TOKEN)"
  local ip; ip=$(detect_listen_ip)
  log "self-test: creating a throwaway host, reading it back, deleting it"
  export ZBX_API_URL ZBX_API_TOKEN ZBX_IP="$ip" ZBX_PORT
  api_python <<'PY' || die "self-test failed"
import json, os, sys, urllib.request

url   = os.environ["ZBX_API_URL"]
token = os.environ["ZBX_API_TOKEN"]
ip    = os.environ["ZBX_IP"]
port  = os.environ["ZBX_PORT"]
name  = "onboard-selftest-node-pasive"

def call(method, params):
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json-rpc"})
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=20) as r:
        payload = json.loads(r.read().decode())
    if "error" in payload:
        sys.exit("API error in %s: %s" % (method, payload["error"].get("data", payload["error"])))
    return payload["result"]

groups = call("hostgroup.get", {"filter": {"name": ["Proxmox nodes"]}, "output": ["groupid"]})
gid = groups[0]["groupid"] if groups else call("hostgroup.create", {"name": "Proxmox nodes"})["groupids"][0]
created = None
try:
    created = call("host.create", {
        "host": name, "name": name, "groups": [{"groupid": gid}],
        "interfaces": [{"type": 1, "main": 1, "useip": 1, "ip": ip, "dns": "", "port": port}],
        "tls_connect": 2, "tls_accept": 1, "tls_psk_identity": name + "-PSK",
        "tls_psk": "0" * 64, "status": 0, "inventory_mode": 1,
    })["hostids"][0]
    back = call("host.get", {"hostids": [created], "output": ["tls_connect"],
                             "selectInterfaces": ["ip", "port"]})[0]
    assert back["interfaces"], "no interface stored"
    assert str(back["tls_connect"]) == "2", "tls_connect not PSK"
    print("self-test: create/read/delete path is sound (interface %s:%s, tls_connect=2)"
          % (back["interfaces"][0]["ip"], back["interfaces"][0]["port"]))
finally:
    if created:
        call("host.delete", [created])
        print("self-test: throwaway host deleted")
PY
}

main() {
  local host env_host
  host="${HOST_OVERRIDE:-$(hostname -s)}"
  local ip id major
  ip=$(detect_listen_ip)
  id="${PSK_ID_OVERRIDE:-${host}-PSK}"

  # --self-test touches nothing on the host, so it must not require root: it is what
  # makes the API path reviewable before the script runs as root anywhere.
  if [ "$SELF_TEST" -eq 1 ]; then self_test; exit 0; fi

  if [ "$REGISTER_ONLY" -eq 1 ]; then
    [ -n "$PSK_FILE_IN" ] || die "--register-only needs --psk-file (copy it from the node)"
    [ -r "$PSK_FILE_IN" ] || die "cannot read PSK file: $PSK_FILE_IN"
    # The probe reads the machine this script runs on, which is not the node here.
    [ "$NODE_TYPE" != "auto" ] || die "--register-only cannot detect the node's hardware: pass --node-type poweredge|desktop|none"
    local vmajor; vmajor="${ZBX_AGENT_MAJOR:-7}"
    register_host "$host" "$ip" "$id" "$vmajor"
    exit 0
  fi

  require_root
  log "host=$host ip=$ip passive-source=$ZBX_SERVER port=$ZBX_PORT"

  ensure_agent
  major=$(agent_major)
  log "agent major: $major (templates select the passive family at or below this)"

  ensure_psk "$id"
  configure_agent "$host" "$ip" "$id"

  if [ "$EXTRAS" -eq 1 ]; then
    install_extras
  else
    warn "--no-extras: sensors and drive health were not installed"
  fi

  restart_agent
  verify_local "$ip"

  if [ "$REGISTER" -eq 0 ]; then
    warn "--no-register: host not registered with Zabbix"
    printf '\nManual checklist:\n  host:        %s\n  interface:   agent %s:%s (passive)\n  templates:   Linux by Zabbix agent (%s), %s, Proxmox drive health (passive)\n  PSK identity: %s\n  Server=      %s\n' \
      "$host" "$ip" "$ZBX_PORT" "$major" "$(node_type_template "$(detect_node_type)")" "$id" "$ZBX_SERVER"
    exit 0
  fi

  register_host "$host" "$ip" "$id" "$major"
  log "done: $host is registered for passive checks; the server must be the one to poll"
}

main "$@"
