#!/usr/bin/env bash
# onboarding.sh - Zabbix agent 2 onboarding: install, configure, register in Zabbix via API
#
# One-liner (serve this file yourself; it is not published from the PXE root):
#   curl -fsSL http://<your-webroot>/onboarding.sh | sudo bash -s --
#
# Usage: sudo bash onboarding.sh [options]
#   --api-url URL            Zabbix frontend API (default http://100.88.240.99:8080/api_jsonrpc.php)
#   --api-token TOKEN        Zabbix API token (env ZBX_API_TOKEN; required to register)
#   --server-active H:P      Zabbix server for active checks (default 100.88.240.99:10051)
#   --server IP              Allowed passive source (default 127.0.0.1)
#   --listenip IP            Agent listen IP (default 127.0.0.1)
#   --hostname NAME          Override hostname -s (also the Zabbix host name)
#   --visible-name NAME      Zabbix visible name (default "<host> (<platform>)")
#   --host-group NAME        Zabbix host group (default "Linux servers")
#   --template NAME          Extra template to link (repeatable)
#   --description TEXT       Host description in Zabbix (kept when omitted on update)
#   --psk-identity ID        Override <hostname>-PSK
#   --tls-accept VALUE       Also set TLSAccept= (e.g. psk)
#   --agent-source MODE      auto|distro|zabbix (default auto)
#                            auto: Kali -> distro, Debian/Ubuntu -> Zabbix repo
#   --force                  Rotate PSK even if it exists
#   --force-install          Redo repo/apt install even if agent is installed
#   --full-update            Update ALL apt repos (default: Zabbix repo only)
#   --no-docker-group        Skip docker group + docker plugin config
#   --no-portainer           Skip Portainer agent container
#   --no-gpu                 Do not look for / link NVIDIA GPU monitoring
#   --no-hw-sensors          Do not install / link hardware sensor monitoring
#   --no-register            Do not call the Zabbix API (prints manual checklist)
#   --portainer-bind-ip IP   Override Tailscale IP detection for -p binding
#   --portainer-version VER  Portainer agent image tag (default 2.45.3)
#   --pause                  Wait for Enter after printing the summary
#   --self-test              Verify API + template wiring (creates and deletes a throwaway host), then exit
set -Eeuo pipefail
export DEBIAN_FRONTEND=noninteractive
export NEEDRESTART_MODE=a
export NEEDRESTART_SUSPEND=1

ZBX_API_URL="${ZBX_API_URL:-http://100.88.240.99:8080/api_jsonrpc.php}"
# No token is stored here: pass --api-token or export ZBX_API_TOKEN. A committed
# token is a credential in a public repository, and this file used to carry one.
ZBX_API_TOKEN="${ZBX_API_TOKEN:-}"
ZBX_SERVER_ACTIVE="${ZBX_SERVER_ACTIVE:-100.88.240.99:10051}"
ZBX_SERVER="${ZBX_SERVER:-127.0.0.1}"
ZBX_LISTENIP="${ZBX_LISTENIP:-127.0.0.1}"
HOST_OVERRIDE=""; PSK_ID_OVERRIDE=""; TLS_ACCEPT=""; VISIBLE_NAME=""
HOST_GROUP="${HOST_GROUP:-Linux servers}"
PORTAINER_BIND_IP=""; PORTAINER_VERSION="${PORTAINER_VERSION:-2.45.3}"
VERIFY_TIMEOUT="${VERIFY_TIMEOUT:-180}"
FORCE=0; PAUSE=0; FORCE_INSTALL=0; FULL_UPDATE=0; SELFTEST=0; REGISTER=1
GPU=1; HW_SENSORS=1
DOCKER_GROUP=1; PORTAINER=1; AGENT_SOURCE=auto
EXTRA_TEMPLATES=()

CONF=/etc/zabbix/zabbix_agent2.conf
PSK_FILE=/etc/zabbix/agent2.psk
PLUGIN_DIR=/etc/zabbix/zabbix_agent2.d/plugins.d
PLUGIN_CONF="$PLUGIN_DIR/docker.conf"
AGENT_D_DIR=/etc/zabbix/zabbix_agent2.d
SENSOR_HELPER=/usr/local/lib/zabbix/hw_sensors.py
SENSOR_CONF="$AGENT_D_DIR/userparameter_hw_sensors.conf"
SENSOR_TEMPLATE_NAME="Linux hardware sensors by Zabbix agent 2 active"

APT_OPTS=(
  -o Dpkg::Use-Pty=0
  -o Dpkg::Options::=--force-confdef
  -o Dpkg::Options::=--force-confold
  -o DPkg::Lock::Timeout=120
)
APT_NET_OPTS=(
  -o Acquire::ForceIPv4=true
  -o Acquire::http::Timeout=15
  -o Acquire::https::Timeout=15
  -o Acquire::Retries=1
)
DPKG_OPTS=( --force-confdef --force-confold )

# ---------------- logging ----------------
TS()   { date '+%H:%M:%S'; }
log()  { printf '%s \033[1;34m==>\033[0m %s\n' "$(TS)" "$*"; }
warn() { printf '%s \033[1;33m[WARN]\033[0m %s\n' "$(TS)" "$*" >&2; }
die()  { printf '%s \033[1;31m[FAIL]\033[0m %s\n' "$(TS)" "$*" >&2; exit 1; }
trap 'rc=$?; printf "\n%s \033[1;31m[FAIL]\033[0m exit %s at line %s: %s\n" "$(TS)" "$rc" "$LINENO" "$BASH_COMMAND" >&2' ERR

STEP=0; T0=$SECONDS; STEP_T0=$SECONDS
stage() {
  STEP=$((STEP+1)); STEP_T0=$SECONDS
  printf '\n%s \033[1;36m──── STEP %d: %s ────\033[0m\n' "$(TS)" "$STEP" "$*"
}
stage_done() {
  printf '%s \033[1;32m  ✓\033[0m STEP %d complete (%ds, total %ds)\n' \
    "$(TS)" "$STEP" "$(( SECONDS - STEP_T0 ))" "$(( SECONDS - T0 ))"
}
run() {
  local tmo="$1" label="$2"; shift 2
  [[ "${1:-}" == "--" ]] && shift
  printf '%s   $ %s\n' "$(TS)" "$*"
  local s=$SECONDS rc=0
  timeout --signal=INT --kill-after=10 "$tmo" "$@" < /dev/null || rc=$?
  if [[ $rc -ne 0 ]]; then
    if [[ $rc -eq 124 || $rc -eq 137 ]]; then
      die "$label TIMED OUT after ${tmo}s — command: $*"
    fi
    die "$label failed (rc=$rc) — command: $*"
  fi
  printf '%s   ↳ %s ok (%ds)\n' "$(TS)" "$label" "$(( SECONDS - s ))"
}

docker_ok() {
  command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1
}

check_key() {
  local key="$1" desc="$2" out rc=0
  out=$(timeout 30 zabbix_agent2 -t "$key" -c "$CONF" 2>&1) || rc=$?
  if [[ $rc -ne 0 ]] || [[ $out == *"ZBX_NOTSUPPORTED"* ]] || [[ $out == *"Unknown metric"* ]]; then
    printf '  \033[1;33m✗\033[0m %-42s %s\n' "$key" "${out##*$'\n'}"
    return 1
  fi
  printf '  \033[1;32m✓\033[0m %-42s %s\n' "$key" "$desc"
  return 0
}

usage() {
  cat <<'USAGE'
onboarding.sh - Zabbix agent 2 onboarding: install, configure, register via API

One-liner:
  curl -fsSL http://192.168.2.119/onboarding.sh | sudo bash -s --

Options:
  --api-url URL            Zabbix frontend API (default http://100.88.240.99:8080/api_jsonrpc.php)
  --api-token TOKEN        Zabbix API token (env ZBX_API_TOKEN; required to register)
  --server-active H:P      Zabbix server for active checks (default 100.88.240.99:10051)
  --server IP              Allowed passive source (default 127.0.0.1)
  --listenip IP            Agent listen IP (default 127.0.0.1)
  --hostname NAME          Override hostname -s (also the Zabbix host name)
  --visible-name NAME      Zabbix visible name (default "<host> (<platform>)")
  --host-group NAME        Zabbix host group (default "Linux servers")
  --template NAME          Extra template to link (repeatable)
  --description TEXT       Host description in Zabbix (kept when omitted on update)
  --psk-identity ID        Override <hostname>-PSK
  --tls-accept VALUE       Also set TLSAccept= (e.g. psk)
  --agent-source MODE      auto|distro|zabbix (default auto)
  --force                  Rotate PSK even if it exists
  --force-install          Redo repo/apt install even if agent is installed
  --full-update            Update ALL apt repos (default: Zabbix repo only)
  --no-docker-group        Skip docker group + docker plugin config
  --no-portainer           Skip Portainer agent container
  --no-gpu                 Do not look for / link NVIDIA GPU monitoring
  --no-hw-sensors          Do not install / link hardware sensor monitoring
  --no-register            Do not call the Zabbix API (prints manual checklist)
  --portainer-bind-ip IP   Override Tailscale IP detection for -p binding
  --portainer-version VER  Portainer agent image tag (default 2.45.3)
  --pause                  Wait for Enter after printing the summary
  --self-test              Verify API + template wiring (creates and deletes a throwaway
                           host), then exit. No root, no system changes.
USAGE
}

# ---------------- args ----------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --api-url)            ZBX_API_URL="$2";       shift 2 ;;
    --api-token)          ZBX_API_TOKEN="$2";     shift 2 ;;
    --server-active)      ZBX_SERVER_ACTIVE="$2"; shift 2 ;;
    --server)             ZBX_SERVER="$2";        shift 2 ;;
    --listenip)           ZBX_LISTENIP="$2";      shift 2 ;;
    --hostname)           HOST_OVERRIDE="$2";     shift 2 ;;
    --visible-name)       VISIBLE_NAME="$2";      shift 2 ;;
    --host-group)         HOST_GROUP="$2";        shift 2 ;;
    --template)           EXTRA_TEMPLATES+=("$2"); shift 2 ;;
    --description)        DESCRIPTION_OVERRIDE="$2"; shift 2 ;;
    --psk-identity)       PSK_ID_OVERRIDE="$2";   shift 2 ;;
    --tls-accept)         TLS_ACCEPT="$2";        shift 2 ;;
    --agent-source)       AGENT_SOURCE="$2";      shift 2 ;;
    --portainer-bind-ip)  PORTAINER_BIND_IP="$2"; shift 2 ;;
    --portainer-version)  PORTAINER_VERSION="$2"; shift 2 ;;
    --force)              FORCE=1;                shift ;;
    --force-install)      FORCE_INSTALL=1;        shift ;;
    --full-update)        FULL_UPDATE=1;          shift ;;
    --no-docker-group)    DOCKER_GROUP=0;         shift ;;
    --no-portainer)       PORTAINER=0;            shift ;;
    --no-gpu)             GPU=0;                  shift ;;
    --no-hw-sensors)      HW_SENSORS=0;           shift ;;
    --no-register)        REGISTER=0;             shift ;;
    --pause)              PAUSE=1;                shift ;;
    --self-test)          SELFTEST=1;             shift ;;
    -h|--help)            usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

case "$AGENT_SOURCE" in auto|distro|zabbix) ;; *) die "--agent-source must be auto|distro|zabbix" ;; esac

# ---------------- runtime helpers (API client + hwmon collector) ----------------
RUNTIME_DIR=$(mktemp -d /tmp/onboard-zabbix.XXXXXX)
chmod 700 "$RUNTIME_DIR"
cleanup_runtime() { [[ -d $RUNTIME_DIR ]] && rm -rf "$RUNTIME_DIR"; }
trap 'cleanup_runtime' EXIT

write_api_client() {
  cat > "$RUNTIME_DIR/zbx_api.py" <<'ZBXAPI'
#!/usr/bin/env python3
"""Zabbix JSON-RPC client for onboarding.sh (stdlib only)."""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "http://100.88.240.99:8080/api_jsonrpc.php"
SENSOR_TYPES = ("temp", "fan", "in", "curr", "power", "energy", "humidity")
SENSOR_TEMPLATE = "Linux hardware sensors by Zabbix agent 2 active"


class ApiError(RuntimeError):
    pass


class Client(object):
    def __init__(self, url, token, timeout=25.0):
        self.url = url
        self.token = token
        self.timeout = timeout

    def call(self, method, params=None):
        body = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params if params is not None else {},
            "id": 1,
        }
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json-rpc",
                "Authorization": "Bearer " + self.token,
            },
        )
        try:
            raw = urllib.request.urlopen(req, timeout=self.timeout).read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            raise ApiError("HTTP %s from %s: %s" % (exc.code, self.url, detail))
        except urllib.error.URLError as exc:
            raise ApiError("cannot reach %s: %s" % (self.url, exc.reason))
        except OSError as exc:
            raise ApiError("cannot reach %s: %s" % (self.url, exc))
        try:
            doc = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise ApiError("non-JSON response from %s: %r" % (self.url, raw[:200]))
        if "error" in doc:
            err = doc["error"]
            raise ApiError("%s failed: %s%s" % (method, err.get("message"),
                                                (": " + str(err.get("data"))) if err.get("data") else ""))
        return doc.get("result")


def log(msg):
    print("[zabbix] %s" % msg)
    sys.stdout.flush()


def one(result):
    return result[0] if result else None


def parse_version(text):
    match = re.search(r"(\d+(?:\.\d+)?)", text or "")
    if not match:
        return None
    return float(match.group(1))


def pick_template(client, patterns, agent_major, label):
    """Pick the newest template variant whose version suffix fits the agent."""
    templates = client.call("template.get", {"output": ["templateid", "host"]})
    best = None
    best_ver = None
    generic = None
    for regex in patterns:
        match_re = re.compile(regex)
        for tpl in templates:
            match = match_re.match(tpl["host"])
            if not match:
                continue
            suffix = match.group(1) if match.groups() else None
            if suffix is None:
                if generic is None:
                    generic = tpl
                continue
            ver = parse_version(suffix)
            if ver is None:
                continue
            if agent_major is not None and ver > float(agent_major):
                continue
            if best_ver is None or ver > best_ver:
                best, best_ver = tpl, ver
    chosen = best if best else generic
    if chosen is None:
        log("no %s template found on the server (looked for %s)"
            % (label, " / ".join(patterns)))
    return chosen


def resolve_template_set(client, agent_major, docker, gpu, sensors, extra):
    chosen = []
    linux = pick_template(client, [r"^Linux by Zabbix agent active(?: (\d+(?:\.\d+)?))?$"],
                          agent_major, "Linux")
    if linux is None:
        raise ApiError("no active-check Linux template available; refusing to create a "
                       "host whose items would all be unsupported")
    chosen.append(linux)

    if docker:
        tpl = pick_template(client, [r"^Docker by Zabbix agent 2 active(?: (\d+(?:\.\d+)?))?$"],
                            agent_major, "Docker (active)")
        if tpl:
            chosen.append(tpl)
        else:
            log("WARN no active-check Docker template on the server — docker metrics skipped")
    if gpu:
        tpl = pick_template(client, [r"^Nvidia by Zabbix agent 2 active(?: (\d+(?:\.\d+)?))?$"],
                            agent_major, "NVIDIA (active)")
        if tpl:
            chosen.append(tpl)
        else:
            log("WARN no active-check NVIDIA template on the server — GPU metrics skipped")
    if sensors:
        tpl = one(client.call("template.get", {"output": ["templateid", "host"],
                                               "filter": {"host": SENSOR_TEMPLATE}}))
        if tpl:
            chosen.append(tpl)
        else:
            raise ApiError("hardware sensor template '%s' is missing; run "
                           "'onboarding.sh --self-test' or remove --no-hw-sensors" % SENSOR_TEMPLATE)

    for name in extra:
        tpl = one(client.call("template.get", {"output": ["templateid", "host"],
                                               "filter": {"host": name}}))
        if tpl is None:
            raise ApiError("extra template '%s' does not exist on the server" % name)
        chosen.append(tpl)

    seen = set()
    unique = []
    for tpl in chosen:
        if tpl["templateid"] in seen:
            continue
        seen.add(tpl["templateid"])
        unique.append(tpl)
    return unique


def ensure_host_group(client, name):
    group = one(client.call("hostgroup.get", {"output": ["groupid"],
                                              "filter": {"name": name}}))
    if group:
        return group["groupid"], False
    created = client.call("hostgroup.create", {"name": name})
    return created["groupids"][0], True


def ensure_host(args):
    client = args.client
    groupid, group_created = ensure_host_group(client, args.group)
    if group_created:
        log("created host group '%s'" % args.group)

    templates = resolve_template_set(client, args.agent_major, args.docker, args.gpu,
                                     args.sensors,
                                     [t for t in (args.extra_templates or "").split(",") if t])

    psk = ""
    if args.psk_file:
        with open(args.psk_file, "r", encoding="utf-8") as handle:
            psk = handle.read().strip()
    if args.psk_identity and not psk:
        raise ApiError("--psk-identity given without a readable --psk-file")

    existing = one(client.call("host.get", {
        "output": ["hostid", "host", "name"],
        "filter": {"host": args.host},
        "selectParentTemplates": ["templateid", "host"],
    }))

    if existing:
        hostid = existing["hostid"]
        current = [t["templateid"] for t in existing.get("parentTemplates", [])]
        merged = sorted(set(current) | set(t["templateid"] for t in templates))
        payload = {
            "hostid": hostid,
            "tls_connect": 1,
            "tls_accept": 2,
            "templates": [{"templateid": tid} for tid in merged],
        }
        if args.psk_identity:
            payload["tls_psk_identity"] = args.psk_identity
            payload["tls_psk"] = psk
        if args.visible:
            payload["name"] = args.visible
        if args.description:
            payload["description"] = args.description
        client.call("host.update", payload)
        added = [t["host"] for t in templates if t["templateid"] not in current]
        log("host '%s' exists (hostid %s): encryption and templates enforced" % (args.host, hostid))
        if added:
            log("newly linked: %s" % ", ".join(added))
        print("RESULT=updated")
    else:
        payload = {
            "host": args.host,
            "name": args.visible or args.host,
            "groups": [{"groupid": groupid}],
            "interfaces": [],
            "status": 0,
            "inventory_mode": 1,
            "tls_connect": 1,
            "tls_accept": 2,
            "description": args.description or (
                "Onboarded automatically by onboarding.sh: Zabbix agent 2, active checks only "
                "(no agent interface), PSK inbound."),
            "templates": [{"templateid": t["templateid"]} for t in templates],
        }
        if args.psk_identity:
            payload["tls_psk_identity"] = args.psk_identity
            payload["tls_psk"] = psk
        hostid = client.call("host.create", payload)["hostids"][0]
        log("created host '%s' (hostid %s) in group '%s'" % (args.host, hostid, args.group))
        print("RESULT=created")

    log("templates: %s" % ", ".join(t["host"] for t in templates))
    print("HOSTID=%s" % hostid)
    print("TEMPLATES=%s" % ",".join(t["host"] for t in templates))
    return 0


def show_host(args):
    client = args.client
    host = one(client.call("host.get", {
        "output": ["hostid", "host", "name", "status", "tls_connect", "tls_accept",
                   "active_available", "inventory_mode", "description"],
        "filter": {"host": args.host},
        "selectParentTemplates": ["host"],
        "selectInterfaces": ["ip", "port", "type"],
    }))
    if not host:
        log("host '%s' is not registered" % args.host)
        print("FOUND=0")
        return 1
    log("hostid=%s name=%r status=%s tls_connect=%s tls_accept=%s active_available=%s" % (
        host["hostid"], host["name"], host["status"], host["tls_connect"],
        host["tls_accept"], host.get("active_available")))
    log("templates: %s" % (", ".join(t["host"] for t in host.get("parentTemplates", [])) or "(none)"))
    log("interfaces: %s" % len(host.get("interfaces", [])))
    print("FOUND=1")
    print("HOSTID=%s" % host["hostid"])
    print("ACTIVE_AVAILABLE=%s" % host.get("active_available"))
    print("TEMPLATES=%s" % ",".join(t["host"] for t in host.get("parentTemplates", [])))
    return 0


def delete_host(args):
    client = args.client
    host = one(client.call("host.get", {"output": ["hostid"], "filter": {"host": args.host}}))
    if not host:
        log("host '%s' already absent" % args.host)
        return 0
    client.call("host.delete", [host["hostid"]])
    log("deleted host '%s' (hostid %s)" % (args.host, host["hostid"]))
    return 0


def ping(args):
    version = args.client.call("apiinfo.version")
    hosts = args.client.call("host.get", {"countOutput": True})
    templates = args.client.call("template.get", {"countOutput": True})
    log("server %s API version %s — token sees %s hosts, %s templates"
        % (args.client.url, version, hosts, templates))
    print("VERSION=%s" % version)
    return 0


def ensure_rule(client, tid, key, name, description):
    rule = one(client.call("discoveryrule.get", {
        "output": ["itemid"],
        "filter": {"hostid": tid, "key_": key},
    }))
    if rule:
        client.call("discoveryrule.update", {"itemid": rule["itemid"], "delay": "1h",
                                             "lifetime": "30d", "status": 0})
        return rule["itemid"], False
    rid = client.call("discoveryrule.create", {
        "name": name,
        "key_": key,
        "hostid": tid,
        "type": 7,
        "delay": "1h",
        "lifetime": "30d",
        "status": 0,
        "description": description,
    })["itemids"][0]
    return rid, True


def ensure_proto(client, tid, rid, key, name, units, description):
    proto = one(client.call("itemprototype.get", {
        "output": ["itemid"],
        "filter": {"hostid": tid, "key_": key},
    }))
    if proto:
        return proto["itemid"], False
    pid = client.call("itemprototype.create", {
        "name": name,
        "key_": key,
        "hostid": tid,
        "ruleid": rid,
        "type": 7,
        "value_type": 0,
        "units": units,
        "delay": "1m",
        "history": "7d",
        "trends": "365d",
        "description": description,
    })["itemids"][0]
    return pid, True


def ensure_sensor_template(args):
    client = args.client
    group = one(client.call("templategroup.get", {
        "output": ["groupid"],
        "filter": {"name": "Templates/Operating systems"},
    })) or one(client.call("templategroup.get", {"output": ["groupid"],
                                                 "filter": {"name": "Templates"}}))

    tpl = one(client.call("template.get", {"output": ["templateid"],
                                           "filter": {"host": SENSOR_TEMPLATE}}))
    if tpl:
        tid = tpl["templateid"]
        log("sensor template already present (templateid %s)" % tid)
    else:
        payload = {
            "host": SENSOR_TEMPLATE,
            "name": SENSOR_TEMPLATE,
            "description": (
                "Linux hardware sensors read from /sys/class/hwmon by the hw_sensors.py user "
                "parameters: fans, voltage, current, power, energy and humidity on "
                "hw.sensor.value[], temperatures on hw.sensor.temp[].\n"
                "Maintained by onboarding.sh - re-running the script keeps this in sync."
            ),
        }
        if group:
            payload["groups"] = [{"groupid": group["groupid"]}]
        tid = client.call("template.create", payload)["templateids"][0]
        log("created sensor template (templateid %s)" % tid)

    # Two rules on purpose: trigger prototypes inherit the LLD rule of the item prototype they
    # reference and cannot be filtered per sensor type, so temperatures live in their own rule.
    rid_all, created = ensure_rule(client, tid, "hw.sensors.discovery", "Hardware sensors discovery",
                                   "Non-temperature hwmon sensors: fans, voltage, current, power, "
                                   "energy, humidity.")
    log("discovery rule hw.sensors.discovery %s (itemid %s)"
        % ("created" if created else "present", rid_all))
    rid_temp, created = ensure_rule(client, tid, "hw.sensors.temp.discovery",
                                    "Hardware temperature discovery",
                                    "Temperature sensors from /sys/class/hwmon.")
    log("discovery rule hw.sensors.temp.discovery %s (itemid %s)"
        % ("created" if created else "present", rid_temp))

    _, created = ensure_proto(client, tid, rid_all, "hw.sensor.value[{#SENSOR_PATH}]",
                              "{#SENSOR_NAME} ({#SENSOR_UNIT})", "{#SENSOR_UNIT}",
                              "hwmon reading scaled to the unit reported by the discovery rule.")
    log("item prototype hw.sensor.value[...] %s" % ("created" if created else "present"))
    _, created = ensure_proto(client, tid, rid_temp, "hw.sensor.temp[{#SENSOR_PATH}]",
                              "{#SENSOR_NAME}", "\u00b0C",
                              "hwmon temperature reading in degrees Celsius.")
    log("item prototype hw.sensor.temp[...] %s" % ("created" if created else "present"))

    # thresholds live on the template so one edit retunes every host
    wanted_macros = {"{$TEMP.MAX.WARN}": "85", "{$TEMP.MAX.CRIT}": "100"}
    existing_macros = client.call("usermacro.get", {"output": ["macro", "value"],
                                                   "hostids": tid, "resolve": False})
    have = dict((m["macro"], m["value"]) for m in existing_macros)
    missing = dict((k, v) for k, v in wanted_macros.items() if k not in have)
    if missing:
        merged = existing_macros + [{"macro": k, "value": v} for k, v in missing.items()]
        client.call("template.update", {
            "templateid": tid,
            "macros": [{"macro": m["macro"], "value": m["value"]} for m in merged],
        })
        log("added template macros: %s" % ", ".join(sorted(missing)))

    expr_key = "hw.sensor.temp[{#SENSOR_PATH}]"
    existing_triggers = client.call("triggerprototype.get", {
        "output": ["triggerid", "description", "expression"],
        "hostids": tid,
    })
    by_description = dict((t["description"], t) for t in existing_triggers)
    for severity, macro, label in ((2, "{$TEMP.MAX.WARN}", "high"),
                                   (4, "{$TEMP.MAX.CRIT}", "critical")):
        description = "Temperature {#SENSOR_NAME} is %s (> %s)" % (label, macro)
        expression = "avg(/%s/%s,5m)>%s" % (SENSOR_TEMPLATE, expr_key, macro)
        current = by_description.get(description)
        if current and expr_key in (current.get("expression") or ""):
            continue
        if current:
            client.call("triggerprototype.update", {"triggerid": current["triggerid"],
                                                    "expression": expression,
                                                    "priority": severity})
            log("updated trigger prototype expression: %s" % description)
            continue
        client.call("triggerprototype.create", {
            "description": description,
            "expression": expression,
            "priority": severity,
        })
        log("created trigger prototype: %s" % description)

    print("TEMPLATEID=%s" % tid)
    print("RULEID=%s" % rid_all)
    return 0


def host_items(args):
    client = args.client
    host = one(client.call("host.get", {"output": ["hostid"], "filter": {"host": args.host}}))
    if not host:
        raise ApiError("host '%s' is not registered" % args.host)
    items = client.call("item.get", {
        "output": ["key_", "name", "units", "lastvalue", "state", "error", "status"],
        "hostids": [host["hostid"]],
        "search": {"key_": args.search},
        "sortfield": "key_",
        "limit": 500,
    })
    active = [i for i in items if i.get("status") == "0"]
    log("items matching '%s': %d enabled" % (args.search, len(active)))
    for item in active[:args.preview]:
        log("  %-52s units=%-3s last=%s%s" % (
            item["key_"], item.get("units") or "-", item.get("lastvalue") or "-",
            "" if item.get("state") == "0" else " ERROR:" + (item.get("error") or "?")))
    print("COUNT=%d" % len(active))
    return 0 if active else 1


def main(argv):
    parser = argparse.ArgumentParser(prog="zbx_api.py")
    parser.add_argument("--url", default=os.environ.get("ZBX_API_URL", DEFAULT_URL))
    parser.add_argument("--token", default=os.environ.get("ZBX_API_TOKEN", ""))
    parser.add_argument("--timeout", type=float, default=25.0)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("ping")

    host = sub.add_parser("host-ensure")
    host.add_argument("--host", required=True)
    host.add_argument("--visible", default="")
    host.add_argument("--group", default="Linux servers")
    host.add_argument("--agent-major", type=float, default=8)
    host.add_argument("--docker", action="store_true")
    host.add_argument("--gpu", action="store_true")
    host.add_argument("--sensors", action="store_true")
    host.add_argument("--extra-templates", default="")
    host.add_argument("--psk-identity", default="")
    host.add_argument("--psk-file", default="")
    host.add_argument("--description", default="")

    show = sub.add_parser("host-show")
    show.add_argument("--host", required=True)

    deleted = sub.add_parser("host-delete")
    deleted.add_argument("--host", required=True)

    items = sub.add_parser("host-items")
    items.add_argument("--host", required=True)
    items.add_argument("--search", default="")
    items.add_argument("--preview", type=int, default=6)

    sub.add_parser("ensure-sensor-template")

    args = parser.parse_args(argv)
    if not args.token:
        log("ERROR no API token supplied (--api-token, ZBX_API_TOKEN)")
        return 2
    args.client = Client(args.url, args.token, args.timeout)

    handlers = {
        "ping": ping,
        "host-ensure": ensure_host,
        "host-show": show_host,
        "host-delete": delete_host,
        "host-items": host_items,
        "ensure-sensor-template": ensure_sensor_template,
    }
    try:
        return handlers[args.cmd](args)
    except ApiError as exc:
        log("ERROR %s" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
ZBXAPI
}

write_sensor_helper() {
  local target="$1"
  install -d -m 0755 "$(dirname "$target")"
  cat > "$target" <<'HWMON'
#!/usr/bin/env python3
"""Read Linux hwmon sensors for Zabbix agent 2 user parameters.

  hw_sensors.py discovery            -> LLD JSON
  hw_sensors.py value hwmonN/temp1_input -> one scaled reading

Reads /sys/class/hwmon directly; no lm-sensors dependency.
"""

import json
import os
import re
import sys

HWMON_ROOT = os.environ.get("HWMON_ROOT", "/sys/class/hwmon")

TYPES = {
    "temp": ("\u00b0C", 1000.0),
    "fan": ("rpm", 1.0),
    "in": ("V", 1000.0),
    "curr": ("A", 1000.0),
    "power": ("W", 1000000.0),
    "energy": ("J", 1000000.0),
    "humidity": ("%", 1000.0),
}

FILE_RE = re.compile(r"^(temp|fan|in|curr|power|energy|humidity)(\d+)_(input|average)$")
PATH_RE = re.compile(r"^hwmon\d+/(temp|fan|in|curr|power|energy|humidity)(\d+)_(input|average)$")


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def discovery(mode="all"):
    entries = []
    try:
        dirs = sorted(os.listdir(HWMON_ROOT))
    except OSError:
        dirs = []
    for entry in dirs:
        if not entry.startswith("hwmon"):
            continue
        base = os.path.join(HWMON_ROOT, entry)
        chip = read_text(os.path.join(base, "name")) or entry
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for fname in names:
            match = FILE_RE.match(fname)
            if not match:
                continue
            stype, num = match.group(1), match.group(2)
            if mode == "temp" and stype != "temp":
                continue
            if mode == "nontemp" and stype == "temp":
                continue
            index = "%s%s" % (stype, num)
            label = read_text(os.path.join(base, "%s%s_label" % (stype, num))) or index
            entries.append({
                "{#SENSOR_TYPE}": stype,
                "{#SENSOR_CHIP}": chip,
                "{#SENSOR_INDEX}": index,
                "{#SENSOR_LABEL}": label,
                "{#SENSOR_NAME}": "%s: %s" % (chip, label),
                "{#SENSOR_PATH}": "%s/%s" % (entry, fname),
                "{#SENSOR_UNIT}": TYPES[stype][0],
            })
    return entries


def value(rel_path):
    match = PATH_RE.match(rel_path)
    if not match:
        raise SystemExit("invalid sensor path: %r" % rel_path)
    raw = read_text(os.path.join(HWMON_ROOT, rel_path))
    if not raw:
        raise SystemExit("sensor unreadable: %s" % rel_path)
    number = float(raw) / TYPES[match.group(1)][1]
    return ("%.3f" % number).rstrip("0").rstrip(".")


def main(argv):
    if len(argv) == 2 and argv[1] == "discovery":
        print(json.dumps({"data": discovery("all")}, separators=(",", ":")))
        return 0
    if len(argv) == 3 and argv[1] == "discovery" and argv[2] in ("all", "temp", "nontemp"):
        print(json.dumps({"data": discovery(argv[2])}, separators=(",", ":")))
        return 0
    if len(argv) == 3 and argv[1] == "value":
        print(value(argv[2]))
        return 0
    print("usage: hw_sensors.py discovery [all|temp|nontemp] | value <hwmonN/file>",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
HWMON
  chmod 0755 "$target"
}

zbxctl() {
  ZBX_API_URL="$ZBX_API_URL" ZBX_API_TOKEN="$ZBX_API_TOKEN" \
    timeout 90 python3 "$RUNTIME_DIR/zbx_api.py" "$@"
}

# ---------------- self-test (no root, no system changes) ----------------
self_test() {
  command -v python3 >/dev/null 2>&1 || die "python3 is required for --self-test"
  write_api_client
  stage "API self-test against ${ZBX_API_URL}"
  zbxctl ping || die "API ping failed — check --api-url / --api-token"

  local psk_dir="$RUNTIME_DIR/psk"
  mkdir -p "$psk_dir"
  ( umask 077; openssl rand -hex 32 > "$psk_dir/test.psk" )
  ST_HOST="onboard-selftest-$RANDOM"
  trap 'zbxctl host-delete --host "${ST_HOST:-none}" >/dev/null 2>&1 || true; cleanup_runtime' EXIT

  log "ensuring hardware-sensor template exists"
  zbxctl ensure-sensor-template || die "sensor template provisioning failed"

  log "creating throwaway host '${ST_HOST}' with the real payload (PSK + templates)"
  zbxctl host-ensure --host "$ST_HOST" --visible "onboarding self-test" \
    --group "$HOST_GROUP" --agent-major 8 --docker --gpu --sensors \
    --psk-identity "${ST_HOST}-PSK" --psk-file "$psk_dir/test.psk" \
    || die "host-ensure failed"

  log "reading the host back from the API"
  local shown
  shown=$(zbxctl host-show --host "$ST_HOST") || die "host-show failed"
  printf '%s\n' "$shown"
  grep -q 'tls_accept=2' <<<"$shown" || die "host was not stored with PSK-inbound encryption"
  grep -q 'Linux by Zabbix agent active' <<<"$shown" || die "Linux template was not linked"

  log "sensor collector (local /sys/class/hwmon)"
  write_sensor_helper "$RUNTIME_DIR/hw_sensors.py"
  local payload count count_temp count_nontemp
  payload=$(python3 "$RUNTIME_DIR/hw_sensors.py" discovery) || die "sensor discovery failed"
  count=$(printf '%s' "$payload" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))')
  count_temp=$(python3 "$RUNTIME_DIR/hw_sensors.py" discovery temp | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))')
  count_nontemp=$(python3 "$RUNTIME_DIR/hw_sensors.py" discovery nontemp | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))')
  log "discovery JSON valid: ${count} sensors (${count_temp} temp, ${count_nontemp} other)"
  [[ $(( count_temp + count_nontemp )) -eq $count ]] || die "temp/nontemp discovery split does not add up"
  if [[ $count -gt 0 ]]; then
    local path
    path=$(printf '%s' "$payload" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"][0]["{#SENSOR_PATH}"])')
    log "sample value ${path} = $(python3 "$RUNTIME_DIR/hw_sensors.py" value "$path")"
  fi
  if python3 "$RUNTIME_DIR/hw_sensors.py" value '../etc/passwd' >/dev/null 2>&1; then
    die "sensor helper accepted a path traversal argument"
  fi

  zbxctl host-delete --host "$ST_HOST" || die "cleanup delete failed"
  ST_HOST=""
  stage_done
  printf '\n%s \033[1;32mSELF-TEST OK\033[0m — API, PSK, template linking and sensor collector verified\n' "$(TS)"
  exit 0
}

write_api_client
if [[ $SELFTEST -eq 1 ]]; then
  self_test
fi

[[ $EUID -eq 0 ]] || die "run as root (sudo bash onboarding.sh ...)"

# ---------------- 1. platform + agent source resolution ----------------
stage "Platform detection"
. /etc/os-release
KALI_DEBIAN_SUITE() {
  local dv=""
  [[ -r /etc/debian_version ]] && dv=$(tr -d '[:space:]' </etc/debian_version)
  case "$dv" in
    13*|trixie*)   echo debian13; return 0 ;;
    12*|bookworm*) echo debian12; return 0 ;;
  esac
  if [[ ${VERSION_ID:-} =~ ^([0-9]{4})\.([0-9]+) ]]; then
    local y="${BASH_REMATCH[1]}" m="${BASH_REMATCH[2]}"
    if (( y > 2025 || (y == 2025 && m >= 3) )); then echo debian13; else echo debian12; fi
    return 0
  fi
  echo debian13
}

REPO_ID=""; SUITE=""; IS_KALI=0
case "${ID:-}:${VERSION_ID:-}" in
  debian:13*)    REPO_ID=debian; SUITE="debian13"    ;;
  debian:12*)    REPO_ID=debian; SUITE="debian12"    ;;
  ubuntu:24.04*) REPO_ID=ubuntu; SUITE="ubuntu24.04" ;;
  ubuntu:22.04*) REPO_ID=ubuntu; SUITE="ubuntu22.04" ;;
  kali:*)
    IS_KALI=1
    REPO_ID=debian
    SUITE="$(KALI_DEBIAN_SUITE)"
    log "kali base   = ${SUITE}  (/etc/debian_version: $(cat /etc/debian_version 2>/dev/null || echo n/a))"
    ;;
  *)
    [[ ${ALLOW_UNSUPPORTED:-0} -eq 1 ]] \
      || die "unsupported platform: ${PRETTY_NAME:-unknown}. Supported: Debian 12/13, Ubuntu 22.04/24.04, Kali rolling. Override: ALLOW_UNSUPPORTED=1"
    warn "unsupported platform ${PRETTY_NAME:-?} — proceeding on ALLOW_UNSUPPORTED=1"
    REPO_ID="${ID}"; SUITE="${ID}${VERSION_ID}"
    ;;
esac
REPO_DEB_URL="https://repo.zabbix.com/zabbix/8.0/release/${REPO_ID}/pool/main/z/zabbix-release/zabbix-release_latest_8.0+${SUITE}_all.deb"

AGENT_SOURCE_RESOLVED="$AGENT_SOURCE"
if [[ $AGENT_SOURCE == auto ]]; then
  if [[ $IS_KALI -eq 1 ]]; then
    AGENT_SOURCE_RESOLVED=distro
  else
    AGENT_SOURCE_RESOLVED=zabbix
  fi
fi

HOST="${HOST_OVERRIDE:-$(hostname -s)}"
PSK_ID="${PSK_ID_OVERRIDE:-${HOST}-PSK}"
[[ -n $VISIBLE_NAME ]] || VISIBLE_NAME="${HOST} (${PRETTY_NAME:-${ID} ${VERSION_ID}})"

AGENT_VER_PRE=$(dpkg-query -W -f='${Version}' zabbix-agent2 2>/dev/null || true)

# GPU / sensor capability probing (decides which templates get linked)
GPU_VENDOR=""
GPU_OTHER=""
if [[ $GPU -eq 1 ]]; then
  if command -v nvidia-smi >/dev/null 2>&1 && timeout 15 nvidia-smi -L >/dev/null 2>&1; then
    GPU_VENDOR="nvidia"
  elif [[ -r /proc/driver/nvidia/version ]]; then
    GPU_VENDOR="nvidia"
  else
    GPU=0
    if command -v lspci >/dev/null 2>&1 && lspci -nn 2>/dev/null | grep -qiE '\[10de:'; then
      warn "NVIDIA device present but the driver/NVML is not loaded — install the driver to get GPU items"
    elif command -v lspci >/dev/null 2>&1; then
      GPU_OTHER=$(lspci -nn 2>/dev/null | grep -iE 'vga compatible|3d controller|display controller' | head -n1 || true)
      [[ -n $GPU_OTHER ]] && warn "display adapter without NVIDIA NVML, no stock template: ${GPU_OTHER}"
    fi
  fi
fi

SENSOR_COUNT=0
if [[ $HW_SENSORS -eq 1 ]]; then
  write_sensor_helper "$RUNTIME_DIR/hw_sensors.py"
  SENSOR_COUNT=$(python3 "$RUNTIME_DIR/hw_sensors.py" discovery 2>/dev/null \
    | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["data"]))' 2>/dev/null || echo 0)
  [[ -e /dev/ipmi0 ]] && warn "IPMI device /dev/ipmi0 detected — the 'Chassis by IPMI' template needs BMC address/credentials and is not auto-linked"
fi

log "platform    = ${PRETTY_NAME:-unknown}  (suite=${SUITE})"
VIRT_TYPE=$(systemd-detect-virt 2>/dev/null || true)
[[ -n $VIRT_TYPE ]] || VIRT_TYPE=unknown
log "virt        = ${VIRT_TYPE}"
log "host        = ${HOST}"
log "visible     = ${VISIBLE_NAME}"
log "host group  = ${HOST_GROUP}"
log "psk-identity= ${PSK_ID}"
log "serveractive= ${ZBX_SERVER_ACTIVE}"
log "api         = ${ZBX_API_URL}  (register=$([[ $REGISTER -eq 1 ]] && echo yes || echo no))"
log "agent source= ${AGENT_SOURCE} -> ${AGENT_SOURCE_RESOLVED}"
log "repo deb    = ${REPO_DEB_URL}"
log "agent pre   = ${AGENT_VER_PRE:-not installed}"
log "docker      = $(docker_ok && echo "present" || echo "absent")"
log "gpu         = $([[ $GPU -eq 1 ]] && echo "nvidia (template will be linked)" || echo "not monitored")"
log "sensors     = $([[ $HW_SENSORS -eq 1 ]] && echo "${SENSOR_COUNT} hwmon sensors detected" || echo "disabled")"
log "portainer   = $([[ $PORTAINER -eq 1 ]] && echo "enabled (${PORTAINER_VERSION})" || echo "disabled")"
stage_done

# ---------------- 2. bootstrap deps + preflight ----------------
stage "Preflight: python3/curl, DNS, repo, apt lock, Zabbix API"
MISSING_DEPS=()
for dep in python3 curl wget ca-certificates; do
  dpkg-query -W -f='${Status}' "$dep" 2>/dev/null | grep -q "install ok installed" || MISSING_DEPS+=("$dep")
done
if (( ${#MISSING_DEPS[@]} )); then
  log "installing missing dependencies: ${MISSING_DEPS[*]}"
  run 300 "apt-get update (bootstrap)" -- apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" update
  run 300 "apt-get install deps" -- apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" install -y "${MISSING_DEPS[@]}"
fi

run 20 "DNS resolve repo.zabbix.com (IPv4)" -- getent ahostsv4 repo.zabbix.com
run 30 "HTTP HEAD repo deb over IPv4" -- \
  curl -4 -sSIL --max-time 20 -o /dev/null -w 'HTTP %{http_code} in %{time_total}s\n' "$REPO_DEB_URL"

if [[ $REGISTER -eq 1 ]]; then
  log "Zabbix API ping (${ZBX_API_URL})"
  zbxctl ping || die "Zabbix API unreachable or token rejected — check --api-url / --api-token (or pass --no-register)"
  if [[ $HW_SENSORS -eq 1 ]]; then
    log "ensuring hardware-sensor template"
    zbxctl ensure-sensor-template || die "could not create/update the hardware sensor template"
  fi
else
  log "--no-register passed — skipping all Zabbix API calls"
fi

if fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; then
  HOLDERS=$(fuser /var/lib/dpkg/lock-frontend 2>/dev/null | tr -s ' ')
  warn "apt/dpkg lock HELD by pid(s):${HOLDERS}"
  warn "  → inspect: ps -fp ${HOLDERS}  |  journalctl -u unattended-upgrades -n 20"
else
  log "apt lock free"
fi
stage_done

# ---------------- 3. repo + agent install ----------------
stage "Repo package + agent install"

AGENT_VER=$(dpkg-query -W -f='${Version}' zabbix-agent2 2>/dev/null || true)
INSTALL_NEEDED=1

if [[ -n $AGENT_VER && $FORCE_INSTALL -ne 1 ]]; then
  log "zabbix-agent2 already installed: ${AGENT_VER}"
  case "$AGENT_SOURCE_RESOLVED" in
    distro)
      log "distro mode — accepting installed agent as-is"
      INSTALL_NEEDED=0 ;;
    zabbix)
      if [[ $AGENT_VER == *"+${SUITE}"* ]]; then
        log "version matches suite ${SUITE} — skipping install"
        INSTALL_NEEDED=0
      else
        warn "version does NOT match suite ${SUITE} — will install from Zabbix repo"
      fi ;;
  esac
fi

if [[ $INSTALL_NEEDED -eq 1 ]]; then
  if [[ $AGENT_SOURCE_RESOLVED == zabbix ]]; then
    log "registering Zabbix repo: ${REPO_DEB_URL}"
    run 120 "download zabbix-release deb" -- \
      wget -4 -nv --timeout=15 --tries=2 -O /tmp/zabbix-release.deb "$REPO_DEB_URL"
    run 120 "dpkg -i zabbix-release" -- \
      dpkg "${DPKG_OPTS[@]}" -i /tmp/zabbix-release.deb
    log "installed zabbix-release: $(dpkg-query -W -f='${Version}' zabbix-release 2>/dev/null || echo '?')"

    if [[ $FULL_UPDATE -eq 1 ]]; then
      log "--full-update requested: updating ALL apt repos (bounded)"
      run 600 "apt-get update (all)" -- \
        apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" update
    else
      ZBX_SRC=""
      if   [[ -f /etc/apt/sources.list.d/zabbix.sources ]]; then
        ZBX_SRC="sources.list.d/zabbix.sources"
      elif [[ -f /etc/apt/sources.list.d/zabbix.list ]]; then
        ZBX_SRC="sources.list.d/zabbix.list"
      fi
      [[ -n $ZBX_SRC ]] || die "no zabbix sources file found under /etc/apt/sources.list.d/"
      log "SCOPED apt-get update: ${ZBX_SRC}"
      run 120 "apt-get update (zabbix only)" -- \
        apt-get -o Dir::Etc::sourcelist="$ZBX_SRC" \
                -o Dir::Etc::sourceparts="-" \
                -o APT::Get::List-Cleanup="0" \
                "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" update
    fi
  else
    log "distro mode — updating distro repos and installing zabbix-agent2"
    run 600 "apt-get update (all, distro mode)" -- \
      apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" update
  fi

  run 600 "apt-get install zabbix-agent2" -- \
    apt-get "${APT_NET_OPTS[@]}" "${APT_OPTS[@]}" install -y zabbix-agent2
  log "installed: $(dpkg-query -W -f='${Package} ${Version}' zabbix-agent2)"
fi

AGENT_VER=$(dpkg-query -W -f='${Version}' zabbix-agent2 2>/dev/null || true)
[[ -n $AGENT_VER ]] || die "zabbix-agent2 not installed after install stage"
AGENT_MAJOR=$(echo "$AGENT_VER" | sed -E 's/^([0-9]+:)?([0-9]+)\..*/\2/')
log "agent post  = ${AGENT_VER}  (major=${AGENT_MAJOR})"

if [[ $AGENT_MAJOR -lt 7 ]]; then
  warn "agent major ${AGENT_MAJOR} < 7 — many template items will be NOTSUPPORTED"
fi
stage_done

# ---------------- 4. PSK ----------------
stage "PSK"
if [[ -s $PSK_FILE && $FORCE -ne 1 ]]; then
  log "existing PSK found — keeping it (use --force to rotate)"
else
  log "generating PSK -> $PSK_FILE"
  sh -c 'umask 077; openssl rand -hex 32 > "$1"' _ "$PSK_FILE"
fi
chown root:zabbix "$PSK_FILE"
chmod 640 "$PSK_FILE"
chgrp zabbix /etc/zabbix 2>/dev/null || true
chmod 750 /etc/zabbix
sudo -u zabbix test -r "$PSK_FILE" || die "zabbix user cannot read $PSK_FILE"
log "PSK permissions: $(stat -c '%U:%G %a' "$PSK_FILE")"
stage_done

# ---------------- 5. config edit ----------------
stage "Edit $CONF (sed, idempotent)"
[[ -f $CONF ]] || die "$CONF not found"
BAK="$CONF.bak.$(date +%Y%m%d-%H%M%S)"
cp -a "$CONF" "$BAK"
log "backup: $BAK"

F_MODE=$(stat -c '%a' "$CONF"); F_OWN=$(stat -c '%U' "$CONF"); F_GRP=$(stat -c '%G' "$CONF")

set_conf() {
  local key="$1" val="$2" re
  re="^[[:space:]]*#?[[:space:]]*${key}="
  if grep -qE "$re" "$CONF"; then
    sed -i -E "0,/${re}/s|${re}.*|${key}=${val}|" "$CONF"
  else
    printf '%s=%s\n' "$key" "$val" >> "$CONF"
  fi
  awk -v k="$key" '$0 ~ "^[[:space:]]*"k"=" { if (seen++) next } { print }' \
      "$CONF" > "$CONF.tmp" && mv "$CONF.tmp" "$CONF"
  printf '%s   set %-15s = %s\n' "$(TS)" "$key" "$val"
}

set_conf Server          "$ZBX_SERVER"
set_conf ServerActive    "$ZBX_SERVER_ACTIVE"
set_conf Hostname        "$HOST"
set_conf ListenIP        "$ZBX_LISTENIP"
set_conf TLSConnect      psk
set_conf TLSPSKIdentity  "$PSK_ID"
set_conf TLSPSKFile      "$PSK_FILE"
[[ -n $TLS_ACCEPT ]] && set_conf TLSAccept "$TLS_ACCEPT"

chown "$F_OWN:$F_GRP" "$CONF"; chmod "$F_MODE" "$CONF"
stage_done

# ---------------- 6. docker integrations ----------------
stage "Docker integrations (agent side)"
DOCKER_ACTIVE=0
if ! docker_ok; then
  log "docker CLI absent or daemon unreachable — skipping group + plugin"
elif [[ $DOCKER_GROUP -ne 1 ]]; then
  log "--no-docker-group passed — skipping"
else
  DOCKER_ACTIVE=1
  if getent group docker >/dev/null 2>&1; then
    if id -nG zabbix 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
      log "zabbix already in docker group"
    else
      run 30 "usermod -aG docker zabbix" -- usermod -aG docker zabbix
      log "zabbix added to docker — effective after restart in a later step"
    fi
    log "docker group: $(getent group docker)"
    warn "NOTE: docker group membership is effectively root-equivalent (socket access)"
  else
    warn "docker CLI present but 'docker' group missing — skipping group"
  fi

  [[ -d $PLUGIN_DIR ]] || run 10 "mkdir $PLUGIN_DIR" -- install -d -m 0755 "$PLUGIN_DIR"
  if [[ -f $PLUGIN_CONF ]] && grep -qE '^[[:space:]]*Plugins\.Docker\.Endpoint[[:space:]]*=' "$PLUGIN_CONF"; then
    log "docker plugin endpoint already active"
  else
    if [[ -f $PLUGIN_CONF ]] && grep -qE '^[[:space:]]*#[[:space:]]*Plugins\.Docker\.Endpoint' "$PLUGIN_CONF"; then
      sed -i -E 's|^[[:space:]]*#[[:space:]]*Plugins\.Docker\.Endpoint.*|Plugins.Docker.Endpoint=unix:///var/run/docker.sock|' "$PLUGIN_CONF"
    else
      touch "$PLUGIN_CONF"
      printf 'Plugins.Docker.Endpoint=unix:///var/run/docker.sock\n' >> "$PLUGIN_CONF"
    fi
    chown root:zabbix "$PLUGIN_CONF"
    chmod 640 "$PLUGIN_CONF"
    log "enabled docker plugin: Plugins.Docker.Endpoint=unix:///var/run/docker.sock"
  fi
  log "plugin file: $(stat -c '%U:%G %a' "$PLUGIN_CONF")"
fi
stage_done

# ---------------- 7. hardware sensors ----------------
stage "Hardware sensors (agent side)"
if [[ $HW_SENSORS -ne 1 ]]; then
  log "disabled by --no-hw-sensors"
elif [[ $SENSOR_COUNT -eq 0 ]]; then
  log "no readable /sys/class/hwmon sensors — skipping"
  HW_SENSORS=0
else
  log "installing collector -> $SENSOR_HELPER"
  write_sensor_helper "$SENSOR_HELPER"

  install -d -m 0755 "$AGENT_D_DIR"
  cat > "$SENSOR_CONF" <<'SENSCONF'
# Managed by onboarding.sh — hwmon sensor readings for Zabbix agent 2
UserParameter=hw.sensors.discovery,python3 /usr/local/lib/zabbix/hw_sensors.py discovery nontemp
UserParameter=hw.sensors.temp.discovery,python3 /usr/local/lib/zabbix/hw_sensors.py discovery temp
UserParameter=hw.sensor.value[*],python3 /usr/local/lib/zabbix/hw_sensors.py value "$1"
UserParameter=hw.sensor.temp[*],python3 /usr/local/lib/zabbix/hw_sensors.py value "$1"
SENSCONF
  chown root:zabbix "$SENSOR_CONF"
  chmod 640 "$SENSOR_CONF"
  log "user parameters: $SENSOR_CONF"

  SENSOR_JSON=$(sudo -u zabbix zabbix_agent2 -c "$CONF" -t hw.sensors.temp.discovery 2>&1 || true)
  if [[ $SENSOR_JSON == *"ZBX_NOTSUPPORTED"* || $SENSOR_JSON != *'{#SENSOR_PATH}'* ]]; then
    warn "hw.sensors.temp.discovery did not return discovery JSON as the zabbix user:"
    warn "  ${SENSOR_JSON##*$'\n'}"
  else
    log "hwmon discovery via agent: OK (${SENSOR_COUNT} sensor keys)"
  fi
fi
stage_done

# ---------------- 8. register host in Zabbix ----------------
stage "Register host in Zabbix"
REGISTER_ARGS=( host-ensure --host "$HOST" --visible "$VISIBLE_NAME" --group "$HOST_GROUP"
                --agent-major "$AGENT_MAJOR" --psk-identity "$PSK_ID" --psk-file "$PSK_FILE" )
if [[ $DOCKER_ACTIVE -eq 1 ]]; then REGISTER_ARGS+=( --docker ); fi
if [[ $GPU -eq 1 ]]; then REGISTER_ARGS+=( --gpu ); fi
if [[ $HW_SENSORS -eq 1 ]]; then REGISTER_ARGS+=( --sensors ); fi
if (( ${#EXTRA_TEMPLATES[@]} )); then
  EXTRA_JOINED=$(printf '%s,' "${EXTRA_TEMPLATES[@]}")
  REGISTER_ARGS+=( --extra-templates "${EXTRA_JOINED%,}" )
fi
if [[ -n ${DESCRIPTION_OVERRIDE:-} ]]; then
  REGISTER_ARGS+=( --description "$DESCRIPTION_OVERRIDE" )
fi

if [[ $REGISTER -ne 1 ]]; then
  log "--no-register passed — skipping API host creation"
elif ! zbxctl "${REGISTER_ARGS[@]}"; then
  die "Zabbix API registration failed — host is configured locally, fix the API and re-run (idempotent)"
fi
stage_done

# ---------------- 9. validate ----------------
stage "Validate config"
run 60 "zabbix_agent2 -T" -- zabbix_agent2 -T -c "$CONF"
stage_done

# ---------------- 10. enable + restart ----------------
stage "Enable and RESTART service (applies group + plugin changes)"
run 60 "systemctl enable"  -- systemctl enable zabbix-agent2
run 60 "systemctl restart" -- systemctl restart zabbix-agent2
run 30 "systemctl status"  -- systemctl status zabbix-agent2 --no-pager -l
stage_done

# ---------------- 11. Portainer agent container ----------------
stage "Portainer agent container"
TS_IP=""
if [[ $PORTAINER -ne 1 ]]; then
  log "--no-portainer passed — skipping"
elif ! docker_ok; then
  log "docker not available — skipping Portainer agent"
else
  TS_IP="$PORTAINER_BIND_IP"
  if [[ -z $TS_IP ]]; then
    if systemctl is-active --quiet tailscaled 2>/dev/null; then
      TS_IP=$(timeout 5 tailscale ip -4 2>/dev/null | head -n1 || true)
    fi
    if [[ -z $TS_IP ]]; then
      TS_IP=$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1 || true)
    fi
  fi
  if [[ -z $TS_IP ]]; then
    die "no Tailscale IPv4 found — refusing to bind 9001 on 0.0.0.0. Bring up Tailscale or pass --portainer-bind-ip <ip>"
  fi
  log "bind address: ${TS_IP}:9001 (Tailscale-only)"

  PORTAINER_IMAGE="portainer/agent:${PORTAINER_VERSION}"
  NEED_CREATE=1
  if docker container inspect portainer_agent >/dev/null 2>&1; then
    IS_RUNNING=$(docker container inspect -f '{{.State.Running}}' portainer_agent 2>/dev/null || echo false)
    CUR_BIND=$(docker container inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostIp}}{{end}}{{end}}' portainer_agent 2>/dev/null | tr -d '[:space:]')
    CUR_IMAGE=$(docker container inspect -f '{{.Config.Image}}' portainer_agent 2>/dev/null || echo '?')
    log "existing container: running=${IS_RUNNING} bind=${CUR_BIND:-?} image=${CUR_IMAGE}"
    if [[ $IS_RUNNING == "true" && $CUR_BIND == "$TS_IP" && $CUR_IMAGE == "$PORTAINER_IMAGE" ]]; then
      log "portainer_agent already running with correct bind + image — no change"
      NEED_CREATE=0
    else
      log "config drift (want bind=${TS_IP} image=${PORTAINER_IMAGE}) — recreating"
      run 30 "docker rm -f portainer_agent" -- docker rm -f portainer_agent
    fi
  fi
  if [[ $NEED_CREATE -eq 1 ]]; then
    run 300 "docker pull $PORTAINER_IMAGE" -- docker pull "$PORTAINER_IMAGE"
    run 60 "docker run portainer_agent" -- docker run -d \
      -p "${TS_IP}:9001:9001" \
      --name portainer_agent \
      --restart=always \
      -v /var/run/docker.sock:/var/run/docker.sock \
      -v /var/lib/docker/volumes:/var/lib/docker/volumes \
      -v /:/host \
      "$PORTAINER_IMAGE"
  fi
  docker ps --filter name=portainer_agent \
    --format '    {{.Names}}  {{.Status}}  {{.Ports}}' || true
  ss -ltn 2>/dev/null | awk 'NR==1 || /:9001/' | sed 's/^/    /' || true
fi
stage_done

# ---------------- 12. verify ----------------
stage "Verify running state"
HB=""
for _ in {1..10}; do
  HB=$(journalctl -u zabbix-agent2 --no-pager -n 80 2>/dev/null \
        | grep -F 'Zabbix Agent2 hostname:' | tail -n1 || true)
  [[ $HB == *"[$HOST]"* ]] && break
  sleep 1
done
[[ $HB == *"[$HOST]"* ]] || die "agent running with wrong hostname — journal: ${HB:-<none>}"
log "hostname verified: ${HB}"

log "key sanity (universal — should all pass):"
KEY_FAIL=0
check_key 'agent.ping'                 'reachability'          || KEY_FAIL=1
check_key 'system.cpu.load[all,avg1]'  'CPU load'              || KEY_FAIL=1
check_key 'vfs.fs.size[/,total]'       'root filesystem size'  || KEY_FAIL=1
check_key 'net.if.discovery'           'network discovery'     || KEY_FAIL=1
check_key 'vfs.dev.discovery'          'disk discovery'        || KEY_FAIL=1
[[ $KEY_FAIL -eq 0 ]] || warn "one or more universal keys failed — check zabbix user perms and /proc/diskstats access"

if docker_ok && [[ -f $PLUGIN_CONF ]]; then
  log "docker plugin test: docker.info"
  if sudo -u zabbix zabbix_agent2 -c "$CONF" -t docker.info >/dev/null 2>&1; then
    log "docker plugin test: OK"
  else
    warn "docker plugin test failed — check docker group membership, agent restart, /var/run/docker.sock perms"
  fi
fi

if [[ $GPU -eq 1 ]]; then
  log "nvidia plugin test: nvml.device.count"
  if OUT=$(sudo -u zabbix zabbix_agent2 -c "$CONF" -t nvml.device.count 2>&1) && [[ $OUT != *ZBX_NOTSUPPORTED* ]]; then
    log "nvidia plugin test: OK (${OUT##*$'\n'})"
  else
    warn "nvidia plugin test failed: ${OUT##*$'\n'} (driver/NVML permissions?)"
  fi
fi

if [[ $HW_SENSORS -eq 1 ]]; then
  log "sensor plugin test (agent user parameters)"
  T_FIRST=$(python3 "$SENSOR_HELPER" discovery temp 2>/dev/null \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];print(d[0]["{#SENSOR_PATH}"] if d else "")' 2>/dev/null || true)
  V_FIRST=$(python3 "$SENSOR_HELPER" discovery nontemp 2>/dev/null \
    | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];print(d[0]["{#SENSOR_PATH}"] if d else "")' 2>/dev/null || true)
  if [[ -n $T_FIRST ]] && OUT=$(sudo -u zabbix zabbix_agent2 -c "$CONF" -t "hw.sensor.temp[$T_FIRST]" 2>&1) && [[ $OUT != *ZBX_NOTSUPPORTED* ]]; then
    log "  hw.sensor.temp[$T_FIRST] -> ${OUT##*$'\n'}"
  else
    warn "  hw.sensor.temp test failed: ${OUT:-nothing to test}"
  fi
  if [[ -n $V_FIRST ]] && OUT=$(sudo -u zabbix zabbix_agent2 -c "$CONF" -t "hw.sensor.value[$V_FIRST]" 2>&1) && [[ $OUT != *ZBX_NOTSUPPORTED* ]]; then
    log "  hw.sensor.value[$V_FIRST] -> ${OUT##*$'\n'}"
  else
    warn "  hw.sensor.value test failed: ${OUT:-nothing to test}"
  fi
fi

if [[ $REGISTER -eq 1 ]]; then
  log "waiting up to ${VERIFY_TIMEOUT}s for the server to see the agent (active checks)"
  SEEN=0
  DEADLINE=$(( SECONDS + VERIFY_TIMEOUT ))
  while (( SECONDS < DEADLINE )); do
    if zbxctl host-show --host "$HOST" 2>/dev/null | grep -q 'ACTIVE_AVAILABLE=1'; then
      SEEN=1; break
    fi
    sleep 10
  done
  if [[ $SEEN -eq 1 ]]; then
    log "server reports the host as available (active checks arriving)"
  else
    warn "host is registered but the server has not seen active data yet — check PSK identity/value and ServerActive"
  fi

  log "server-side item check (template wiring):"
  if ! zbxctl host-items --host "$HOST" --search 'agent.' --preview 3; then
    warn "no agent items on the server yet — templates may still be importing data"
  fi
  if [[ $HW_SENSORS -eq 1 ]]; then
    log "server-side hwmon items:"
    zbxctl host-items --host "$HOST" --search 'hw.sensor.' --preview 5 \
      || log "hwmon prototypes not yet expanded on the server (first discovery runs within 1h)"
  fi
fi
stage_done

# ---------------- 13. summary ----------------
ZBX_UI="${ZBX_API_URL%/api_jsonrpc.php}"
cat <<EOF

================================================================================
 ONBOARDING SUMMARY
================================================================================

 Host name        : ${HOST}
 Visible name     : ${VISIBLE_NAME}
 Host group       : ${HOST_GROUP}
 Agent            : ${AGENT_VER}  (major ${AGENT_MAJOR})
 ServerActive     : ${ZBX_SERVER_ACTIVE}
 PSK identity     : ${PSK_ID}
 PSK file         : ${PSK_FILE}   ($(stat -c '%U:%G %a' "$PSK_FILE" 2>/dev/null))
 Encryption       : to host = no encryption (active checks only), from host = PSK

EOF

TEMPLATE_NOTE=""
if [[ $DOCKER_ACTIVE -eq 1 ]]; then TEMPLATE_NOTE+="    - Docker by Zabbix agent 2 active (docker detected)"$'\n'; fi
if [[ $GPU -eq 1 ]]; then TEMPLATE_NOTE+="    - Nvidia by Zabbix agent 2 active (GPU detected)"$'\n'; fi
if [[ $HW_SENSORS -eq 1 ]]; then TEMPLATE_NOTE+="    - ${SENSOR_TEMPLATE_NAME} (${SENSOR_COUNT} hwmon sensors)"$'\n'; fi
if (( ${#EXTRA_TEMPLATES[@]} )); then
  for tpl in "${EXTRA_TEMPLATES[@]}"; do TEMPLATE_NOTE+="    - ${tpl}"$'\n'; done
fi

if [[ $REGISTER -eq 1 ]]; then
cat <<EOF
--- Zabbix UI: host is already registered --------------------------------
  ${ZBX_UI}  ->  Data collection -> Hosts -> ${HOST}

  Templates linked automatically:
    - Linux by Zabbix agent active (version-matched to agent ${AGENT_MAJOR})
${TEMPLATE_NOTE}
EOF
else
cat <<EOF
--- Zabbix UI: manual registration (--no-register was used) --------------
  Data collection -> Hosts -> Create host

   Host name             : ${HOST}
   Visible name          : ${VISIBLE_NAME}
   Host group            : ${HOST_GROUP}
   Templates             : Linux by Zabbix agent active (v${AGENT_MAJOR} variant)
   Connections to host   : No encryption
   Connections from host : PSK
   PSK identity          : ${PSK_ID}
   PSK                   : $(cat "$PSK_FILE")

EOF
fi

if docker_ok && [[ $PORTAINER -eq 1 && -n $TS_IP ]]; then
cat <<EOF
--- Portainer UI: add this host as an endpoint -------------------------------
  Environments -> Add environment -> Agent

   Name                  : ${HOST}
   Environment address   : https://${TS_IP}:9001
   Public IP             : ${TS_IP}   (Tailscale reachable only)

 Port 9001 is bound to the Tailscale interface only — LAN/WAN cannot reach it.

EOF
fi

cat <<EOF
 Re-run this script any time; every step is idempotent.
================================================================================
EOF

if [[ $PAUSE -eq 1 ]]; then read -rp "Press Enter to exit... " _; fi

printf '\n%s \033[1;32mDONE\033[0m — total %ds\n' "$(TS)" "$(( SECONDS - T0 ))"
